"""Small synthetic conversations; real queue, PostgreSQL and test Backend."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event
from unittest.mock import patch

import test_delivery as delivery
from delivery_client import DeliveryClient, save
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from test_local_memory import SCOPE, command, deliver, enqueue, refresh, reply_id, revisions, turn

from app import registry
from app.api import create_app
from app.historian import Historian
from app.providers import FakeProvider
from app.worker import Worker

backend = delivery.backend
delivery_schema = delivery.delivery_schema
PAIR = SCOPE[:2]


def test_historian_is_internal(client, owner):
    agent = registry.Registry().by_code.get("historian")
    assert agent is not None and not agent.external
    with patch.object(agent.graph, "invoke", wraps=agent.graph.invoke) as invoke:
        response = client.post("/api/v1/runs", json=command(10, (*PAIR, "historian")))
        assert response.status_code == 422 and response.json()["error"]["code"] == "UNKNOWN_AGENT"
        invoke.assert_not_called()
    assert owner.execute("SELECT count(*) FROM ai_runs").fetchone() == (0,)


PROPOSAL = "Предлагаю пятницу"
DENIAL = "Срок пока не утверждён"
CORRECTION = "Пятница предложена, срок не утверждён"


def fact(text, kinds, *refs):
    return {"text": text, "kinds": kinds, "sources": [[run, key, 0] for run, key in refs]}


def model(*reviews):
    return FakeProvider(json.dumps(reviews, ensure_ascii=False))


def test_friday_correction_reaches_next_request_once(backend, owner, client, worker_dsn):
    fix = fact(CORRECTION, ["proposal", "denial"], ("run-10", "m-10"), ("run-12", "m-12"))
    provider = model([fix])
    reviewer = Historian(worker_dsn, provider)
    turn(backend, client, worker_dsn, 10, PROPOSAL, "Уточню.")
    turn(backend, client, worker_dsn, 12, DENIAL, "Уточню.")
    assert reviewer.run_once(*PAIR) == "idle" and not provider.calls
    assert refresh(worker_dsn) == "published"
    # Inject a faulty synthesis only into the synthetic fixture: 004 normally
    # copies verbatim quotations. Neither source asserts a confirmed deadline.
    wrong = {"text": "Пятница согласована", "sources": [["run-10", "m-10", 0]]}
    owner.execute("UPDATE ai_local_summaries SET facts=%s WHERE revision=1", (Jsonb([wrong]),))
    (original,) = revisions(owner)
    assert original[4] == [wrong]
    events = owner.execute("SELECT xmin,* FROM ai_agent_events ORDER BY run_id").fetchall()
    chat = backend.execute("SELECT xmin,* FROM messages ORDER BY position").fetchall()
    assert reviewer.run_once(*PAIR) == "corrected"
    assert Historian(worker_dsn, provider).run_once(*PAIR) == "idle"
    (request,) = provider.calls
    assert request.metadata.agent_id == "historian"
    assert request.metadata.prompts[-1] == ("historian.tasks.review", 1)
    for value in (PROPOSAL, DENIAL, "Пятница согласована"):
        assert value in request.dialogue[0] and value not in request.system + repr(request)
    assert revisions(owner) == [original, (2, 1, 4, ["run-10", "run-12"], [fix], False)]
    assert owner.execute("SELECT xmin,* FROM ai_agent_events ORDER BY run_id").fetchall() == events
    assert backend.execute("SELECT xmin,* FROM messages ORDER BY position").fetchall() == chat
    summary, current = turn(backend, client, worker_dsn, 14, "Что решено?").dialogue
    assert current == "Что решено?" and summary.startswith("Сводка #2: ")
    assert json.loads(summary.split(": ", 1)[1]) == [fix]


def test_a7_two_agents_receive_distinct_revisions(backend, owner, ai_dsn, token, worker_dsn):
    other = (*PAIR, "second")
    agents = (registry.ANALYST, replace(registry.ANALYST, code=other[2]), registry.HISTORIAN)
    store = registry.Registry(agents)
    with TestClient(
        create_app(ai_dsn, token, registrations=agents),
        headers={"Authorization": f"Bearer {token}"},
    ) as http:
        turn(backend, http, worker_dsn, 10, PROPOSAL, "Срок утверждён")
        enqueue(backend, http, 12, PROPOSAL + "\n" + DENIAL, other)
        assert Worker(worker_dsn, FakeProvider("Кто утвердит?"), registry=store).run_once()
        deliver(backend, http)
        assert refresh(worker_dsn) == refresh(worker_dsn, other) == "published"
        old = [revisions(owner, s)[0] for s in (SCOPE, other)]
        assert all(PROPOSAL in [f["text"] for f in row[4]] for row in old)
        reply = reply_id(backend, 10)
        conflict = fact("Утверждение ассистента опровергнуто", ["conflict"], ("run-10", reply))
        conflict["sources"].append(["run-12", "m-12", 1])
        proposal = fact("Предложена пятница", ["proposal"], ("run-10", "m-10"))
        question = fact("Кто утвердит?", ["question"], ("run-12", reply_id(backend, 12)))
        provider = model([proposal, conflict], [question, conflict])
        review = Historian(worker_dsn, provider, store)
        assert review.run_once(*PAIR) == "corrected"
        assert review.run_once(*PAIR) == "idle"
        (request,) = provider.calls
        assert [json.loads(d)["agent"] for d in request.dialogue] == ["analyst", "second"]
        for s, base, expected in zip(
            (SCOPE, other), old, ([proposal, conflict], [question, conflict]), strict=True
        ):
            previous, newest = revisions(owner, s)
            assert previous == base and newest == (2, 1, base[2], base[3], expected, False)
        # Revoking one of the reviewed inputs invalidates a cross-agent correction.
        backend.execute("UPDATE messages SET hidden=true WHERE message_id='m-12'")
        actual = turn(backend, http, worker_dsn, 13, "Итог?").dialogue
        assert actual[0].startswith("Сводка #1") and "опровергнуто" not in str(actual)


def test_a8_concurrent_refresh_survives_failure_and_restart(backend, owner, client, worker_dsn):
    started, resume = Event(), Event()

    class Slow(FakeProvider):
        def generate(self, request):
            started.set()
            assert resume.wait(8)
            return super().generate(request)

    turn(backend, client, worker_dsn, 10, PROPOSAL, "Срок принят?")
    assert refresh(worker_dsn) == "published"
    stale = fact("Устаревшее предложение", ["proposal"], ("run-10", "m-10"))
    slow = Slow(json.dumps([[stale]]))
    with ThreadPoolExecutor(max_workers=1) as pool:
        work = pool.submit(Historian(worker_dsn, slow).run_once, *PAIR)
        try:
            assert started.wait(4)
            assert Historian(worker_dsn, slow).run_once(*PAIR) == "busy"
            turn(backend, client, worker_dsn, 12, DENIAL, "Уточню.")
            assert refresh(worker_dsn) == "published"
            fresh = revisions(owner)
        finally:
            resume.set()
        assert work.result(timeout=5) == "stale"
        assert len(fresh) == 2 and revisions(owner) == fresh
        assert owner.execute("SELECT revision,due FROM ai_review_heads").fetchall() == [(2, True)]
        offline = FakeProvider(TimeoutError())
        assert pool.submit(Historian(worker_dsn, offline).run_pending).result(timeout=5) == [
            "failed",
            "failed",
        ]
    assert Historian(worker_dsn, offline).run_pending() == []
    assert len(offline.calls) == 2 and revisions(owner) == fresh
    assert client.get("/api/v1/runs/run-12?profile_id=p-17&dialog_id=d-42").json()["result"] == {
        "text": "Уточню."
    }
    summary, _ = turn(backend, client, worker_dsn, 13, "Итог?").dialogue
    assert summary.startswith("Сводка #2") and DENIAL in summary


def test_a4_foreign_links_rejected_even_with_same_message_key(backend, owner, client, worker_dsn):
    turn(backend, client, worker_dsn, 10, PROPOSAL, "Срок принят?")
    assert refresh(worker_dsn) == "published"
    original = revisions(owner)
    for number, pair in enumerate([("P-17", "d-42"), ("p-17", "D-42")], start=1):
        scope = (*pair, "analyst")
        backend.execute("INSERT INTO dialogs(profile_id,dialog_id) VALUES (%s,%s)", pair)
        run = f"foreign-{number}"
        save(backend, command(10, scope) | {"run_id": run}, "Чужое предложение", delivery.NOW)
        assert DeliveryClient(backend, client).tick(delivery.NOW) == "poll"
        assert Worker(worker_dsn, FakeProvider("Чужой ответ")).run_once()
        deliver(backend, client)
        assert refresh(worker_dsn, scope) == "published"
        provider = model([fact("Срок утверждён", ["decision"], (run, "m-10"))])
        assert Historian(worker_dsn, provider).run_once(*PAIR) == "invalid"
        (request,) = provider.calls
        assert "Чужо" not in str(request.dialogue) and run not in str(request.dialogue)
        assert revisions(owner) == original and len(revisions(owner, scope)) == 1
    assert owner.execute(
        "SELECT DISTINCT profile_id,dialog_id FROM ai_summary_reviews"
    ).fetchall() == [PAIR]


def test_checked_without_revision_and_invalid_structure(backend, owner, client, worker_dsn):
    turn(backend, client, worker_dsn, 10, "Срок подтверждён", "Принято")
    assert refresh(worker_dsn) == "published"
    original = revisions(owner)
    bad = fact("Срок подтверждён", ["decision"], ("run-10", "m-10"))
    bad["profile_id"] = PAIR[0]
    assert Historian(worker_dsn, model([bad])).run_once(*PAIR) == "invalid"
    provider = model(None)
    assert Historian(worker_dsn, provider).run_pending() == ["checked"]
    assert Historian(worker_dsn, provider).run_once(*PAIR) == "idle"
    assert len(provider.calls) == 1 and revisions(owner) == original
    assert owner.execute(
        "SELECT bases,source_runs,outcome FROM ai_summary_reviews ORDER BY attempt"
    ).fetchall() == [
        ({"analyst": 1}, ["run-10"], "invalid"),
        ({"analyst": 1}, ["run-10"], "checked"),
    ]


def test_revoke_before_historian_dispatch(backend, owner, client, worker_dsn):
    from langchain_core.callbacks import BaseCallbackHandler

    turn(backend, client, worker_dsn, 10, PROPOSAL, "Срок принят?")
    assert refresh(worker_dsn) == "published"
    before = revisions(owner)

    class Revoke(BaseCallbackHandler):
        raise_error = True

        def on_chain_start(self, *args, **kwargs):
            backend.execute("UPDATE messages SET hidden=true WHERE message_id='m-10'")

    graph = registry.HISTORIAN.graph.with_config(callbacks=[Revoke()])
    store = registry.Registry((replace(registry.HISTORIAN, graph=graph),))
    provider = model(None)
    outcome = Historian(worker_dsn, provider, store).run_once(*PAIR)
    assert not provider.calls and outcome == "inaccessible"
    assert revisions(owner) == before
