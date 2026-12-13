"""Synthetic Backend vs. the public AI contract. Only the test observer reads ai_runs."""

import asyncio
import multiprocessing
import os
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier, Event

import httpx
import psycopg
import pytest
from delivery_client import DeliveryClient, parse_reply, retry_at, save
from fastapi.testclient import TestClient

from app.api import create_app
from app.providers import FakeProvider
from app.worker import Worker

NOW = datetime(2026, 1, 1, tzinfo=UTC)  # logical scheduler time, not the PostgreSQL lease clock
POLL = timedelta(seconds=2)
COMMAND = {
    "profile_id": "p-17",
    "dialog_id": "d-42",
    "message_id": "m-108",
    "run_id": "r-9001",
    "agent_id": "analyst",
}
QUESTION = "Какие сроки утверждены?"
ANSWER = "Пятница предложена, но срок пока не утверждён."


@pytest.fixture(scope="module")
def delivery_schema(cluster, schema):
    with psycopg.connect(cluster["backend"]) as db:
        db.execute(Path(__file__).with_name("delivery.sql").read_text(encoding="utf-8"))


@pytest.fixture
def backend(cluster, delivery_schema):
    # Override the T2 seed: this dialog starts empty, with no pre-existing input or answer.
    with psycopg.connect(cluster["backend"], autocommit=True) as db:
        db.execute("TRUNCATE deliveries, messages, dialogs")
        db.execute("INSERT INTO dialogs(profile_id,dialog_id) VALUES ('p-17','d-42')")
        yield db


def observe(owner, backend, expected_runs, expected_answers, *, active=0):
    runs, jobs, pending = owner.execute("""
        SELECT count(DISTINCT run_id), count(*),
               count(*) FILTER (WHERE status IN ('queued','running')) FROM ai_runs
    """).fetchone()
    answers = backend.execute("""
        SELECT a.run_id, u.message_id, a.content, a.written_by
        FROM messages a JOIN messages u ON u.input_run=a.run_id
        JOIN dialogs d ON d.profile_id=a.profile_id AND d.dialog_id=a.dialog_id
        WHERE a.role='assistant' AND NOT a.hidden AND NOT a.deleted
          AND a.ai_allowed AND d.ai_allowed
        ORDER BY a.position
    """).fetchall()
    print(f"runs={runs} jobs={jobs} active={pending} visible={len(answers)}")
    assert (runs, jobs, pending) == (expected_runs, expected_runs, active)
    assert answers == [(*a, "backend") for a in expected_answers]
    assert backend.execute("SELECT count(*) FROM messages WHERE role='assistant'").fetchone() == (
        len(answers),
    )


ONE = [("r-9001", "m-108", ANSWER)]


def test_save_rolls_back_both_records_on_intent_failure(backend):
    backend.execute("ALTER TABLE deliveries ADD CONSTRAINT reject_intent CHECK (false)")
    try:
        with pytest.raises(psycopg.errors.CheckViolation):
            save(backend, COMMAND, QUESTION, NOW)
        assert backend.execute("SELECT count(*) FROM messages").fetchone() == (0,)
        assert backend.execute("SELECT count(*) FROM deliveries").fetchone() == (0,)
    finally:
        backend.execute("ALTER TABLE deliveries DROP CONSTRAINT reject_intent")


def test_restart_before_post(owner, backend, cluster, client, worker_dsn):
    with psycopg.connect(cluster["backend"], autocommit=True) as first:
        save(first, COMMAND, QUESTION, NOW)
    observe(owner, backend, 0, [])
    assert backend.execute("""
        SELECT profile_id,dialog_id,message_id,agent_id,content,d.run_id,d.phase
        FROM messages m JOIN deliveries d ON m.input_run=d.run_id
    """).fetchall() == [("p-17", "d-42", "m-108", "analyst", QUESTION, "r-9001", "send")]
    restarted = DeliveryClient(backend, client)
    assert restarted.tick(NOW) == "poll"
    observe(owner, backend, 1, [], active=1)
    assert restarted.tick(NOW) is None
    assert restarted.tick(NOW + POLL) == "poll"
    assert Worker(worker_dsn, FakeProvider(ANSWER)).run_once()
    assert restarted.tick(NOW + 2 * POLL) == "delivered"
    assert restarted.tick(NOW + 3 * POLL) is None
    observe(owner, backend, 1, ONE)


