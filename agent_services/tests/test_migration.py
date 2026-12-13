"""Upgrade application checkpoints, not LangGraph's private serialization."""

import shutil
from dataclasses import replace
from pathlib import Path
from typing import LiteralString, cast

import psycopg
import pytest
import yaml
from fastapi.testclient import TestClient
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langsmith import tracing_context
from test_worker import crash_process

from app.analyst import State, analyze
from app.api import create_app
from app.jobs import Jobs, LeaseLost
from app.prompt_manager import PROMPTS
from app.providers import FakeProvider, Metadata, Provider, Request
from app.registry import ANALYST, Registry
from app.worker import Worker

COMMAND = dict(
    run_id="r-9001", profile_id="p-17", dialog_id="d-42", message_id="m-108", agent_id="analyst"
)
IDS = ["m-107", "m-108"]
SAVED = "Подтверждённый ответ до выпуска"
SQL = Path(__file__).parents[1] / "sql"


def submit(client):
    response = client.post("/api/v1/runs", json=COMMAND)
    assert response.status_code == 202
    return response.headers["location"]


def legacy(worker_dsn):
    # Use the same functions, signature and values as the worker shipped with 002.
    with psycopg.connect(worker_dsn, autocommit=True) as db:
        row = db.execute("SELECT lease_key FROM ai_claim(30)").fetchone()
        assert row is not None
        (key,) = row
        assert db.execute("SELECT ai_reserve('r-9001',%s,3,30)", (key,)).fetchone() == (True,)
        db.execute("SELECT ai_save('r-9001',%s,%s,1,%s::text[])", (key, SAVED, IDS))


def expire(owner):
    assert (
        owner.execute("""
        UPDATE ai_runs SET lease_until=clock_timestamp()-interval '1 second'
        WHERE run_id='r-9001' AND status='running'
    """).rowcount
        == 1
    )


# Isolate this module-scoped cluster from tests using the complete schema.
@pytest.mark.parametrize("cluster", ["002"], indirect=True, scope="module")
def test_upgrade_in_place_from_002(cluster, backend, ai_dsn, worker_dsn, token):
    with psycopg.connect(cluster["ai_owner"], autocommit=True) as owner:
        for name in ("001_ai_runs.sql", "002_ai_worker.sql"):
            owner.execute(cast(LiteralString, (SQL / name).read_text(encoding="utf-8")))
        with TestClient(
            create_app(ai_dsn, token), headers={"Authorization": f"Bearer {token}"}
        ) as http:
            with pytest.raises(ValueError, match="ai_worker"):
                Jobs(worker_dsn).check_setup(ai_dsn)
            location = submit(http)
            legacy(worker_dsn)
            assert owner.execute(
                "SELECT state_version,checkpoint_text,context_ids FROM ai_runs"
            ).fetchone() == (1, SAVED, IDS)
            expire(owner)
            with owner.transaction():
                owner.execute(
                    cast(
                        LiteralString,
                        (SQL / "003_ai_state_migration.sql").read_text(encoding="utf-8"),
                    )
                )
            with pytest.raises(ValueError, match="ai_worker"):
                Jobs(worker_dsn).check_setup(ai_dsn)
            with owner.transaction():
                owner.execute(
                    cast(
                        LiteralString, (SQL / "004_ai_local_memory.sql").read_text(encoding="utf-8")
                    )
                )
            Jobs(worker_dsn).check_setup(ai_dsn)
            provider = FakeProvider("not another generation")
            assert Worker(worker_dsn, provider).run_once()
            assert owner.execute("SELECT state_version,provider_calls FROM ai_runs").fetchone() == (
                2,
                1,
            )
            assert not provider.calls
            assert owner.execute("SELECT run_id,input_id FROM ai_agent_events").fetchall() == [
                ("r-9001", "m-108")
            ]
            for response in (http.get(location), http.post("/api/v1/runs", json=COMMAND)):
                assert response.status_code == 200
                assert response.json() == dict(
                    run_id="r-9001", status="succeeded", result={"text": SAVED}, error=None
                )
            assert owner.execute("SELECT original_checkpoint FROM ai_runs").fetchone() == (
                dict(state_version=1, checkpoint_text=SAVED, context_ids=IDS, next_step=None),
            )


