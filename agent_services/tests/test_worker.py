import asyncio
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import patch

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient

from app.api import create_app, from_env
from app.providers import FakeProvider
from app.registry import ANALYST, Registry
from app.worker import Worker

URL = "/api/v1/runs"
COMMAND = {
    "run_id": "r-9001",
    "profile_id": "p-17",
    "dialog_id": "d-42",
    "message_id": "m-108",
    "agent_id": "analyst",
}
LOCATION = URL + "/r-9001?profile_id=p-17&dialog_id=d-42"


def submit(client):
    response = client.post(URL, json=COMMAND)
    assert response.status_code == 202 and response.json()["status"] == "queued"


def expire(owner):
    assert (
        owner.execute("""
        UPDATE ai_runs SET lease_until=clock_timestamp()-interval '1 second'
        WHERE run_id='r-9001' AND status='running'
    """).rowcount
        == 1
    )


def test_two_claimants_one_attempt_and_expiry(client, owner, worker_dsn):
    submit(client)
    start = Barrier(2, timeout=5)

    def claim():
        with psycopg.connect(worker_dsn, autocommit=True) as db:
            start.wait()
            return db.execute("SELECT run_id, attempt, lease_key FROM ai_claim(10)").fetchone()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(claim) for _ in range(2)]
        rows = [f.result(timeout=10) for f in futures]
    assert rows.count(None) == 1
    (first,) = (r for r in rows if r)
    assert first[:2] == ("r-9001", 1)
    assert client.get(LOCATION).json()["status"] == "running"
    expire(owner)
    with psycopg.connect(worker_dsn) as db:
        second = db.execute("SELECT run_id, attempt, lease_key FROM ai_claim(10)").fetchone()
    assert second[:2] == ("r-9001", 2) and second[2] != first[2]
    assert owner.execute("SELECT count(*) FROM ai_runs").fetchone() == (1,)


def snapshot(owner):
    return owner.execute("SELECT xmin, ctid, * FROM ai_runs ORDER BY run_id").fetchall()


def test_fence_for_every_write_including_before_takeover(client, owner, worker_dsn):
    submit(client)
    with psycopg.connect(worker_dsn, autocommit=True) as db:
        (a,) = db.execute("SELECT lease_key FROM ai_claim(10)").fetchone()
        expire(owner)
        reserve = "SELECT ai_reserve('r-9001',%s,3,10)"
        save = "SELECT ai_save('r-9001',%s,'checked',1,ARRAY['m-107','m-108'])"
        publish = "SELECT ai_finish('r-9001',%s,NULL)"
        fail = "SELECT ai_finish('r-9001',%s,'EXECUTION_FAILED')"

        def rejected(key):
            before = snapshot(owner)
            for sql in (reserve, save, publish, fail):
                with pytest.raises(psycopg.errors.NoDataFound):
                    db.execute(sql, (key,))
            assert snapshot(owner) == before

        rejected(a)
        (b,) = db.execute("SELECT lease_key FROM ai_claim(10)").fetchone()
        assert db.execute(reserve, (b,)).fetchone() == (True,)
        db.execute(save, (b,))
        rejected(a)
        with pytest.raises(psycopg.errors.CheckViolation):
            db.execute(save, (b,))
        assert client.get(LOCATION).json() == {
            "run_id": "r-9001",
            "status": "running",
            "result": None,
            "error": None,
        }
        db.execute(publish, (b,))
        rejected(a)
        rejected(b)
    assert client.get(LOCATION).json()["result"] == {"text": "checked"}


