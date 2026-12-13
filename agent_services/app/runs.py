from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field

import psycopg

from .memory import Source, SourceError
from .registry import Registry, UnknownAgent


class RunError(Exception):
    """A refusal with a public reason, never an exception from the driver."""


@dataclass(frozen=True)
class Run:
    run_id: str
    status: str
    result_text: str | None = field(repr=False)
    error_code: str | None


@dataclass(frozen=True)
class Runs:
    dsn: str = field(repr=False)
    registry: Registry
    client_id: str = "backend"

    @contextmanager
    def _transaction(self, *, read_only: bool) -> Iterator[psycopg.Connection]:
        # Close even if COMMIT itself raises (e.g. a deferred constraint).
        with closing(psycopg.connect(self.dsn)) as db:
            db.isolation_level = psycopg.IsolationLevel.READ_COMMITTED
            db.read_only = read_only
            with db.transaction():
                yield db

    def _existing(
        self,
        db: psycopg.Connection,
        run_id: str,
        profile_id: str,
        dialog_id: str,
        command: Source | None = None,
    ) -> Run | None:
        row = db.execute(
            """SELECT client_id, profile_id, dialog_id, message_id, agent_id,
                      status, result_text, error_code, context_ids
               FROM public.ai_runs WHERE run_id = %s""",
            (run_id,),
        ).fetchone()
        if row is None:
            return None
        if row[:3] != (self.client_id, profile_id, dialog_id):
            raise RunError("NOT_FOUND")
        _, _, _, message_id, agent_id, status, result_text, error_code, context_ids = row
        original = Source(self.dsn, profile_id, dialog_id, message_id, run_id, agent_id)
        try:
            original.check_input(db, context_ids if status == "succeeded" else None)
        except SourceError:
            raise RunError("NOT_FOUND") from None
        if command is not None and command != original:
            raise RunError("RUN_CONFLICT")
        return Run(run_id, status, result_text, error_code)

    def get(self, run_id: str, profile_id: str, dialog_id: str) -> Run:
        with self._transaction(read_only=True) as db:
            run = self._existing(db, run_id, profile_id, dialog_id)
            if run is None:
                raise RunError("NOT_FOUND")
            return run

    def accept(
        self, *, run_id: str, profile_id: str, dialog_id: str, message_id: str, agent_id: str
    ) -> tuple[Run, bool]:
        source = Source(self.dsn, profile_id, dialog_id, message_id, run_id, agent_id)
        with self._transaction(read_only=False) as db:
            existing = self._existing(db, run_id, profile_id, dialog_id, source)
            if existing is not None:
                return existing, False
            try:
                self.registry.public_agent(agent_id)
                source.check_input(db)
            except (UnknownAgent, SourceError) as error:
                raise RunError(str(error)) from None
            db.execute("SET LOCAL synchronous_commit = on")
            inserted = db.execute(
                """INSERT INTO public.ai_runs
                       (run_id, client_id, profile_id, dialog_id, message_id, agent_id)
                   VALUES (%s, %s, %s, %s, %s, %s)
                   ON CONFLICT DO NOTHING RETURNING run_id""",
                (run_id, self.client_id, profile_id, dialog_id, message_id, agent_id),
            ).fetchone()
            if inserted is None:
                # New READ COMMITTED statement sees the winner after a concurrent insert.
                winner = self._existing(db, run_id, profile_id, dialog_id, source)
                if winner is None:  # Same input, different key.
                    raise RunError("SOURCE_MISMATCH")
                return winner, False
            # INSERT can wait for a lock. Reject revocations committed during that wait.
            try:
                source.check_input(db)
            except SourceError as error:
                raise RunError(str(error)) from None
        # The context manager must finish COMMIT before the caller can send 202.
        return Run(run_id, "queued", None, None), True
