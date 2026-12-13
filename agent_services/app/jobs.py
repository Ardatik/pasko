from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from uuid import UUID

import psycopg

from .local_memory import evidence
from .memory import Prefix, Source
from .registry import Answer, MigrationFailed


class LeaseLost(Exception):
    """The database refused a write by an expired or superseded owner."""


@dataclass(frozen=True)
class Job:
    source: Source
    attempt: int
    key: UUID = field(repr=False)
    checkpoint_text: str | None = field(repr=False)
    state_version: int | None
    context_ids: list[str] | None
    next_step: str | None

    @property
    def has_checkpoint(self) -> bool:
        # Even a partial checkpoint is not a new job. Do not silently run it from START.
        fields = (self.state_version, self.next_step, self.checkpoint_text, self.context_ids)
        return any(value is not None for value in fields)


@dataclass(frozen=True)
class Jobs:
    dsn: str = field(repr=False)
    lease_seconds: int = 30
    summary_agents: frozenset[str] = frozenset({"analyst"})

    def check_setup(self, http_dsn: str) -> None:
        # Check effective identities and grants before accepting traffic. A misconfigured
        # worker must not leave the HTTP service looking healthy with a stuck queue.
        try:
            with psycopg.connect(http_dsn) as http, psycopg.connect(self.dsn) as worker:
                identity = """SELECT session_user, current_user, current_database(),
                                     pg_postmaster_start_time()"""
                api = http.execute(identity).fetchone()
                executor = worker.execute(identity).fetchone()
                if (
                    api[:2] != ("ai", "ai")
                    or executor[:2] != ("ai_worker", "ai_worker")
                    or api[2:] != executor[2:]
                ):
                    raise ValueError("Expected ai and ai_worker in the same PostgreSQL database")
                (allowed,) = worker.execute("""
                    SELECT has_table_privilege('public.v_ai_messages_v1', 'SELECT')
                       AND has_function_privilege('public.ai_claim(integer)', 'EXECUTE')
                       AND has_function_privilege('public.ai_migrate(text,uuid)', 'EXECUTE')
                       AND has_function_privilege(
                           'public.ai_reserve(text,uuid,integer,integer)', 'EXECUTE')
                       AND has_function_privilege(
                           'public.ai_save(text,uuid,text,integer,text[])', 'EXECUTE')
                       AND has_function_privilege(
                           'public.ai_finish(text,uuid,text,integer[],integer[])', 'EXECUTE')
                       AND has_table_privilege('public.ai_agent_events', 'SELECT')
                       AND has_table_privilege('public.ai_visible_events', 'SELECT')
                       AND has_table_privilege('public.ai_local_summaries', 'SELECT')
                """).fetchone()
                if not allowed:
                    raise ValueError("Missing ai_worker permissions")
        except psycopg.Error:
            raise ValueError(
                "Check ai and ai_worker database configuration and migrations"
            ) from None

    @contextmanager
    def _write(self) -> Iterator[psycopg.Connection]:
        with closing(psycopg.connect(self.dsn)) as db:
            db.isolation_level = psycopg.IsolationLevel.READ_COMMITTED
            try:
                with db.transaction():
                    db.execute("SET LOCAL synchronous_commit = on")
                    yield db
            except psycopg.errors.NoDataFound:
                raise LeaseLost from None

    def claim(self) -> Job | None:
        with self._write() as db:
            row = db.execute(
                "SELECT * FROM public.ai_claim(%s::integer)", (self.lease_seconds,)
            ).fetchone()
            if row is None:
                return None
            run_id, profile, dialog, message, agent, *progress = row
            return Job(Source(self.dsn, profile, dialog, message, run_id, agent), *progress)

    def reserve(self, job: Job, budget: int) -> bool:
        with self._write() as db:
            return db.execute(
                "SELECT public.ai_reserve(%s::text, %s, %s::integer, %s::integer)",
                (job.source.run_id, job.key, budget, self.lease_seconds),
            ).fetchone()[0]

    def save(self, job: Job, answer: Answer, prefix: Prefix) -> None:
        with self._write() as db:
            db.execute(
                "SELECT public.ai_save(%s::text, %s, %s::text, %s::integer, %s::text[])",
                (
                    job.source.run_id,
                    job.key,
                    answer.text,
                    answer.metadata.state_version,
                    [key for key, _ in prefix],
                ),
            )
            job.source.check_prefix(db, prefix)

    def migrate(self, job: Job, prefix: Prefix) -> None:
        with self._write() as db:
            migrated = db.execute(
                "SELECT public.ai_migrate(%s::text, %s)", (job.source.run_id, job.key)
            ).fetchone()
            if migrated != (True,):
                raise MigrationFailed
            job.source.check_prefix(db, prefix)

    def publish(self, job: Job, prefix: Prefix) -> None:
        if job.checkpoint_text is None:
            raise ValueError("Missing completed step")
        inputs, results = (
            evidence(prefix[-1][1], job.checkpoint_text)
            if job.source.agent_id in self.summary_agents
            else ([], [])
        )
        with self._write() as db:
            db.execute(
                "SELECT public.ai_finish(%s::text, %s, NULL::text, %s::integer[], %s::integer[])",
                (job.source.run_id, job.key, inputs, results),
            )
            # Include revocations committed while waiting for the row; roll back on refusal.
            job.source.check_prefix(db, prefix)

    def fail(self, job: Job, code: str) -> None:
        with self._write() as db:
            db.execute(
                "SELECT public.ai_finish(%s::text, %s, %s::text)",
                (job.source.run_id, job.key, code),
            )
