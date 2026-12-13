import asyncio
import logging
import math
import os
from dataclasses import dataclass
from inspect import iscoroutinefunction
from threading import Event

import psycopg

from .analyst import InvalidAgentResult
from .jobs import Job, Jobs, LeaseLost
from .memory import Prefix, SourceError
from .providers import AsyncProvider, FakeProvider, ProviderUnavailable, Request
from .registry import Registry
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
        self.jobs = Jobs(dsn, lease_seconds)
        self.provider = provider
        self.registry = registry or Registry()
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

    def _execute(self, job: Job) -> None:
        try:
            source = job.source
            prefix = source.read()
            if job.checkpoint_text is None:
                provider = _Dispatch(
                    self.jobs, job, prefix, self.provider, self.max_calls, self.timeout
                )
                answer = self.registry.run_graph(
                    source.agent_id, provider, {"dialogue": [text for _, text in prefix]}
                )
                if not is_visible_text(answer.text):
                    raise InvalidAgentResult
                self.jobs.save(job, answer, prefix)
            else:
                # analyst has a single action. The only step after its checkpoint is publication.
                agent = self.registry.public_agent(source.agent_id)
                if job.state_version != agent.state_version:
                    self.jobs.fail(job, "STATE_MIGRATION_FAILED")
                    return
                if job.context_ids != [key for key, _ in prefix]:
                    raise SourceError("NOT_FOUND")
                if not is_visible_text(job.checkpoint_text):
                    raise InvalidAgentResult
            self.jobs.publish(job, prefix)
            return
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