def connect(port, token):
    return httpx.Client(
        base_url=f"http://127.0.0.1:{port}",
        timeout=5,
        trust_env=False,
        headers={"Authorization": f"Bearer {token}"},
    )


def first_post(dsn, port, token):
    def lose_ack(response):
        # Die at the transport boundary before the delivery client gets the response.
        assert response.request.method == "POST" and response.status_code == 202
        os._exit(73)

    with psycopg.connect(dsn, autocommit=True) as db, connect(port, token) as http:
        save(db, COMMAND, QUESTION, NOW)
        http.event_hooks["response"].append(lose_ack)
        DeliveryClient(db, http).tick(NOW)


def spawn_backend(cluster, port, token):
    process = multiprocessing.get_context("spawn").Process(
        target=first_post, args=(cluster["backend"], port, token)
    )
    process.start()
    return process


def wait_for(check, timeout=10):
    deadline = time.monotonic() + timeout
    while not check():
        if time.monotonic() >= deadline:
            pytest.fail("Expected database state not reached before deadline")
        time.sleep(0.01)


def test_delivery_demo_lost_post_restart(owner, backend, cluster, token, worker_dsn, loopback):
    with loopback() as port:
        process = spawn_backend(cluster, port, token)
        try:
            process.join(12)
            assert process.exitcode == 73
        finally:
            if process.is_alive():
                process.terminate()
                process.join(5)
        assert backend.execute("SELECT phase FROM deliveries").fetchall() == [("unknown",)]
        print("POST committed; Backend process exited before consuming the acknowledgement")
        observe(owner, backend, 1, [], active=1)

    with loopback(AI_WORKER_DATABASE_URL=worker_dsn, AI_TEST_REPLY=ANSWER) as port:
        wait_for(lambda: owner.execute("SELECT status FROM ai_runs").fetchall() == [("succeeded",)])
        print("AI restarted with worker; no connected Backend")
        observe(owner, backend, 1, [])
        with (
            psycopg.connect(cluster["backend"], autocommit=True) as db,
            connect(port, token) as http,
        ):
            calls = []
            http.event_hooks["request"].append(
                lambda request: calls.append((request.method, str(request.url)))
            )
            restarted = DeliveryClient(db, http)
            assert restarted.tick(NOW) == "delivered"
            assert restarted.tick(NOW + POLL) is None
            assert calls == [
                (
                    "GET",
                    f"http://127.0.0.1:{port}/api/v1/runs/r-9001?profile_id=p-17&dialog_id=d-42",
                )
            ]
        print("Backend restarted: GET only, delivery committed")
        observe(owner, backend, 1, ONE)
        assert owner.execute("SELECT attempt,provider_calls FROM ai_runs").fetchall() == [(1, 1)]
        assert backend.execute("SELECT phase FROM deliveries").fetchall() == [("delivered",)]


def test_uncertain_post_in_flight(owner, backend, cluster, token, worker_dsn, loopback):
    def wait_inserts(n):
        wait_for(
            lambda: (
                owner.execute("""
            SELECT count(DISTINCT pid) FROM pg_locks WHERE relation='public.ai_runs'::regclass
            AND mode='RowExclusiveLock' AND NOT granted
        """).fetchone()
                == (n,)
            ),
            timeout=4,
        )

    with loopback() as port, connect(port, token) as http, ThreadPoolExecutor(1) as pool:
        events = []
        http.event_hooks["response"].append(
            lambda res: events.append((res.request.method, res.status_code))
        )
        recovered = DeliveryClient(backend, http)
        with owner.transaction():
            owner.execute("LOCK TABLE ai_runs IN SHARE MODE")
            old = spawn_backend(cluster, port, token)
            try:
                wait_inserts(1)
                assert old.is_alive()
                assert backend.execute("""
                    SELECT count(*) FROM pg_stat_activity WHERE usename=current_user
                      AND pid <> pg_backend_pid() AND xact_start IS NOT NULL
                """).fetchone() == (0,)
            finally:
                if old.is_alive():
                    old.terminate()
                old.join(5)
            assert not old.is_alive()
            assert recovered.tick(NOW) == "send"
            repeat = pool.submit(recovered.tick, NOW)
            wait_inserts(2)
            assert not repeat.done()
        assert repeat.result(timeout=7) == "poll"
        assert events[0] == ("GET", 404) and events[1] in [("POST", 200), ("POST", 202)]
        assert owner.execute("SELECT run_id,message_id FROM ai_runs").fetchall() == [
            ("r-9001", "m-108")
        ]
        observe(owner, backend, 1, [], active=1)
        assert Worker(worker_dsn, FakeProvider(ANSWER)).run_once()
        assert recovered.tick(NOW + POLL) == "delivered"
        observe(owner, backend, 1, ONE)


