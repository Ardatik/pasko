import asyncio
import logging
import math
import os
from dataclasses import dataclass, replace
from inspect import iscoroutinefunction
from threading import Event

import psycopg
from langgraph.graph import END, START

from .analyst import InvalidAgentResult
from .jobs import Job, Jobs, LeaseLost
from .local_memory import dialogue
from .memory import Prefix, SourceError
from .providers import AsyncProvider, FakeProvider, ProviderUnavailable, Request
from .registry import ANALYST, Agent, MigrationFailed, Registry, UnknownAgent
from .text import is_visible_text

log = logging.getLogger(__name__)


@dataclass
class _Dispatch:
    jobs: Jobs
    job: Job
    prefix: Prefix
    provider: AsyncProvider
    max_calls: int
    timeout: float

    @property
    def model(self) -> str:
        return self.provider.model

    async def _call(self, request: Request) -> object:
        async with asyncio.timeout(self.timeout):
            return await self.provider.agenerate(request)

    def generate(self, request: Request) -> object:
        # The graph is synchronous and runs on the worker thread, never the API loop.
        for _ in range(self.max_calls):
            if not self.jobs.reserve(self.job, self.max_calls):
                break
            self.job.source.recheck(self.prefix)
            try:
                return asyncio.run(self._call(request))
            except (TimeoutError, ProviderUnavailable):
                continue
        raise ProviderUnavailable("PROVIDER_UNAVAILABLE")