def checkpoint(owner):
    row = owner.execute("""
        SELECT state_version,checkpoint_text,context_ids,next_step FROM ai_runs
        WHERE run_id='r-9001'
    """).fetchone()
    assert row is not None
    version, text, ids, step = row
    return dict(state_version=version, checkpoint_text=text, context_ids=ids, next_step=step)


def assert_failed(owner, client, location, original, provider, *, hidden=False):
    assert not provider.calls
    assert owner.execute("""
        SELECT status,error_code,result_text,checkpoint_text,original_checkpoint FROM ai_runs
    """).fetchall() == [("failed", "STATE_MIGRATION_FAILED", None, None, original)]
    for response in (client.get(location), client.post("/api/v1/runs", json=COMMAND)):
        assert SAVED not in response.text and "original_checkpoint" not in response.text
        if hidden:
            assert response.status_code == 404 and response.json()["error"]["code"] == "NOT_FOUND"
        else:
            assert response.status_code == 200
            assert response.json() == {
                "run_id": "r-9001",
                "status": "failed",
                "result": None,
                "error": {
                    "code": "STATE_MIGRATION_FAILED",
                    "message": "Не удалось привести сохранённые данные к новой структуре.",
                },
            }


@pytest.mark.parametrize("missing", ["earlier", "input", "view", "changed_at_write"])
def test_missing_source_retains_original(client, owner, backend, worker_dsn, missing, monkeypatch):
    location = submit(client)
    legacy(worker_dsn)
    expire(owner)
    original = checkpoint(owner)
    provider = FakeProvider("forbidden")
    if missing == "view":
        backend.execute("REVOKE SELECT ON v_ai_messages_v1 FROM ai_worker")
    elif missing == "changed_at_write":
        migrate = Jobs.migrate

        def revoke(store, job, prefix):
            backend.execute("UPDATE messages SET hidden=true WHERE message_id='m-107'")
            migrate(store, job, prefix)

        monkeypatch.setattr(Jobs, "migrate", revoke)
    else:
        backend.execute(
            "UPDATE messages SET hidden=true WHERE message_id=%s",
            ("m-108" if missing == "input" else "m-107",),
        )
    try:
        assert Worker(worker_dsn, provider).run_once()
        assert_failed(owner, client, location, original, provider, hidden=missing == "input")
        backend.execute("UPDATE messages SET hidden=false")
        assert_failed(owner, client, location, original, provider)
        assert not Worker(worker_dsn, provider).run_once()
    finally:
        if missing == "view":
            backend.execute("GRANT SELECT ON v_ai_messages_v1 TO ai_worker")


@pytest.mark.parametrize(
    "version,step,text,ids",
    [
        (3, "publish", SAVED, IDS),
        (1, "unknown", SAVED, IDS),
        (2, None, SAVED, IDS),
        (2, "analyze", SAVED, IDS),
        (1, None, "\u200b", IDS),
        (1, None, SAVED, ["m-108"]),
        (1, None, SAVED, IDS[::-1]),
        (1, None, SAVED, ["m-107", *IDS]),
        (1, None, None, IDS),
        (2, "publish", None, IDS),
        (None, "publish", None, None),
        (1, "analyze", None, None),
        (1, None, SAVED, ["m-109", "m-108"]),
    ],
)
def test_unsupported_or_corrupt_never_starts_over(
    client, owner, worker_dsn, version, step, text, ids
):
    location = submit(client)
    legacy(worker_dsn)
    owner.execute(
        """
        UPDATE ai_runs SET state_version=%s, next_step=%s,checkpoint_text=%s, context_ids=%s
    """,
        (version, step, text, ids),
    )
    original = checkpoint(owner)
    expire(owner)
    provider = FakeProvider("forbidden")
    assert Worker(worker_dsn, provider).run_once()
    assert_failed(owner, client, location, original, provider)
    assert owner.execute("SELECT provider_calls FROM ai_runs").fetchone() == (1,)