@pytest.mark.parametrize("revoke_at", ["before_get", "after_get", "during_repeat"])
def test_unknown_404_never_bypasses_access(backend, owner, client, revoke_at):
    save(backend, COMMAND, QUESTION, NOW)
    calls = []

    class Interrupted(Exception):
        pass

    def intercept(req):
        calls.append(req.method)
        if len(calls) == 1:
            raise Interrupted
        if len(calls) == 3:
            assert revoke_at == "during_repeat"
            backend.execute("UPDATE dialogs SET ai_allowed=false")

    client.event_hooks["request"].append(intercept)
    with pytest.raises(Interrupted):
        DeliveryClient(backend, client).tick(NOW)
    if revoke_at == "before_get":
        backend.execute("UPDATE messages SET hidden=true")
    restarted = DeliveryClient(backend, client)
    phase = restarted.tick(NOW)
    if revoke_at != "before_get":
        assert phase == "send"
        if revoke_at == "after_get":
            backend.execute("UPDATE dialogs SET ai_allowed=false")
        phase = restarted.tick(NOW)
    assert phase == "blocked"
    assert restarted.tick(NOW + POLL) is None
    assert calls == ["POST", "GET"] + (["POST"] if revoke_at == "during_repeat" else [])
    observe(owner, backend, 0, [])


class PausedProvider(FakeProvider):
    def __init__(self):
        super().__init__(ANSWER)
        self.started, self.resume = Event(), Event()

    async def agenerate(self, request):
        self.started.set()
        if not await asyncio.to_thread(self.resume.wait, 10):
            raise AssertionError("Missing provider release")
        return await super().agenerate(request)


def test_backend_down_while_running(backend, owner, cluster, ai_dsn, token, worker_dsn):
    model = PausedProvider()
    app = create_app(ai_dsn, token, worker=Worker(worker_dsn, model, timeout=12))
    with TestClient(app, headers={"Authorization": f"Bearer {token}"}) as server:
        try:
            with psycopg.connect(cluster["backend"], autocommit=True) as db:
                save(db, COMMAND, QUESTION, NOW)
                active = DeliveryClient(db, server)
                assert active.tick(NOW) == "poll" and model.started.wait(5)
                assert active.tick(NOW + POLL) == "poll"
                assert owner.execute("SELECT status FROM ai_runs").fetchall() == [("running",)]
                del active
        finally:
            model.resume.set()
        wait_for(lambda: owner.execute("SELECT status FROM ai_runs").fetchall() == [("succeeded",)])
        observe(owner, backend, 1, [])
        methods = []
        server.event_hooks["request"].append(lambda req: methods.append(req.method))
        assert DeliveryClient(backend, server).tick(NOW + 2 * POLL) == "delivered"
        assert methods == ["GET"] and len(model.calls) == 1
        observe(owner, backend, 1, ONE)


@pytest.fixture
def completed(backend, client, worker_dsn):
    save(backend, COMMAND, QUESTION, NOW)
    delivery = DeliveryClient(backend, client)
    assert delivery.tick(NOW) == "poll"
    assert Worker(worker_dsn, FakeProvider(ANSWER)).run_once()
    return delivery


