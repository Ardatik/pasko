"""In-process sandbox engine. Only the trusted Backend may prepare and start attempts.

All state is intentionally in memory for the autonomous SBX-01 test harness. A future
Backend must own durable commands, authorization and storage; this is not a T4 endpoint.
"""

from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from secrets import token_urlsafe
from threading import RLock

ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
DECIMAL = re.compile(r"^(?:0|[1-9][0-9]*)(?:\.[0-9]+)?$")
SCENARIOS = {"sc1", "sc2", "sc3", "sc4"}
ORDER = {
    "type": "object",
    "properties": {"order_ref": {"type": ["string", "null"]}},
    "required": ["order_ref"],
    "additionalProperties": False,
}
CHECK = {
    "type": "object",
    "properties": {
        "order_ref": {"type": ["string", "null"]},
        "valid": {"type": "boolean"},
        "missing": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["order_ref", "valid", "missing"],
    "additionalProperties": False,
}
SEND = {
    "type": "object",
    "properties": {"sent": {"type": "boolean"}, "reason": {"type": ["string", "null"]}},
    "required": ["sent", "reason"],
    "additionalProperties": False,
}


def utc(value: datetime) -> str:
    precision = "microseconds" if value.microsecond else "seconds"
    return value.isoformat(timespec=precision).replace("+00:00", "Z")


def valid_id(value: object) -> bool:
    return isinstance(value, str) and ID.fullmatch(value) is not None


def matches(value: object, schema: dict) -> bool:
    types = schema["type"]
    if not isinstance(types, list):
        types = [types]
    for kind in types:
        if kind == "null" and value is None:
            return True
        if kind == "string" and isinstance(value, str):
            return True
        if kind == "boolean" and type(value) is bool:
            return True
        if kind == "array" and isinstance(value, list):
            return all(matches(item, schema["items"]) for item in value)
        if kind == "object" and isinstance(value, dict):
            properties = schema["properties"]
            return (
                set(schema["required"]) <= value.keys()
                and (
                    schema.get("additionalProperties") is not False
                    or value.keys() <= properties.keys()
                )
                and all(matches(item, properties[key]) for key, item in value.items())
            )
    return False


class SandboxError(Exception):
    def __init__(self, status: int, code: str):
        self.status = status
        self.code = code
        super().__init__(code)


def check_id(value: object):
    if not valid_id(value):
        raise SandboxError(400, "INVALID_REQUEST")


@dataclass
class Job:
    test_id: str
    node_id: str
    scenario_id: str
    stage: str
    case_id: str | None
    ready_at: datetime
    input: dict
    expected: dict
    issued_at: datetime | None = None
    deadline_at: datetime | None = None
    accepted_at: datetime | None = None
    output: dict | None = None
    body: dict | None = None
    passed: bool | None = None
    reason: str | None = None


@dataclass
class Attempt:
    task_id: str
    submission_id: str
    participant_id: str
    title: str
    mode: str
    issued_at: datetime
    expires_at: datetime
    token_hash: str
    implementation_id: str | None
    estimate_id: str | None
    estimate_revision: int | None
    schedule: tuple[int, ...]
    schedule_source: str
    stage: str = "nodes"
    status: str = "waiting_for_connection"
    started_at: datetime | None = None
    chain_started_at: datetime | None = None
    jobs: list[Job] = field(default_factory=list)
    pulls: dict[str, tuple[str, str | None]] = field(default_factory=dict)
    failure: str | None = None


class Sandbox:
    """Lock guards binding, issuance, result storage, progression and read snapshots."""

    def __init__(self, clock=None):
        self.clock = clock or (lambda: datetime.now(UTC))
        self.lock = RLock()
        self.tasks: dict[str, dict] = {}
        self.attempts: dict[str, Attempt] = {}
        self.tokens: dict[str, str] = {}

    def prepare_sch1(self, task_id: str, *, confirmed: bool, scenario_ids: set[str]):
        """Trusted A12 handoff, not HTTP. Synthetic sch1 only; no AI text or real samples."""
        check_id(task_id)
        if not confirmed or scenario_ids != SCENARIOS:
            raise ValueError("A12 must confirm every required scenario")
        with self.lock:
            if task_id in self.tasks:
                raise ValueError("task already prepared")
            self.tasks[task_id] = self.info(task_id, prepared=False)

    def info(self, task_id: str, schema_version: str | None = None, *, prepared=True):
        check_id(task_id)
        if schema_version is not None:
            check_id(schema_version)
        if prepared:
            with self.lock:
                if task_id not in self.tasks:
                    raise SandboxError(404, "SCHEMA_NOT_FOUND")
                if schema_version is not None and schema_version != "sch1":
                    raise SandboxError(404, "SCHEMA_NOT_FOUND")
                return deepcopy(self.tasks[task_id])
        return {
            "task_id": task_id,
            "schema_version": "sch1",
            "protocol": "sandbox-v1",
            "operations": {
                "input": {
                    "method": "GET",
                    "path": "/input",
                    "headers": ["Authorization", "Input-Request-Id"],
                    "data_path": "input",
                    "response_states": ["job", "wait", "finished"],
                    "job_fields": {
                        "state": "job",
                        "test_id": "ID",
                        "node_id": "ID",
                        "schema_version": "ID",
                        "deadline_at": "UTC",
                        "input": "node.input_schema",
                    },
                },
                "output": {
                    "method": "POST",
                    "path": "/output",
                    "headers": ["Authorization", "Content-Type"],
                    "data_path": "output",
                    "request_fields": {
                        "test_id": "ID",
                        "node_id": "ID",
                        "schema_version": "ID",
                        "output": "node.output_schema",
                        "reported_ms?": "decimal_string",
                    },
                    "receipt_fields": {"test_id": "ID", "status": "accepted"},
                },
            },
            "nodes": [
                {"node_id": "s1", "input_schema": ORDER, "output_schema": CHECK},
                {"node_id": "s2", "input_schema": CHECK, "output_schema": SEND},
            ],
        }

    def start_attempt(
        self,
        *,
        task_id: str,
        submission_id: str,
        participant_id: str,
        title: str,
        mode: str,
        implementation_id: str | None = None,
        estimate_id: str | None = None,
        estimate_revision: int | None = None,
        schedule: tuple[int, ...] | None = None,
    ):
        """Trusted T4 handoff; return secret ONCE to caller, never via report or GET."""
        for value in (task_id, submission_id, participant_id):
            check_id(value)
        if not isinstance(title, str) or not title.strip() or len(title) > 160:
            raise ValueError("T4 requires a nonempty title of at most 160 characters")
        if mode not in {"examples", "evaluation"}:
            raise ValueError("unknown mode")
        if mode == "evaluation" and (
            not valid_id(implementation_id)
            or not valid_id(estimate_id)
            or type(estimate_revision) is not int
            or estimate_revision < 1
        ):
            raise ValueError(
                "T4 evaluation requires implementation and estimate revision"
            )
        if mode == "examples" and any(
            v is not None for v in (implementation_id, estimate_id, estimate_revision)
        ):
            if (
                not valid_id(implementation_id)
                or not valid_id(estimate_id)
                or type(estimate_revision) is not int
                or estimate_revision < 1
            ):
                raise ValueError("T4 examples require all estimate fields or none")
        # Explicit test schedule or the labelled demo schedule: arrivals at 0,3,...,57 s.
        offsets = tuple(range(0, 60, 3)) if schedule is None else tuple(schedule)
        if (
            len(offsets) != 20
            or any(type(n) is not int or n < 0 or n >= 60 for n in offsets)
            or offsets != tuple(sorted(offsets))
        ):
            raise ValueError("20 ordered arrivals required in [0,60)")
        with self.lock:
            if task_id not in self.tasks:
                raise SandboxError(409, "SCHEMA_NOT_READY")
            if submission_id in self.attempts:
                raise ValueError(
                    "T4 repeat must be handled by Backend, not reissued here"
                )
            now = self.clock()
            for previous in self.attempts.values():
                self._tick(previous, now)
            if mode == "evaluation" and any(
                a.task_id == task_id
                and a.participant_id == participant_id
                and a.mode == "evaluation"
                and a.status in {"waiting_for_connection", "running"}
                for a in self.attempts.values()
            ):
                raise ValueError("one active evaluation per participant and task")
            token = token_urlsafe(32)
            digest = sha256(token.encode()).hexdigest()
            # Generous demo key lifetime covers serial 40x120s node deadlines,
            # connection, chain window and receipt retries; not a production SLA.
            expiry = now + timedelta(seconds=7200)
            attempt = Attempt(
                task_id,
                submission_id,
                participant_id,
                title,
                mode,
                now,
                expiry,
                digest,
                implementation_id,
                estimate_id,
                estimate_revision,
                offsets,
                "demo_0_3_57" if schedule is None else "supplied_test_schedule",
            )
            attempt.jobs = self._node_jobs(attempt, now)
            self.attempts[submission_id] = attempt
            self.tokens[digest] = submission_id
            return token, utc(expiry)

    @staticmethod
    def _test_id(attempt: Attempt, stage: str, index: int, node: str):
        key = f"{attempt.submission_id}:{stage}:{index}:{node}"
        return "test" + sha256(key.encode()).hexdigest()[:24]

    def _node_jobs(self, attempt: Attempt, now: datetime):
        count = 2 if attempt.mode == "examples" else 10
        jobs = []
        for node, scenarios in (("s1", ("sc1", "sc2")), ("s2", ("sc3", "sc4"))):
            for scenario in scenarios:
                for n in range(count):
                    # No real examples: reproducible values; modes use distinct references.
                    seed = f"{attempt.task_id}:{attempt.mode}:{scenario}:{n}"
                    ref = f"trial-{sha256(seed.encode()).hexdigest()[:10]}"
                    present = scenario in {"sc1", "sc3"}
                    source = {"order_ref": ref if present else None}
                    value = source if node == "s1" else self._check(source)
                    jobs.append(
                        Job(
                            self._test_id(attempt, "nodes", len(jobs) + 1, node),
                            node,
                            scenario,
                            "nodes",
                            None,
                            now,
                            value,
                            self._expected(node, value),
                        )
                    )
        return jobs

    @staticmethod
    def _check(source):
        present = source["order_ref"] is not None
        return {
            "order_ref": source["order_ref"],
            "valid": present,
            "missing": [] if present else ["order_ref"],
        }

    @staticmethod
    def _expected(node, value):
        if node == "s1":
            return Sandbox._check(value)
        complete = (
            value["order_ref"] is not None
            and value["valid"] is True
            and not value["missing"]
        )
        return {"sent": complete, "reason": None if complete else "order_ref"}

    def _authorized(self, token: str):
        digest = sha256(token.encode()).hexdigest()
        attempt_id = self.tokens.get(digest)
        attempt = self.attempts.get(attempt_id) if attempt_id else None
        if (
            attempt is None
            or attempt.token_hash != digest
            or self.clock() >= attempt.expires_at
        ):
            raise SandboxError(401, "ATTEMPT_TOKEN_INVALID")
        return attempt

    def _tick(self, a: Attempt, now: datetime):
        if a.status == "waiting_for_connection" and now > a.issued_at + timedelta(
            seconds=120
        ):
            a.status = "evaluated"
            a.stage = "calculating"
        if a.status != "running":
            return
        key_expired = now >= a.expires_at
        for job in a.jobs:
            if (
                job.issued_at
                and job.accepted_at is None
                and job.reason is None
                and (key_expired or now > job.deadline_at)
            ):
                job.reason = "TEST_EXPIRED"
                job.passed = False
        if key_expired:
            a.status = "evaluated"
            a.stage = "calculating"
            return
        if a.stage == "nodes" and all(j.passed is not None for j in a.jobs):
            if a.mode == "examples":
                a.status = "evaluated"
                a.stage = "calculating"
            else:
                a.stage = "chain"
                a.chain_started_at = now
                for i, offset in enumerate(a.schedule):
                    case = f"case{i + 1}"
                    ref = (
                        f"trial-{sha256(f'{a.task_id}:chain:{i}'.encode()).hexdigest()[:10]}"
                        if i % 2 == 0
                        else None
                    )
                    source = {"order_ref": ref}
                    a.jobs.append(
                        Job(
                            self._test_id(a, "chain", i + 1, "s1"),
                            "s1",
                            "sc1" if ref else "sc2",
                            "chain",
                            case,
                            now + timedelta(seconds=offset),
                            source,
                            self._check(source),
                        )
                    )
        if a.stage == "chain" and now >= a.chain_started_at + timedelta(seconds=60):
            active = any(
                j.stage == "chain" and j.issued_at and j.passed is None for j in a.jobs
            )
            if not active:
                a.status = "evaluated"
                a.stage = "calculating"

    def input(self, token: str, request_id: str):
        check_id(request_id)
        with self.lock:
            a = self._authorized(token)
            now = self.clock()
            self._tick(a, now)
            if a.status == "failed":
                raise SandboxError(409, "JOB_CLOSED")
            if request_id in a.pulls:
                state, test_id = a.pulls[request_id]
                if state == "job":
                    job = next(j for j in a.jobs if j.test_id == test_id)
                    if job.reason == "TEST_EXPIRED":
                        raise SandboxError(410, "TEST_EXPIRED")
                    if job.passed is not None:
                        raise SandboxError(409, "JOB_CLOSED")
                    return self._job_response(job)
                return {
                    "state": state,
                    **({"retry_after_ms": 500} if state == "wait" else {}),
                }
            if a.status == "evaluated":
                a.pulls[request_id] = ("finished", None)
                return {"state": "finished"}
            if a.status == "waiting_for_connection":
                # /info does not start the clock, only an authenticated, valid first /input.
                a.status = "running"
                a.started_at = now
                for job in a.jobs:
                    job.ready_at = now
            active = sum(j.issued_at is not None and j.passed is None for j in a.jobs)
            available = next(
                (
                    j
                    for j in a.jobs
                    if j.stage == a.stage
                    and j.issued_at is None
                    and j.ready_at <= now
                    and (
                        a.stage != "chain"
                        or now < a.chain_started_at + timedelta(seconds=60)
                    )
                ),
                None,
            )
            if active < 4 and available is not None:
                available.issued_at = now
                timeout = 120 if a.stage == "nodes" else 10
                available.deadline_at = min(
                    now + timedelta(seconds=timeout), a.expires_at
                )
                a.pulls[request_id] = ("job", available.test_id)
                return self._job_response(available)
            a.pulls[request_id] = ("wait", None)
            return {"state": "wait", "retry_after_ms": 500}

    @staticmethod
    def _job_response(job):
        return {
            "state": "job",
            "test_id": job.test_id,
            "node_id": job.node_id,
            "schema_version": "sch1",
            "deadline_at": utc(job.deadline_at),
            "input": deepcopy(job.input),
        }

    def output(self, token: str, body: dict):
        if set(body) not in (
            {"test_id", "node_id", "schema_version", "output"},
            {"test_id", "node_id", "schema_version", "output", "reported_ms"},
        ):
            raise SandboxError(400, "INVALID_REQUEST")
        for key in ("test_id", "node_id", "schema_version"):
            check_id(body[key])
        if "reported_ms" in body and (
            not isinstance(body["reported_ms"], str)
            or DECIMAL.fullmatch(body["reported_ms"]) is None
        ):
            raise SandboxError(400, "INVALID_REQUEST")
        with self.lock:
            a = self._authorized(token)
            now = self.clock()
            self._tick(a, now)
            job = next(
                (
                    j
                    for j in a.jobs
                    if j.test_id == body["test_id"] and j.issued_at is not None
                ),
                None,
            )
            if job is None:
                raise SandboxError(404, "TEST_NOT_FOUND")
            if body["node_id"] != job.node_id:
                raise SandboxError(409, "NODE_MISMATCH")
            if body["schema_version"] != "sch1":
                raise SandboxError(409, "SCHEMA_MISMATCH")
            schema = CHECK if job.node_id == "s1" else SEND
            if job.body is not None:
                if body != job.body or not matches(body["output"], schema):
                    raise SandboxError(409, "OUTPUT_CONFLICT")
                return {"test_id": job.test_id, "status": "accepted"}
            if job.reason == "TEST_EXPIRED" or now > job.deadline_at:
                job.reason = "TEST_EXPIRED"
                job.passed = False
                self._tick(a, now)
                raise SandboxError(410, "TEST_EXPIRED")
            if a.status == "failed":
                raise SandboxError(409, "JOB_CLOSED")
            if not matches(body["output"], schema):
                raise SandboxError(422, "OUTPUT_INVALID")
            job.body = deepcopy(body)
            job.output = deepcopy(body["output"])
            job.accepted_at = now
            job.passed = job.output == job.expected
            job.reason = None if job.passed else "INCORRECT_RESULT"
            if job.stage == "chain" and job.node_id == "s1":
                # Crucial: next step consumes the ACTUAL accepted shape, never the oracle.
                value = deepcopy(job.output)
                case_index = int(job.case_id[4:])
                a.jobs.append(
                    Job(
                        self._test_id(a, "chain", case_index, "s2"),
                        "s2",
                        "sc3" if value["valid"] else "sc4",
                        "chain",
                        job.case_id,
                        now,
                        value,
                        self._expected("s2", value),
                    )
                )
            self._tick(a, now)
            return {"test_id": job.test_id, "status": "accepted"}

    def mark_platform_failed(self, submission_id: str, reason: str):
        # Trusted operator boundary: only fixed, safe reason codes; no raw exception text.
        if reason not in {"SCHEDULER_FAILURE", "STORAGE_FAILURE", "INTERNAL_FAILURE"}:
            raise ValueError("unsafe failure reason")
        with self.lock:
            a = self.attempts[submission_id]
            a.status = "failed"
            a.stage = "calculating"
            a.failure = reason

    def submission(self, submission_id: str):
        with self.lock:
            a = self.attempts[submission_id]
            self._tick(a, self.clock())
            return {
                "submission_id": a.submission_id,
                "task_id": a.task_id,
                "implementation_id": a.implementation_id,
                "title": a.title,
                "mode": a.mode,
                "schema_version": "sch1",
                "status": a.status,
                "stage": a.stage if a.status == "running" else None,
                "estimate_id": a.estimate_id,
                "estimate_revision": a.estimate_revision,
                "eligibility": (
                    "unresolved"
                    if a.failure
                    else "not_applicable"
                    if a.mode == "examples"
                    else "pending"
                ),
                "solution_id": None,
                "notice": "Сбой песочницы; оценка не определена."
                if a.failure
                else None,
            }

    def results(self, submission_id: str):
        with self.lock:
            a = self.attempts[submission_id]
            self._tick(a, self.clock())
            if a.status not in {"evaluated", "failed"}:
                raise SandboxError(409, "RESULTS_NOT_READY")
            stages = (
                []
                if a.failure
                else [
                    self._summary(a, stage)
                    for stage in (
                        ("nodes",) if a.mode == "examples" else ("nodes", "chain")
                    )
                ]
            )
            details = (
                [
                    {
                        "test_id": j.test_id,
                        "step_id": j.node_id,
                        "input": deepcopy(j.input),
                        "expected": deepcopy(j.expected),
                        "actual": deepcopy(j.output),
                        "passed": j.passed is True,
                        "reason": j.reason,
                    }
                    for j in a.jobs
                    if j.issued_at
                ]
                if a.mode == "examples" and not a.failure
                else None
            )
            return {
                "submission_id": submission_id,
                "mode": a.mode,
                "stage_summary": stages,
                "details": details,
                "eligibility": self.submission(submission_id)["eligibility"],
                "estimate_revision": None,  # Current E4/E5 revision belongs to Backend.
                "notice": (
                    "Сбой песочницы; оценка не определена."
                    if a.failure
                    else "Испытания завершены; допуск и пересчёт ожидают Backend."
                    if a.mode == "evaluation"
                    else None
                ),
            }

    @staticmethod
    def _summary(a: Attempt, stage: str):
        jobs = [j for j in a.jobs if j.stage == stage and j.issued_at]
        result = {
            "stage": stage,
            "assigned": len(jobs),
            "passed": sum(j.passed is True for j in jobs),
            "timed_out": sum(j.reason == "TEST_EXPIRED" for j in jobs),
        }

        def mean(values):
            return str(sum(values) / len(values)) if values else None

        result["mean_wait_ms"] = mean(
            [
                Decimal(str((j.issued_at - j.ready_at).total_seconds())) * 1000
                for j in jobs
            ]
        )
        result["mean_elapsed_ms"] = mean(
            [
                Decimal(str((j.accepted_at - j.issued_at).total_seconds())) * 1000
                for j in jobs
                if j.accepted_at
            ]
        )
        result["mean_reported_ms"] = mean(
            [
                Decimal(j.body["reported_ms"])
                for j in jobs
                if j.body and "reported_ms" in j.body
            ]
        )
        return result

    def observations(self, submission_id: str):
        """Private Backend handoff. Counts business arrivals, not node invocations."""
        with self.lock:
            a = self.attempts[submission_id]
            self._tick(a, self.clock())
            if a.failure:
                return {
                    "submission_id": submission_id,
                    "unresolved": True,
                    "reason": a.failure,
                    "measurements": None,
                }
            end = (
                (a.chain_started_at + timedelta(seconds=60))
                if a.chain_started_at
                else None
            )
            chain = [j for j in a.jobs if j.stage == "chain"]
            completed = [
                j
                for j in chain
                if j.node_id == "s2" and j.accepted_at and j.accepted_at <= end
            ]
            correct = [
                j
                for j in completed
                if j.passed
                and next(
                    s for s in chain if s.case_id == j.case_id and s.node_id == "s1"
                ).passed
            ]
            return {
                "submission_id": submission_id,
                "unresolved": False,
                "schema_version": "sch1",
                "mode": a.mode,
                "implementation_id": a.implementation_id,
                "estimate_id": a.estimate_id,
                "estimate_revision": a.estimate_revision,
                "schedule_source": a.schedule_source,
                "window_seconds": 60 if end else None,
                "business": {
                    "arrived": (
                        sum(
                            j.ready_at <= min(self.clock(), end, a.expires_at)
                            for j in chain
                            if j.node_id == "s1"
                        )
                        if end
                        else 0
                    ),
                    "completed_in_window": len(completed),
                    "correct_in_window": len(correct),
                },
                "jobs": [
                    {
                        "test_id": j.test_id,
                        "step_id": j.node_id,
                        "scenario_id": j.scenario_id,
                        "stage": j.stage,
                        "case_id": j.case_id,
                        "ready_at": utc(j.ready_at),
                        "issued_at": utc(j.issued_at) if j.issued_at else None,
                        "accepted_at": utc(j.accepted_at) if j.accepted_at else None,
                        "deadline_at": utc(j.deadline_at) if j.deadline_at else None,
                        "outcome": (
                            "passed"
                            if j.passed
                            else "failed"
                            if j.passed is False
                            else "unissued"
                            if not j.issued_at
                            else "pending"
                        ),
                        "reason": j.reason,
                        "wait_ms": (
                            str(
                                Decimal(str((j.issued_at - j.ready_at).total_seconds()))
                                * 1000
                            )
                            if j.issued_at
                            else None
                        ),
                        "elapsed_ms": (
                            str(
                                Decimal(
                                    str((j.accepted_at - j.issued_at).total_seconds())
                                )
                                * 1000
                            )
                            if j.accepted_at
                            else None
                        ),
                        "reported_ms": j.body.get("reported_ms") if j.body else None,
                    }
                    for j in a.jobs
                ],
            }