def two_nodes(visited, *, ignore_cursor=False):
    # Only the fixture has a preparation step. On an ordinary invocation the
    # graph must run it, on resume it must enter directly at the recorded node.
    def prepare(state):
        visited.append("prepare")
        return {"next_step": "analyze"}

    def run(state, runtime: Runtime[Provider]):
        visited.append("analyze")
        return analyze(state, runtime)

    return (
        StateGraph(State, context_schema=Provider)
        .add_node("prepare", prepare)
        .add_node("analyze", run)
        .add_conditional_edges(
            START,
            lambda state: "prepare" if ignore_cursor else state.get("next_step", "prepare"),
            ["prepare", "analyze"],
        )
        .add_edge("prepare", "analyze")
        .add_edge("analyze", END)
    )


def prepared(owner, worker_dsn, visited, version, root):
    # Synthetic pre-analysis checkpoint. 002 itself only wrote finished answers.
    jobs = Jobs(worker_dsn)
    job = jobs.claim()
    assert job is not None
    prefix = job.source.read()
    assert [key for key, _ in prefix] == IDS
    provider = FakeProvider("not yet")
    old = Registry(root=root).prompts[ANALYST.task]
    request = Request(
        Metadata("analyst", provider.model, version, old.versions),
        old.system,
        old.bind({"dialogue": [text for _, text in prefix]}),
    )
    assert request.system.endswith("Previous")
    graph = two_nodes(visited).compile(interrupt_after=["prepare"])
    with tracing_context(enabled=False):
        state = graph.invoke({"request": request}, context=provider)
    assert visited == ["prepare"] and not provider.calls
    assert state["next_step"] == "analyze"
    assert (
        owner.execute(
            """
        UPDATE ai_runs SET state_version=%s, next_step=%s, context_ids=%s
        WHERE run_id='r-9001' AND lease_key=%s
    """,
            (version, state["next_step"], IDS, job.key),
        ).rowcount
        == 1
    )
    expire(owner)
    return checkpoint(owner)


@pytest.fixture
def release(tmp_path):
    root = shutil.copytree(PROMPTS, tmp_path / "prompts", symlinks=True)
    v1 = root / "analyst/tasks/analyze/promt_v1.md"
    v1.write_text("Previous\n{{dialogue}}", encoding="utf-8")
    v2 = v1.with_name("promt_v2.md")
    v2.write_text("Current\n{{dialogue}}", encoding="utf-8")
    return root, v1, v2


@pytest.mark.parametrize("archive", [False, True])
@pytest.mark.parametrize("version", [1, 2])
def test_continue_at_analyze_with_active_prompt(
    client, owner, worker_dsn, release, version, archive
):
    location = submit(client)
    root, v1, v2 = release
    visited = []
    original = prepared(owner, worker_dsn, visited, version, root)
    manifest = root / "registry.yaml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data[ANALYST.task].update(path=str(v2.relative_to(root)), version=2)
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    if archive:
        archived = root / "archive" / v1.relative_to(root)
        archived.parent.mkdir(parents=True, exist_ok=True)
        v1.rename(archived)
    at_call = []

    class Observe(FakeProvider):
        async def agenerate(self, request):
            at_call.append(checkpoint(owner))
            return await super().agenerate(request)

    provider = Observe("Только один ответ")
    graph = two_nodes(visited).compile()
    registry = Registry((replace(ANALYST, graph=graph),), root=root)
    worker = Worker(worker_dsn, provider, registry=registry)
    assert worker.run_once()
    assert visited == ["prepare", "analyze"]
    assert at_call == [
        dict(state_version=2, next_step="analyze", context_ids=IDS, checkpoint_text=None)
    ]
    (request,) = provider.calls
    assert request.metadata.state_version == 2
    assert request.metadata.prompts[-1] == (ANALYST.task, 2)
    assert request.system.endswith("Current") and "Previous" not in request.system
    assert request.dialogue == ("Предложена пятница", "Какие сроки утверждены?")
    assert client.get(location).json()["result"] == {"text": "Только один ответ"}
    assert not worker.run_once()
    assert owner.execute("""
        SELECT state_version,provider_calls,next_step,original_checkpoint FROM ai_runs
    """).fetchall() == [(2, 1, None, original if version == 1 else None)]