def test_two_concurrent_reads_of_success(completed, backend, owner, client, cluster):
    first_read = Event()
    both = Barrier(2, timeout=5)
    reads = []

    def hold(response):
        response.read()
        reads.append((response.request.method, response.status_code, response.json()["status"]))
        first_read.set()
        both.wait()

    def read():
        with psycopg.connect(cluster["backend"], autocommit=True) as db:
            return DeliveryClient(db, client).tick(NOW + POLL)

    client.event_hooks["response"].append(hold)
    with ThreadPoolExecutor(2) as pool:
        # Do not race SKIP LOCKED: the first tick must have committed and received GET.
        first = pool.submit(read)
        assert first_read.wait(4)
        results = [first, pool.submit(read)]
        assert sorted(f.result(timeout=8) for f in results) == ["delivered", "stale"]
    assert reads == [("GET", 200, "succeeded")] * 2
    assert backend.execute("SELECT phase FROM deliveries").fetchall() == [("delivered",)]
    observe(owner, backend, 1, ONE)


@pytest.mark.parametrize("stored,expected", [(ANSWER, "delivered"), ("Другой ответ", "conflict")])
def test_already_written_reply_is_never_overwritten(completed, owner, backend, stored, expected):
    backend.execute(
        """
        INSERT INTO messages(profile_id,dialog_id,message_id,position,role,content,agent_id,run_id)
        VALUES ('p-17','d-42','m-109',2,'assistant',%s,'analyst','r-9001')
    """,
        (stored,),
    )
    rows = "SELECT xmin,ctid,* FROM messages ORDER BY position"
    before = backend.execute(rows).fetchall()
    assert completed.tick(NOW + POLL) == expected
    assert backend.execute(rows).fetchall() == before
    assert backend.execute("SELECT phase FROM deliveries").fetchall() == [(expected,)]
    observe(owner, backend, 1, [("r-9001", "m-108", stored)])


def test_reply_and_receipt_are_atomic(completed, backend, owner, client):
    backend.execute("ALTER TABLE deliveries ADD CONSTRAINT refuse CHECK (phase<>'delivered')")
    try:
        with pytest.raises(psycopg.errors.CheckViolation):
            completed.tick(NOW + POLL)
        observe(owner, backend, 1, [])
        assert backend.execute("SELECT phase FROM deliveries").fetchall() == [("poll",)]
    finally:
        backend.execute("ALTER TABLE deliveries DROP CONSTRAINT refuse")
    assert DeliveryClient(backend, client).tick(NOW + POLL) == "delivered"
    observe(owner, backend, 1, ONE)


def test_failed_is_not_an_assistant_message(backend, owner, client, worker_dsn):
    save(backend, COMMAND, QUESTION, NOW)
    delivery = DeliveryClient(backend, client)
    assert delivery.tick(NOW) == "poll"
    assert Worker(worker_dsn, FakeProvider(TimeoutError("private"))).run_once()
    assert delivery.tick(NOW + POLL) == "failed"
    assert delivery.tick(NOW + 2 * POLL) is None
    assert backend.execute("SELECT phase,diagnostic FROM deliveries").fetchall() == [
        ("failed", "PROVIDER_UNAVAILABLE")
    ]
    observe(owner, backend, 1, [])


@pytest.mark.parametrize(
    "revoke", ["UPDATE dialogs SET ai_allowed=false", "UPDATE messages SET deleted=true"]
)
def test_revoked_after_successful_get(completed, owner, backend, client, revoke):
    def revoke_before_commit(response):
        response.read()
        assert response.status_code == 200 and response.json()["status"] == "succeeded"
        backend.execute(revoke)

    client.event_hooks["response"].append(revoke_before_commit)
    assert completed.tick(NOW + POLL) == "blocked"
    assert completed.tick(NOW + 2 * POLL) is None
    observe(owner, backend, 1, [])