class Worker:
    def __init__(
        self,
        dsn: str,
        provider: AsyncProvider,
        *,
        registry: Registry | None = None,
        lease_seconds: int = 30,
        max_calls: int = 3,
        timeout: float = 5,
    ):
        if not isinstance(dsn, str) or not dsn.strip():
            raise ValueError("Missing worker database configuration")
        if not is_visible_text(getattr(provider, "model", None)) or not iscoroutinefunction(
            getattr(provider, "agenerate", None)
        ):
            raise ValueError("Expected an asynchronous provider")
        if (
            type(lease_seconds) is not int
            or not 1 <= lease_seconds <= 86400
            or type(max_calls) is not int
            or not 1 <= max_calls <= 100
            or type(timeout) not in (int, float)
            or not math.isfinite(timeout)
            or not 0 < timeout < lease_seconds
        ):
            raise ValueError("Invalid worker timing or dispatch budget")
        self.provider = provider
        self.registry = registry or Registry()
        # Registrations sharing the analyst task share its focus, never its history.
        analysts = frozenset(
            a.code for a in self.registry.by_code.values() if a.external and a.task == ANALYST.task
        )
        self.jobs = Jobs(dsn, lease_seconds, analysts)
        self.max_calls = max_calls
        self.timeout = timeout

    @classmethod
    def from_env(cls):
        dsn = os.environ.get("AI_WORKER_DATABASE_URL")
        reply = os.environ.get("AI_TEST_REPLY")
        timing = ("AI_LEASE_SECONDS", "AI_PROVIDER_MAX_CALLS", "AI_PROVIDER_TIMEOUT_SECONDS")
        if dsn is None and reply is None and not any(name in os.environ for name in timing):
            return None  # HTTP-only T3 mode; never invent a provider or a credential.
        if not dsn or not is_visible_text(reply) or dsn == os.environ.get("AI_DATABASE_URL"):
            raise ValueError("Set separate AI_WORKER_DATABASE_URL and AI_TEST_REPLY")
        try:
            return cls(
                dsn,
                FakeProvider(reply, record_calls=False),
                lease_seconds=int(os.environ.get("AI_LEASE_SECONDS", "30")),
                max_calls=int(os.environ.get("AI_PROVIDER_MAX_CALLS", "3")),
                timeout=float(os.environ.get("AI_PROVIDER_TIMEOUT_SECONDS", "5")),
            )
        except ValueError:
            raise ValueError("Invalid worker configuration") from None

    def serve(self, stop: Event) -> None:
        while not stop.is_set():
            try:
                if self.run_once():
                    continue
            except psycopg.Error as exc:
                # A DB outage leaves work recoverable. Do not log DSNs or exception messages.
                log.error("Worker database error: %s", type(exc).__name__)
            stop.wait(0.25)

    def run_once(self) -> bool:
        job = self.jobs.claim()
        if job is None:
            return False
        try:
            self._execute(job)
        except LeaseLost:
            pass  # Only the current owner may publish or fail.
        return True

    @staticmethod
    def _resume_step(job: Job, agent: Agent) -> str:
        if agent.code != "analyst" or agent.state_version != 2 or job.state_version not in (1, 2):
            raise MigrationFailed

        # 002 only persisted complete answers. A prepared input without an answer
        # requires an explicit cursor; never infer it from a retry or a missing text.
        step = job.next_step
        if job.state_version == 1:
            if step is None and job.checkpoint_text is not None:
                step = "publish"
            elif step != "analyze":
                raise MigrationFailed
        if not job.context_ids or step not in ("publish", "analyze"):
            raise MigrationFailed
        edges = agent.graph.get_graph().edges
        if [e.target for e in edges if e.source == "analyze"] != [END]:
            raise MigrationFailed
        if step == "publish":
            if job.checkpoint_text is None:
                raise MigrationFailed
            if not is_visible_text(job.checkpoint_text):
                if job.state_version == 1:
                    raise MigrationFailed
                raise InvalidAgentResult
        else:
            entries = [e for e in edges if e.source == START]
            if (
                job.checkpoint_text is not None
                or not any(e.target == step for e in entries)
                or (len(entries) > 1 and not all(e.conditional for e in entries))
            ):
                raise MigrationFailed

        return step

    def _restore(self, job: Job) -> tuple[Prefix, str]:
        try:
            agent = self.registry.public_agent(job.source.agent_id)
        except UnknownAgent:
            raise MigrationFailed from None
        step = self._resume_step(job, agent)
        legacy = job.state_version == 1
        try:
            prefix = job.source.read()
            if job.context_ids != [key for key, _ in prefix]:
                raise SourceError("NOT_FOUND")
            if step == "analyze":
                self.registry.prompts[agent.task].bind({"dialogue": [text for _, text in prefix]})
            if legacy:
                self.jobs.migrate(job, prefix)
        except (SourceError, psycopg.errors.InsufficientPrivilege):
            if legacy or step == "analyze":
                raise MigrationFailed from None
            raise
        except ValueError:
            # Missing mandatory prompt input is not a request for a fresh run.
            raise MigrationFailed from None
        return prefix, step

    def _execute(self, job: Job) -> None:
        try:
            if job.has_checkpoint:
                prefix, step = self._restore(job)
            else:
                prefix, step = job.source.read(), None
            if step != "publish":
                provider = _Dispatch(
                    self.jobs, job, prefix, self.provider, self.max_calls, self.timeout
                )
                answer = self.registry.run_graph(
                    job.source.agent_id,
                    provider,
                    {
                        "dialogue": dialogue(job.source, prefix)
                        if job.source.agent_id in self.jobs.summary_agents
                        else [v for _, v in prefix]
                    },
                    next_step=step,
                )
                if not is_visible_text(answer.text):
                    raise InvalidAgentResult
                self.jobs.save(job, answer, prefix)
                job = replace(job, checkpoint_text=answer.text)
            self.jobs.publish(job, prefix)
            return
        except MigrationFailed:
            code = "STATE_MIGRATION_FAILED"
        except (SourceError, psycopg.errors.InsufficientPrivilege):
            # A confirmed denial is not an ambiguous commit or a transient DB outage.
            code = "EXECUTION_FAILED"
        except (LeaseLost, psycopg.Error):
            # A failed connection may hide a successful COMMIT. Recover by lease, not by guessing.
            raise
        except InvalidAgentResult:
            code = "INVALID_AGENT_RESULT"
        except ProviderUnavailable:
            code = "PROVIDER_UNAVAILABLE"
        except Exception as exc:
            log.error("EXECUTION_FAILED: %s", type(exc).__name__)
            code = "EXECUTION_FAILED"
        self.jobs.fail(job, code)