@pytest.mark.parametrize(
    "invalid", ["replaced", "no_entry", "private", "bad_data", "skipped_source"]
)
def test_validate_before_migrating(client, owner, worker_dsn, backend, release, invalid):
    root, _, _ = release
    location = submit(client)
    visited = []
    prepared(owner, worker_dsn, visited, 1, root)
    agent = ANALYST
    if invalid == "private":
        agent = replace(ANALYST, external=False)
    elif invalid in ("replaced", "no_entry"):
        name = "removed" if invalid == "replaced" else "analyze"
        graph = (
            StateGraph(State, context_schema=Provider)
            .add_node("start_again", lambda state: visited.append("replayed"))
            .add_node(name, analyze)
            .add_edge(START, "start_again")
            .add_edge("start_again", name)
            .add_edge(name, END)
            .compile()
        )
        agent = replace(ANALYST, graph=graph)
    elif invalid == "skipped_source":
        backend.execute("UPDATE messages SET hidden=true WHERE message_id='m-107'")
    elif invalid == "bad_data":
        # Source can be present without supplying valid mandatory prompt input.
        backend.execute("DELETE FROM messages WHERE message_id='m-107'")
        backend.execute("""
            INSERT INTO messages(profile_id,dialog_id,message_id,position,role,content)
            VALUES ('p-17','d-42','m-107',1,'assistant',' ')
        """)
    original = checkpoint(owner)
    provider = FakeProvider("forbidden")
    assert Worker(worker_dsn, provider, registry=Registry((agent,), root=root)).run_once()
    assert_failed(owner, client, location, original, provider)
    assert owner.execute("SELECT state_version,provider_calls FROM ai_runs").fetchone() == (1, 0)
    assert visited == ["prepare"]


def saved_row(owner):
    row = owner.execute("SELECT xmin,ctid,* FROM ai_runs").fetchall()
    assert len(row) == 1
    return row


def test_rollback_of_checkpoint_commit(client, owner, worker_dsn):
    location = submit(client)
    legacy(worker_dsn)
    original = checkpoint(owner)
    expire(owner)
    provider = FakeProvider("never")
    owner.execute("""
        CREATE FUNCTION abort_migration() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'synthetic commit failure'; END; $$;
        CREATE CONSTRAINT TRIGGER refuse_upgrade AFTER UPDATE ON ai_runs
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
        WHEN (OLD.state_version=1 AND NEW.state_version=2)
        EXECUTE FUNCTION abort_migration()
    """)
    try:
        with pytest.raises(psycopg.errors.RaiseException, match="synthetic commit failure"):
            Worker(worker_dsn, provider).run_once()
        assert checkpoint(owner) == original
        assert owner.execute("""
            SELECT status,original_checkpoint,result_text,provider_calls FROM ai_runs
        """).fetchone() == ("running", None, None, 1)
        assert client.get(location).json()["status"] == "running"
    finally:
        owner.execute("DROP TRIGGER refuse_upgrade ON ai_runs; DROP FUNCTION abort_migration()")
    expire(owner)
    assert Worker(worker_dsn, provider).run_once()
    assert client.get(location).json()["result"] == {"text": SAVED}
    assert owner.execute("SELECT original_checkpoint FROM ai_runs").fetchone() == (original,)
    assert not provider.calls


def test_migration_fenced_and_not_repeated(client, owner, worker_dsn, monkeypatch):
    location = submit(client)
    legacy(worker_dsn)
    original = checkpoint(owner)
    expire(owner)
    store = Jobs(worker_dsn)
    a = store.claim()
    assert a is not None
    prefix = a.source.read()
    expire(owner)

    def stale():
        before = saved_row(owner)
        with pytest.raises(LeaseLost):
            store.migrate(a, prefix)
        with pytest.raises(LeaseLost):
            store.fail(a, "STATE_MIGRATION_FAILED")
        assert saved_row(owner) == before

    stale()
    b = store.claim()
    assert b is not None and b.key != a.key
    stale()
    store.migrate(b, prefix)
    assert checkpoint(owner) == original | {"state_version": 2, "next_step": "publish"}
    stale()
    before = saved_row(owner)
    store.migrate(b, prefix)
    assert saved_row(owner) == before
    expire(owner)

    def forbidden(*args):
        pytest.fail("repeated committed migration")

    monkeypatch.setattr(Jobs, "migrate", forbidden)
    provider = FakeProvider("never")
    assert Worker(worker_dsn, provider).run_once()
    assert not provider.calls
    assert client.get(location).json()["result"] == {"text": SAVED}
    assert owner.execute("""
        SELECT original_checkpoint,provider_calls,state_version FROM ai_runs
    """).fetchall() == [(original, 1, 2)]
    monkeypatch.undo()
    stale()