def test_reverse_completion_same_dialog(backend, owner, client, worker_dsn):
    second = COMMAND | {"run_id": "r-9002", "message_id": "m-110"}
    delivery = DeliveryClient(backend, client)
    model = PausedProvider()
    save(backend, COMMAND, QUESTION, NOW)
    assert delivery.tick(NOW) == "poll"
    with ThreadPoolExecutor(1) as pool:
        slow = pool.submit(Worker(worker_dsn, model, timeout=12).run_once)
        try:
            assert model.started.wait(5)
            save(backend, second, "Другой вопрос", NOW)
            assert delivery.tick(NOW) == "poll"
            fast = FakeProvider("Второй ответ")
            assert Worker(worker_dsn, fast).run_once()
            assert fast.calls[0].dialogue[-1] == "Другой вопрос"
            assert delivery.tick(NOW + POLL) == "poll"  # r-9001 still running
            assert delivery.tick(NOW + POLL) == "delivered"
            second_answer = [("r-9002", "m-110", "Второй ответ")]
            observe(owner, backend, 2, second_answer, active=1)
        finally:
            model.resume.set()
        assert slow.result(timeout=6)
    assert delivery.tick(NOW + 2 * POLL) == "delivered"
    assert len(model.calls) == 1 and model.calls[0].dialogue == (QUESTION,)
    observe(owner, backend, 2, second_answer + ONE)


def test_only_backend_writes_answers(completed, owner, backend, cluster):
    for role in ("ai", "ai_worker"):
        with psycopg.connect(cluster[role], autocommit=True) as db:
            assert db.execute("SELECT current_user").fetchone() == (role,)
            for sql in (
                """INSERT INTO messages(profile_id,dialog_id,message_id,position,role,
                content,agent_id,run_id) VALUES ('p-17','d-42','m-109',2,'assistant','x',
                'analyst','r-9001')""",
                "UPDATE messages SET hidden=true",
                "DELETE FROM messages",
                "UPDATE deliveries SET phase='delivered'",
            ):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    db.execute(sql)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        backend.execute("UPDATE ai_runs SET result_text='x'")
    assert completed.tick(NOW + POLL) == "delivered"
    observe(owner, backend, 1, ONE)


def test_get_timeout_stays_get_and_defers_across_restart(
    completed, client, backend, owner, cluster
):
    seen = []

    def timeout(response):
        seen.append(response.request.method)
        raise httpx.ReadTimeout("synthetic lost GET", request=response.request)

    client.event_hooks["response"].append(timeout)
    now = NOW + POLL
    for count, interval in enumerate((2, 4, 8, 16, 30), 1):
        assert DeliveryClient(backend, client).tick(now) == "retry"
        phase, when, failures = backend.execute(
            "SELECT phase,next_at,failures FROM deliveries"
        ).fetchone()
        assert phase == "poll" and failures == count
        assert interval <= (when - now).total_seconds() <= interval + 0.25
        assert completed.tick(when - timedelta(microseconds=1)) is None
        now = when
    assert completed.tick(now) == "deferred"
    assert completed.tick(now + timedelta(days=1)) is None
    assert backend.execute("SELECT phase,next_at,diagnostic FROM deliveries").fetchall() == [
        ("poll", None, "TRANSPORT")
    ]
    observe(owner, backend, 1, [])
    client.event_hooks["response"].remove(timeout)
    client.event_hooks["request"].append(lambda req: seen.append(req.method))
    with psycopg.connect(cluster["backend"], autocommit=True) as db:
        restarted = DeliveryClient(db, client)
        assert restarted.resume_deferred(now) == 1
        assert restarted.tick(now) == "delivered"
        assert restarted.resume_deferred(now) == 0
    assert seen == ["GET"] * 7
    observe(owner, backend, 1, ONE)


def test_ambiguous_post_timeout_reconciles_get_only(owner, backend, client, worker_dsn):
    save(backend, COMMAND, QUESTION, NOW)
    seen = []

    def lost(response):
        seen.append((response.request.method, response.status_code))
        if len(seen) == 1:
            raise httpx.ReadTimeout("lost acknowledgement", request=response.request)

    client.event_hooks["response"].append(lost)
    assert DeliveryClient(backend, client).tick(NOW) == "retry"
    assert Worker(worker_dsn, FakeProvider(ANSWER)).run_once()
    assert DeliveryClient(backend, client).tick(NOW + timedelta(seconds=3)) == "delivered"
    assert seen == [("POST", 202), ("GET", 200)]
    observe(owner, backend, 1, ONE)