def test_only_worker_can_execute_and_no_raw_writes(owner, worker_dsn, ai_dsn, backend):
    with (
        psycopg.connect(worker_dsn, autocommit=True) as worker,
        psycopg.connect(ai_dsn, autocommit=True) as http,
    ):
        assert worker.execute("SELECT current_user,session_user").fetchone() == (
            "ai_worker",
            "ai_worker",
        )
        assert worker.execute("SELECT count(*) FROM v_ai_messages_v1").fetchone() == (5,)
        for db in (worker, http, backend):
            for sql in (
                "UPDATE ai_runs SET result_text='x'",
                "DELETE FROM ai_runs",
                "SELECT lease_key, checkpoint_text FROM ai_runs",
                "SELECT ai_lock('r-9001', NULL)",
                "SET ROLE ai_owner",
            ):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    db.execute(sql)
        for db in (http, backend):
            for sql in (
                "SELECT * FROM ai_claim(10)",
                "SELECT ai_reserve('x',NULL,3,10)",
                "SELECT ai_save('x',NULL,'text',1,ARRAY['x'])",
                "SELECT ai_finish('x',NULL,'EXECUTION_FAILED')",
            ):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    db.execute(sql)
        for sql in (
            "SELECT * FROM messages",
            "UPDATE messages SET content='x'",
            "INSERT INTO messages DEFAULT VALUES",
            "UPDATE dialogs SET ai_allowed=true",
            "INSERT INTO ai_runs DEFAULT VALUES",
            "SET ROLE backend",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                worker.execute(sql)


def test_worker_uses_registered_graph_and_one_committed_checkpoint(
    client, owner, backend, worker_dsn
):
    original = backend.execute(
        "SELECT xmin, ctid, * FROM messages ORDER BY profile_id,dialog_id,position"
    ).fetchall()
    submit(client)
    provider = FakeProvider("Контрольный результат")
    worker = Worker(worker_dsn, provider)
    with patch.object(ANALYST.graph, "invoke", wraps=ANALYST.graph.invoke) as graph:
        assert worker.run_once()
        graph.assert_called_once()
    (request,) = provider.calls
    assert request.dialogue == ("Предложена пятница", "Какие сроки утверждены?")
    assert request.metadata.agent_id == "analyst"
    assert owner.execute("""
        SELECT status, attempt, provider_calls, lease_key, lease_until, state_version,
               checkpoint_text, context_ids FROM ai_runs
    """).fetchall() == [("succeeded", 1, 1, None, None, 2, None, ["m-107", "m-108"])]
    final = snapshot(owner)
    for res in (client.get(LOCATION), client.post(URL, json=COMMAND)):
        assert res.status_code == 200 and res.json() == {
            "run_id": "r-9001",
            "status": "succeeded",
            "result": {"text": "Контрольный результат"},
            "error": None,
        }
    assert not worker.run_once() and len(provider.calls) == 1
    assert snapshot(owner) == final
    assert (
        backend.execute(
            "SELECT xmin, ctid, * FROM messages ORDER BY profile_id,dialog_id,position"
        ).fetchall()
        == original
    )


def failure(client, code):
    for response in (client.get(LOCATION), client.post(URL, json=COMMAND)):
        assert response.status_code == 200
        body = response.json()
        assert body["run_id"] == "r-9001" and body["status"] == "failed"
        assert body["result"] is None and body["error"]["code"] == code
        assert set(body["error"]) == {"code", "message"}
        assert "private" not in response.text and "Traceback" not in response.text


@pytest.mark.parametrize(
    "bad", [None, "", "  ", "\u200b", "bad\x00", 1, ["text"], {"value": "text"}]
)
def test_invalid_result_is_terminal(client, owner, worker_dsn, bad):
    submit(client)
    provider = FakeProvider(bad)
    worker = Worker(worker_dsn, provider)
    assert worker.run_once()
    final = snapshot(owner)
    failure(client, "INVALID_AGENT_RESULT")
    assert not worker.run_once() and len(provider.calls) == 1
    assert snapshot(owner) == final


def test_transient_exhaustion_not_restarted_by_post(client, owner, worker_dsn, caplog):
    submit(client)
    provider = FakeProvider(TimeoutError("private-credential"))
    worker = Worker(worker_dsn, provider, max_calls=3)
    assert worker.run_once()
    final = snapshot(owner)
    failure(client, "PROVIDER_UNAVAILABLE")
    assert not worker.run_once() and len(provider.calls) == 3
    assert owner.execute("SELECT attempt, provider_calls FROM ai_runs").fetchall() == [(1, 3)]
    assert snapshot(owner) == final and "private-credential" not in caplog.text


def test_transient_then_success(client, owner, worker_dsn):
    class Flaky(FakeProvider):
        async def agenerate(self, request):
            if self.calls:
                self.response = "recovered"
            return await super().agenerate(request)

    submit(client)
    provider = Flaky(TimeoutError())
    assert Worker(worker_dsn, provider, max_calls=2).run_once()
    assert client.get(LOCATION).json()["result"] == {"text": "recovered"}
    assert len(provider.calls) == 2


def test_timeout_cancels_stalled_provider(client, worker_dsn):
    class Stalled(FakeProvider):
        cancelled = 0

        async def agenerate(self, request):
            self.calls.append(request)
            try:
                await asyncio.Event().wait()
            finally:
                self.cancelled += 1

    submit(client)
    provider = Stalled("ignored")
    assert Worker(worker_dsn, provider, max_calls=2, timeout=0.03).run_once()
    assert len(provider.calls) == provider.cancelled == 2
    failure(client, "PROVIDER_UNAVAILABLE")


def test_unexpected_error_is_not_retried(client, worker_dsn, caplog):
    class Broken(FakeProvider):
        async def agenerate(self, request):
            self.calls.append(request)
            raise RuntimeError("private-error")

    submit(client)
    provider = Broken("ignored")
    assert Worker(worker_dsn, provider).run_once()
    assert len(provider.calls) == 1
    failure(client, "EXECUTION_FAILED")
    assert "private-error" not in caplog.text


@pytest.mark.parametrize(
    "options",
    [
        {"timeout": 0},
        {"timeout": float("inf")},
        {"timeout": float("nan")},
        {"timeout": True},
        {"lease_seconds": 0},
        {"lease_seconds": 86401},
        {"lease_seconds": True},
        {"timeout": 5, "lease_seconds": 5},
        {"max_calls": 0},
        {"max_calls": False},
        {"max_calls": 1.2},
    ],
)
def test_invalid_worker_options(worker_dsn, options):
    with pytest.raises(ValueError):
        Worker(worker_dsn, FakeProvider("test"), **options)


def test_missing_worker_configuration():
    with pytest.raises(ValueError):
        Worker("  ", FakeProvider("test"))
    with pytest.raises(ValueError):
        Worker("unused", object())


def crash_process(worker_dsn, boundary):
    # Replace only the *next* operation by abrupt process exit. Previous steps, including
    # their commits, run in a fresh interpreter on the actual PostgreSQL cluster.
    script = """
import os, sys
from app.jobs import Jobs
from app.providers import FakeProvider
from app.worker import Worker

def stop(*args, **kwargs):
    os._exit(73)

setattr(Jobs, sys.argv[1], stop)
Worker(os.environ["AI_WORKER_DATABASE_URL"], FakeProvider("already computed")).run_once()
"""
    result = subprocess.run(
        [sys.executable, "-c", script, boundary],
        env={**os.environ, "AI_WORKER_DATABASE_URL": worker_dsn},
        cwd=Path(__file__).parents[1],
        capture_output=True,
        timeout=15,
    )
    assert result.returncode == 73
    assert worker_dsn.encode() not in result.stderr


@pytest.mark.parametrize(
    "boundary,attempts,calls",
    [("claim", 1, 1), ("reserve", 2, 1), ("save", 2, 2), ("publish", 2, 1)],
)
def test_process_loss_and_recovery(client, owner, worker_dsn, boundary, attempts, calls):
    submit(client)
    crash_process(worker_dsn, boundary)
    provider = FakeProvider("fresh")
    worker = Worker(worker_dsn, provider)
    if boundary != "claim":
        assert not worker.run_once()
        assert client.get(LOCATION).json() == {
            "run_id": "r-9001",
            "status": "running",
            "result": None,
            "error": None,
        }
        expire(owner)
    if boundary == "publish":
        assert owner.execute("""
            SELECT checkpoint_text, state_version, context_ids, result_text FROM ai_runs
        """).fetchall() == [("already computed", 2, ["m-107", "m-108"], None)]
    with patch.object(ANALYST.graph, "invoke", wraps=ANALYST.graph.invoke) as graph:
        assert worker.run_once()
        assert graph.call_count == len(provider.calls) == int(boundary != "publish")
    expected = "already computed" if boundary == "publish" else "fresh"
    assert client.get(LOCATION).json()["result"] == {"text": expected}
    assert owner.execute("SELECT run_id,status,attempt,provider_calls FROM ai_runs").fetchall() == [
        ("r-9001", "succeeded", attempts, calls)
    ]


def test_retry_budget_survives_unknown_provider_outcome(client, owner, worker_dsn):
    submit(client)
    crash_process(worker_dsn, "save")
    expire(owner)
    provider = FakeProvider("forbidden")
    assert Worker(worker_dsn, provider, max_calls=1).run_once()
    assert not provider.calls
    failure(client, "PROVIDER_UNAVAILABLE")


def test_checkpoint_is_per_run_even_for_same_dialog(client, backend, owner, worker_dsn):
    submit(client)
    crash_process(worker_dsn, "publish")
    backend.execute("""
        INSERT INTO messages(profile_id,dialog_id,message_id,position,role,content,agent_id,run_id)
        VALUES ('p-17','d-42','m-110',4,'user','Другой вопрос','analyst','r-9002')
    """)
    second = client.post(URL, json=COMMAND | {"run_id": "r-9002", "message_id": "m-110"})
    assert second.status_code == 202
    provider = FakeProvider("second")
    worker = Worker(worker_dsn, provider)
    assert worker.run_once()
    assert client.get(second.headers["location"]).json()["result"] == {"text": "second"}
    assert client.get(LOCATION).json()["status"] == "running"
    expire(owner)
    assert worker.run_once()
    assert client.get(LOCATION).json()["result"] == {"text": "already computed"}
    assert len(provider.calls) == 1 and provider.calls[0].dialogue[-1] == "Другой вопрос"


def test_incompatible_checkpoint_is_never_replayed(client, owner, worker_dsn):
    submit(client)
    crash_process(worker_dsn, "publish")
    expire(owner)
    provider = FakeProvider("should not run")
    newer = Registry((replace(ANALYST, state_version=3),))
    assert Worker(worker_dsn, provider, registry=newer).run_once()
    assert not provider.calls
    failure(client, "STATE_MIGRATION_FAILED")


class HeldProvider(FakeProvider):
    def __init__(self, response):
        super().__init__(response)
        self.entered, self.release = Event(), Event()

    async def agenerate(self, request):
        self.entered.set()
        if not await asyncio.to_thread(self.release.wait, 10):
            raise AssertionError("missing test release")
        return await super().agenerate(request)


@pytest.mark.parametrize("late", ["late-A", None, TimeoutError("private")])
def test_old_live_attempt_cannot_change_winner(client, owner, worker_dsn, late):
    submit(client)
    a = HeldProvider(late)
    b = FakeProvider("winner-B")
    with ThreadPoolExecutor(max_workers=1) as pool:
        slow = pool.submit(Worker(worker_dsn, a, timeout=12).run_once)
        try:
            assert a.entered.wait(5)
            with psycopg.connect(worker_dsn) as observer:
                assert observer.execute("""
                    SELECT count(*) FROM pg_stat_activity WHERE usename=current_user
                      AND pid <> pg_backend_pid() AND xact_start IS NOT NULL
                """).fetchone() == (0,)
            with owner.transaction():
                owner.execute("SELECT 1 FROM ai_runs FOR UPDATE NOWAIT")
            other = Worker(worker_dsn, b)
            assert not other.run_once() and not b.calls
            expire(owner)
            assert other.run_once() and len(b.calls) == 1
            before = snapshot(owner)
            assert client.get(LOCATION).json()["result"] == {"text": "winner-B"}
        finally:
            a.release.set()
        assert slow.result(timeout=5)
    assert len(a.calls) == 1
    assert snapshot(owner) == before
    assert owner.execute("SELECT attempt, provider_calls, result_text FROM ai_runs").fetchall() == [
        (2, 2, "winner-B")
    ]


def test_skip_locked_allows_other_run(client, owner, worker_dsn):
    submit(client)
    assert (
        client.post(URL, json=COMMAND | {"profile_id": "P-17", "run_id": "r-other"}).status_code
        == 202
    )
    provider = FakeProvider("second")
    with ThreadPoolExecutor(max_workers=1) as pool, owner.transaction():
        owner.execute("SELECT 1 FROM ai_runs WHERE run_id='r-9001' FOR UPDATE")
        assert pool.submit(Worker(worker_dsn, provider).run_once).result(timeout=5)
        assert owner.execute("SELECT status FROM ai_runs WHERE run_id='r-9001'").fetchone() == (
            "queued",
        )
        assert owner.execute("SELECT status FROM ai_runs WHERE run_id='r-other'").fetchone() == (
            "succeeded",
        )
    assert provider.calls[0].dialogue == ("Чужой профиль",)


def test_revoke_before_dispatch_in_graph(client, backend, owner, worker_dsn):
    from langchain_core.callbacks import BaseCallbackHandler

    class Revoke(BaseCallbackHandler):
        raise_error = True

        def on_chain_start(self, *args, **kwargs):
            backend.execute("UPDATE dialogs SET ai_allowed=false")

    graph = ANALYST.graph.with_config(callbacks=[Revoke()])
    submit(client)
    provider = FakeProvider("never")
    worker = Worker(worker_dsn, provider, registry=Registry((replace(ANALYST, graph=graph),)))
    assert worker.run_once() and not provider.calls
    assert client.get(LOCATION).status_code == 404
    backend.execute("UPDATE dialogs SET ai_allowed=true")
    failure(client, "EXECUTION_FAILED")
    assert not worker.run_once() and not provider.calls


@pytest.mark.parametrize("when", ["before", "retry", "after_call", "checkpoint", "after_success"])
def test_revocation_at_boundaries(client, backend, owner, worker_dsn, when):
    from app.jobs import Jobs

    def revoke():
        backend.execute(
            "UPDATE messages SET hidden=true WHERE message_id='m-108' AND profile_id='p-17'"
        )

    class Revoking(FakeProvider):
        async def agenerate(self, request):
            if when in ("retry", "after_call"):
                revoke()
            return await super().agenerate(request)

    submit(client)
    if when == "before":
        revoke()
    provider = Revoking(TimeoutError() if when == "retry" else "private-output")
    worker = Worker(worker_dsn, provider)
    original = Jobs.publish

    def publish(store, job, prefix):
        if when == "checkpoint":
            revoke()
        original(store, job, prefix)

    with patch.object(Jobs, "publish", publish):
        assert worker.run_once()
    if when == "after_success":
        revoke()
    assert len(provider.calls) == int(when != "before")
    for result in (client.get(LOCATION), client.post(URL, json=COMMAND)):
        assert result.status_code == 404 and result.json()["error"]["code"] == "NOT_FOUND"
        assert "private-output" not in result.text
    if when != "after_success":
        assert owner.execute(
            "SELECT status,result_text,checkpoint_text FROM ai_runs"
        ).fetchall() == [("failed", None, None)]
        backend.execute("UPDATE messages SET hidden=false")
        failure(client, "EXECUTION_FAILED")
    assert not worker.run_once()


def test_revoked_earlier_context_blocks_saved_answer(client, backend, worker_dsn):
    submit(client)
    assert Worker(worker_dsn, FakeProvider("private-output")).run_once()
    backend.execute("UPDATE messages SET hidden=true WHERE message_id='m-107'")
    for response in (client.get(LOCATION), client.post(URL, json=COMMAND)):
        assert response.status_code == 404 and "private-output" not in response.text


def wait_final(http):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        read = http.get(LOCATION)
        assert read.status_code == 200
        if read.json()["status"] not in ("queued", "running"):
            return read.json()
        time.sleep(0.02)
    pytest.fail("No terminal run before deadline")


def test_lifespan_runs_off_request_and_closes(owner, ai_dsn, worker_dsn, token):
    held = HeldProvider("done")
    worker = Worker(worker_dsn, held, timeout=12)
    headers = {"Authorization": f"Bearer {token}"}
    app = create_app(ai_dsn, token, worker=worker)
    with TestClient(app, headers=headers) as http:
        try:
            submit(http)
            assert held.entered.wait(5)
            assert http.get(LOCATION).json()["status"] == "running"
            assert http.post(URL, json=COMMAND).status_code == 200
        finally:
            held.release.set()
        assert wait_final(http) == {
            "run_id": "r-9001",
            "status": "succeeded",
            "result": {"text": "done"},
            "error": None,
        }
    assert len(held.calls) == 1


def test_env_worker_resumes_queued_after_client_close(
    owner, ai_dsn, worker_dsn, token, monkeypatch
):
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(create_app(ai_dsn, token), headers=headers) as http:
        submit(http)
    monkeypatch.setenv("AI_DATABASE_URL", ai_dsn)
    monkeypatch.setenv("AI_SERVICE_TOKEN", token)
    monkeypatch.setenv("AI_WORKER_DATABASE_URL", worker_dsn)
    monkeypatch.setenv("AI_TEST_REPLY", "из окружения")
    with TestClient(from_env(), headers=headers) as http:
        assert wait_final(http)["result"] == {"text": "из окружения"}
    assert owner.execute("SELECT attempt, provider_calls FROM ai_runs").fetchall() == [(1, 1)]


@pytest.mark.parametrize(
    "invalid",
    [
        {"AI_WORKER_DATABASE_URL": ""},
        {"AI_TEST_REPLY": ""},
        {"AI_PROVIDER_TIMEOUT_SECONDS": "nan"},
        {"AI_PROVIDER_MAX_CALLS": "0"},
        {"AI_LEASE_SECONDS": "1"},
    ],
)
def test_bad_worker_env_is_not_silently_disabled(ai_dsn, worker_dsn, token, monkeypatch, invalid):
    config = {
        "AI_DATABASE_URL": ai_dsn,
        "AI_WORKER_DATABASE_URL": worker_dsn,
        "AI_SERVICE_TOKEN": token,
        "AI_TEST_REPLY": "example",
    }
    for key, value in (config | invalid).items():
        monkeypatch.setenv(key, value)
    with pytest.raises(ValueError) as err:
        from_env()
    assert all(value not in str(err.value) for value in (ai_dsn, worker_dsn, token))


def test_publish_commit_failure_resumes_checkpoint_without_new_call(client, owner, worker_dsn):
    submit(client)
    provider = FakeProvider("survived")
    owner.execute("""
        CREATE FUNCTION abort_publish() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'synthetic-private-diagnostic'; END; $$;
        CREATE CONSTRAINT TRIGGER fail_publish AFTER UPDATE ON ai_runs
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.status='succeeded')
        EXECUTE FUNCTION abort_publish()
    """)
    try:
        with pytest.raises(psycopg.errors.RaiseException):
            Worker(worker_dsn, provider).run_once()
        assert owner.execute("""
            SELECT status, checkpoint_text, result_text, attempt FROM ai_runs
        """).fetchall() == [("running", "survived", None, 1)]
    finally:
        owner.execute("DROP TRIGGER fail_publish ON ai_runs; DROP FUNCTION abort_publish()")
    expire(owner)
    assert Worker(worker_dsn, provider).run_once()
    assert client.get(LOCATION).json()["result"] == {"text": "survived"}
    assert len(provider.calls) == 1


def test_invalid_recovered_answer_is_not_published(client, owner, worker_dsn):
    submit(client)
    crash_process(worker_dsn, "publish")
    owner.execute("UPDATE ai_runs SET checkpoint_text=%s", ("\u200b",))
    expire(owner)
    provider = FakeProvider("never")
    assert Worker(worker_dsn, provider).run_once()
    assert not provider.calls
    failure(client, "INVALID_AGENT_RESULT")


def test_revoked_checkpoint_cannot_reuse_old_context(client, backend, owner, worker_dsn):
    submit(client)
    crash_process(worker_dsn, "publish")
    backend.execute("UPDATE messages SET hidden=true WHERE message_id='m-107'")
    expire(owner)
    provider = FakeProvider("never")
    assert Worker(worker_dsn, provider).run_once()
    failure(client, "EXECUTION_FAILED")
    assert not provider.calls
    assert owner.execute("SELECT checkpoint_text, result_text FROM ai_runs").fetchall() == [
        (None, None)
    ]


@pytest.mark.parametrize("role", ["ai_owner", "backend", "ai"])
def test_lifespan_rejects_wrong_worker_role(owner, cluster, ai_dsn, token, role):
    worker = Worker(cluster[role], FakeProvider("unsafe"))
    with pytest.raises(ValueError, match="ai_worker"):
        with TestClient(create_app(ai_dsn, token, worker=worker)):
            pass


def test_no_retained_dialogue_in_env_provider(owner, ai_dsn, worker_dsn, token, monkeypatch):
    monkeypatch.setenv("AI_WORKER_DATABASE_URL", worker_dsn)
    monkeypatch.setenv("AI_TEST_REPLY", "configured")
    worker = Worker.from_env()
    with TestClient(
        create_app(ai_dsn, token, worker=worker), headers={"Authorization": f"Bearer {token}"}
    ) as http:
        submit(http)
        assert wait_final(http)["result"] == {"text": "configured"}
    assert not worker.provider.calls


def test_lifespan_rejects_owner_as_http_role(owner, cluster, worker_dsn, token):
    worker = Worker(worker_dsn, FakeProvider("unsafe"))
    with pytest.raises(ValueError, match="ai"):
        with TestClient(create_app(cluster["ai_owner"], token, worker=worker)):
            pass


def test_lifespan_requires_worker_grants(owner, ai_dsn, worker_dsn, token):
    owner.execute(
        "REVOKE EXECUTE ON FUNCTION ai_save(text,uuid,text,integer,text[]) FROM ai_worker"
    )
    worker = Worker(worker_dsn, FakeProvider("no grant"))
    try:
        with pytest.raises(ValueError, match="ai_worker"):
            with TestClient(create_app(ai_dsn, token, worker=worker)):
                pass
    finally:
        owner.execute(
            "GRANT EXECUTE ON FUNCTION ai_save(text,uuid,text,integer,text[]) TO ai_worker"
        )


def test_cancelled_provider_does_not_stop_background_consumer(client, worker_dsn):
    class CancelledProvider(FakeProvider):
        async def agenerate(self, request):
            self.calls.append(request)
            raise asyncio.CancelledError("private-provider-cancellation")

    submit(client)
    provider = CancelledProvider("unused")
    assert Worker(worker_dsn, provider).run_once()
    assert len(provider.calls) == 1
    failure(client, "EXECUTION_FAILED")


def test_loopback_worker_finishes_without_http_polling(owner, token, worker_dsn, loopback):
    reply = "Пятница предложена, но срок пока не утверждён."
    with loopback(AI_WORKER_DATABASE_URL=worker_dsn, AI_TEST_REPLY=reply) as port:
        settings = {
            "base_url": f"http://127.0.0.1:{port}",
            "trust_env": False,
            "timeout": 12,
            "headers": {"Authorization": f"Bearer {token}"},
        }
        with httpx.Client(**settings) as first:
            submit(first)
        # No client, repeat POST or GET is needed to trigger the computation.
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            rows = owner.execute(
                "SELECT run_id,status,attempt,provider_calls FROM ai_runs"
            ).fetchall()
            if rows and rows[0][1] == "succeeded":
                break
            time.sleep(0.02)
        assert rows == [("r-9001", "succeeded", 1, 1)]
        before = snapshot(owner)
        with httpx.Client(**settings) as second:
            for response in (second.get(LOCATION), second.post(URL, json=COMMAND)):
                assert response.status_code == 200 and response.json() == {
                    "run_id": "r-9001",
                    "status": "succeeded",
                    "result": {"text": reply},
                    "error": None,
                }
        assert snapshot(owner) == before


def test_worker_cannot_override_http_agent_allowlist(ai_dsn, token, worker_dsn):
    worker = Worker(worker_dsn, FakeProvider("not allowed"))
    with pytest.raises(ValueError, match="registrations"):
        create_app(ai_dsn, token, registrations=(), worker=worker)


def test_worker_losing_projection_access_finishes_without_retry(client, backend, worker_dsn):
    submit(client)
    worker = Worker(worker_dsn, FakeProvider("cannot read"))
    backend.execute("REVOKE SELECT ON v_ai_messages_v1 FROM ai_worker")
    try:
        assert worker.run_once()
    finally:
        backend.execute("GRANT SELECT ON v_ai_messages_v1 TO ai_worker")
    failure(client, "EXECUTION_FAILED")
    assert not worker.run_once() and not worker.provider.calls


def test_worker_timing_without_configuration_is_not_http_only(cluster, monkeypatch):
    monkeypatch.setenv("AI_LEASE_SECONDS", "15")
    with pytest.raises(ValueError, match="AI_WORKER_DATABASE_URL"):
        Worker.from_env()