@pytest.mark.parametrize("role", ["ai", "ai_worker", "backend"])
def test_only_owner_can_access_original(client, owner, cluster, worker_dsn, role):
    submit(client)
    legacy(worker_dsn)
    expire(owner)
    assert Worker(worker_dsn, FakeProvider("unused")).run_once()
    assert owner.execute("SELECT original_checkpoint IS NOT NULL FROM ai_runs").fetchone() == (
        True,
    )
    with psycopg.connect(cluster[role], autocommit=True) as db:
        for stmt in (
            "SELECT original_checkpoint FROM ai_runs",
            "SELECT next_step FROM ai_runs",
            "UPDATE ai_runs SET original_checkpoint=NULL",
            "SELECT ai_snapshot(NULL::ai_runs)",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                db.execute(cast(LiteralString, stmt))
        if role != "ai_worker":
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                db.execute("SELECT ai_migrate('r-9001',NULL)")


def test_migration_grant_checked_on_startup(owner, worker_dsn, ai_dsn):
    owner.execute("REVOKE EXECUTE ON FUNCTION ai_migrate(text,uuid) FROM ai_worker")
    try:
        with pytest.raises(ValueError, match="ai_worker"):
            Jobs(worker_dsn).check_setup(ai_dsn)
    finally:
        owner.execute("GRANT EXECUTE ON FUNCTION ai_migrate(text,uuid) TO ai_worker")


def test_changed_router_cannot_replay_confirmed_step(client, owner, worker_dsn, release):
    root, _, _ = release
    location = submit(client)
    visited = []
    original = prepared(owner, worker_dsn, visited, 1, root)
    # The topology still advertises both targets, but a broken router ignores the cursor.
    graph = two_nodes(visited, ignore_cursor=True).compile()
    provider = FakeProvider("forbidden")
    registry = Registry((replace(ANALYST, graph=graph),), root=root)
    assert Worker(worker_dsn, provider, registry=registry).run_once()
    assert visited == ["prepare"]
    assert_failed(owner, client, location, original, provider)


@pytest.mark.parametrize("boundary", ["reserve", "publish"])
def test_restart_after_migrating_prepared_input(client, owner, worker_dsn, release, boundary):
    root, _, _ = release
    location = submit(client)
    original = prepared(owner, worker_dsn, [], 1, root)
    # The child has a fresh registry and no copy of the pre-upgrade graph in memory.
    crash_process(worker_dsn, boundary)
    done = boundary == "publish"
    assert checkpoint(owner) == dict(
        state_version=2,
        context_ids=IDS,
        checkpoint_text="already computed" if done else None,
        next_step="publish" if done else "analyze",
    )
    assert client.get(location).json() == dict(
        run_id="r-9001", status="running", result=None, error=None
    )
    expire(owner)
    provider = FakeProvider("fresh")
    assert Worker(worker_dsn, provider).run_once()
    assert len(provider.calls) == int(not done)
    assert client.get(location).json()["result"] == {
        "text": "already computed" if done else "fresh"
    }
    assert owner.execute("""
        SELECT original_checkpoint,provider_calls,state_version FROM ai_runs
    """).fetchall() == [(original, 1, 2)]


@pytest.mark.parametrize("partial_rollback", [False, True])
def test_original_is_not_replaced_by_a_later_failure(client, owner, worker_dsn, partial_rollback):
    location = submit(client)
    legacy(worker_dsn)
    original = checkpoint(owner)
    expire(owner)
    crash_process(worker_dsn, "publish")
    assert checkpoint(owner) == original | {"state_version": 2, "next_step": "publish"}
    expire(owner)
    if partial_rollback:
        # Conflicting v1 must neither overwrite the protected copy nor loop forever.
        owner.execute(
            "UPDATE ai_runs SET state_version=1, next_step=NULL, checkpoint_text='conflict'"
        )
        future = Registry()
    else:
        future = Registry((replace(ANALYST, state_version=3),))
    provider = FakeProvider("unused")
    assert Worker(worker_dsn, provider, registry=future).run_once()
    assert_failed(owner, client, location, original, provider)