def test_failed_post_commit_first_get_then_replay_same_body(backend, owner, client, worker_dsn):
    save(backend, COMMAND, QUESTION, NOW)
    owner.execute("""
        CREATE FUNCTION abort_request() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'synthetic commit failure'; END; $$;
        CREATE CONSTRAINT TRIGGER refuse_run AFTER INSERT ON ai_runs
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION abort_request()
    """)
    trace = []

    def monitor(response):
        request = response.request
        trace.append((request.method, response.status_code, request.content))

    client.event_hooks["response"].append(monitor)
    delivery = DeliveryClient(backend, client)
    try:
        assert delivery.tick(NOW) == "retry"
    finally:
        owner.execute("DROP TRIGGER refuse_run ON ai_runs; DROP FUNCTION abort_request()")
    observe(owner, backend, 0, [])
    restart = DeliveryClient(backend, client)
    now = NOW + timedelta(seconds=3)
    assert restart.tick(now) == "send"
    assert restart.tick(now) == "poll"
    assert Worker(worker_dsn, FakeProvider(ANSWER)).run_once()
    assert restart.tick(now + POLL) == "delivered"
    assert [t[:2] for t in trace] == [("POST", 500), ("GET", 404), ("POST", 202), ("GET", 200)]
    assert trace[0][2] == trace[2][2]
    observe(owner, backend, 1, ONE)


def test_rejected_command_not_retried(backend, owner, client):
    save(backend, COMMAND | {"agent_id": "unknown"}, QUESTION, NOW)
    delivery = DeliveryClient(backend, client)
    assert delivery.tick(NOW) == "rejected"
    assert delivery.tick(NOW + POLL) is None
    assert backend.execute("SELECT diagnostic FROM deliveries").fetchall() == [("UNKNOWN_AGENT",)]
    observe(owner, backend, 0, [])


def test_delivery_demo_checkpoint_and_client_restart(
    backend, owner, token, worker_dsn, loopback, cluster
):
    # Reject only the final publication, not the preceding checkpoint commit.
    owner.execute("""
        CREATE FUNCTION abort_final() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'synthetic publication failure'; END; $$;
        CREATE CONSTRAINT TRIGGER refuse_final AFTER UPDATE ON ai_runs
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.status='succeeded')
        EXECUTE FUNCTION abort_final()
    """)
    try:
        with loopback(AI_WORKER_DATABASE_URL=worker_dsn, AI_TEST_REPLY=ANSWER) as port:
            with (
                psycopg.connect(cluster["backend"], autocommit=True) as db,
                connect(port, token) as first,
            ):
                save(db, COMMAND, QUESTION, NOW)
                assert DeliveryClient(db, first).tick(NOW) == "poll"
            wait_for(
                lambda: (
                    owner.execute("SELECT checkpoint_text FROM ai_runs").fetchall() == [(ANSWER,)]
                )
            )
    finally:
        owner.execute("DROP TRIGGER refuse_final ON ai_runs; DROP FUNCTION abort_final()")
    print("Backend disconnected; AI stopped after durable checkpoint, before final commit")
    observe(owner, backend, 1, [], active=1)
    assert owner.execute(
        "SELECT status,attempt,provider_calls,result_text FROM ai_runs"
    ).fetchall() == [("running", 1, 1, None)]
    assert (
        owner.execute("""
        UPDATE ai_runs SET lease_until=clock_timestamp()-interval '1 second'
        WHERE run_id='r-9001' AND status='running'
    """).rowcount
        == 1
    )
    with loopback(AI_WORKER_DATABASE_URL=worker_dsn, AI_TEST_REPLY="Do not regenerate") as port:
        wait_for(lambda: owner.execute("SELECT status FROM ai_runs").fetchall() == [("succeeded",)])
        row = owner.execute("SELECT attempt,provider_calls,result_text FROM ai_runs").fetchone()
        assert row == (2, 1, ANSWER)
        print(f"AI restarted: attempt={row[0]} provider reservations={row[1]}")
        with connect(port, token) as second:
            assert DeliveryClient(backend, second).tick(NOW + POLL) == "delivered"
        observe(owner, backend, 1, ONE)


@pytest.mark.parametrize("value", ["60", "Thu, 01 Jan 2026 00:01:00 GMT"])
def test_retry_after_is_a_lower_bound(value):
    assert retry_at(NOW, 0, value) == NOW + timedelta(minutes=1)
    assert retry_at(NOW, 0, "not-a-date") >= NOW + POLL


def test_unrelated_success_never_goes_to_another_input(
    completed, backend, client, owner, worker_dsn
):
    # Fault at the request boundary: return a genuine response for a different public run.
    second = COMMAND | {"run_id": "r-9002", "message_id": "m-110"}
    save(backend, second, "Второй вопрос", NOW)
    assert completed.tick(NOW) == "poll"
    assert Worker(worker_dsn, FakeProvider("Второй ответ")).run_once()

    def wrong_run(request):
        request.url = request.url.copy_with(path="/api/v1/runs/r-9002")

    client.event_hooks["request"].append(wrong_run)
    assert completed.tick(NOW + POLL) == "retry"
    client.event_hooks["request"].remove(wrong_run)
    observe(owner, backend, 2, [])
    assert completed.tick(NOW + POLL) == "delivered"
    assert completed.tick(NOW + timedelta(seconds=5)) == "delivered"
    observe(owner, backend, 2, [("r-9002", "m-110", "Второй ответ")] + ONE)


def test_ambiguous_proxy_body_keeps_pending_intent(completed, owner, backend, client):
    def damaged_body(response):
        # Simulate a transport decoding failure after a real GET.
        response.read()
        raise httpx.DecodingError("truncated HTTP response", request=response.request)

    client.event_hooks["response"].append(damaged_body)
    assert completed.tick(NOW + POLL) == "retry"
    observe(owner, backend, 1, [])
    client.event_hooks["response"].remove(damaged_body)
    assert completed.tick(NOW + timedelta(seconds=5)) == "delivered"
    observe(owner, backend, 1, ONE)


def test_read_boundary_rejects_incomplete_or_contradictory_success(completed, client):
    url = "/api/v1/runs/r-9001?profile_id=p-17&dialog_id=d-42"
    view = client.get(url).json()
    assert view["result"] == {"text": ANSWER}
    # Unit probes on copies only. Never change the live API or the accepted response.
    for invalid in (
        view | {"result": None},
        view | {"result": {"text": "   "}},
        view | {"status": "running"},
        {k: v for k, v in view.items() if k != "error"},
    ):
        with pytest.raises(ValueError):
            parse_reply(invalid, 200, "r-9001", post=False)
    with pytest.raises(ValueError):
        parse_reply(view, 202, "r-9001", post=False)


def test_incomplete_404_cannot_authorize_replay(client):
    missing = client.get("/api/v1/runs/r-9001?profile_id=p-17&dialog_id=d-42")
    assert missing.status_code == 404
    body = missing.json()
    assert body["error"]["code"] == "NOT_FOUND"
    del body["error"]["message"]
    with pytest.raises(ValueError):
        parse_reply(body, 404, "r-9001", post=False)


def test_offline_get_recovers_over_http(completed, backend, owner, token, loopback):
    # Reserve an unlistened loopback port: a real connection refusal, not a proxy or a mock.
    methods = []

    def record(request):
        methods.append(request.method)

    with socket.socket() as offline:
        offline.bind(("127.0.0.1", 0))
        with connect(offline.getsockname()[1], token) as down:
            down.event_hooks["request"].append(record)
            assert DeliveryClient(backend, down).tick(NOW + POLL) == "retry"
    phase, diagnostic, due = backend.execute(
        "SELECT phase,diagnostic,next_at FROM deliveries"
    ).fetchone()
    assert (phase, diagnostic) == ("poll", "TRANSPORT") and due > NOW + POLL
    observe(owner, backend, 1, [])
    with loopback() as port, connect(port, token) as up:
        up.event_hooks["request"].append(record)
        assert DeliveryClient(backend, up).tick(due) == "delivered"
    assert methods == ["GET", "GET"]
    observe(owner, backend, 1, ONE)
