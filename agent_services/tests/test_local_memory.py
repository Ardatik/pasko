"""Local memory behind the real worker and the test Backend's public HTTP path."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier, Event
from typing import LiteralString, cast

import psycopg
import pytest
import test_delivery as delivery
from delivery_client import DeliveryClient, save
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.types.json import Jsonb
from test_delivery import NOW, POLL

from app import local_memory
from app.api import create_app
from app.jobs import Jobs, LeaseLost
from app.providers import FakeProvider
from app.registry import ANALYST, Registry
from app.worker import Worker

# Reuse T5's module-local empty Backend instead of the default seeded T2 fixture.
delivery_schema = delivery.delivery_schema
backend = delivery.backend

SCOPE = ("p-17", "d-42", "analyst")
QUESTION = "Предлагаю пятницу. Срок утверждён?"
ANSWER = "Пятница предложена, но срок пока не утверждён."


def command(n, scope=SCOPE):
    profile, dialog, agent = scope
    return dict(
        profile_id=profile, dialog_id=dialog, agent_id=agent, message_id=f"m-{n}", run_id=f"run-{n}"
    )


def enqueue(db, client, n, question, scope=SCOPE):
    save(db, command(n, scope), question, NOW)
    assert DeliveryClient(db, client).tick(NOW) == "poll"


def deliver(db, client):
    assert DeliveryClient(db, client).tick(NOW + POLL) == "delivered"


def turn(db, client, dsn, n, question=QUESTION, reply=ANSWER, scope=SCOPE):
    enqueue(db, client, n, question, scope)
    provider = FakeProvider(reply)
    assert Worker(dsn, provider).run_once()
    deliver(db, client)
    (request,) = provider.calls
    return request


def test_history_committed_with_success_once(backend, client, worker_dsn, owner):
    enqueue(backend, client, 1, QUESTION)
    provider = FakeProvider(ANSWER)
    worker = Worker(worker_dsn, provider)
    assert worker.run_once()
    assert client.post("/api/v1/runs", json=command(1)).json()["result"] == {"text": ANSWER}
    assert not worker.run_once() and len(provider.calls) == 1
    assert owner.execute("""
        SELECT profile_id,dialog_id,agent_id,run_id,input_id,action,facts
        FROM ai_agent_events
    """).fetchall() == [(*SCOPE, "run-1", "m-1", "answered", {"input": [0], "result": [0]})]
    assert owner.execute("SELECT count(*) FROM ai_local_summaries").fetchone() == (0,)
    assert backend.execute("SELECT role FROM messages").fetchall() == [("user",)]
    deliver(backend, client)
    assert owner.execute("SELECT count(*) FROM ai_agent_events").fetchone() == (1,)


def refresh(dsn, scope=SCOPE):
    # The test initiates a separate background tick, never a Backend callback.
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(local_memory.SummaryWorker(dsn).run_once, *scope).result(timeout=5)


def revisions(owner, scope=SCOPE):
    return owner.execute(
        """
        SELECT revision,previous,through_position,covered_runs,facts,review_pending
        FROM ai_local_summaries WHERE (profile_id,dialog_id,agent_id)=(%s,%s,%s)
        ORDER BY revision
    """,
        scope,
    ).fetchall()


def reply_id(db, n):
    row = db.execute(
        "SELECT message_id FROM messages WHERE role='assistant' AND run_id=%s", (f"run-{n}",)
    ).fetchone()
    assert row
    return row[0]


def test_local_revision_only_after_visible_delivery(backend, client, worker_dsn, owner):
    enqueue(backend, client, 1, "Лишняя реплика\n" + QUESTION)
    worker = Worker(worker_dsn, FakeProvider(ANSWER))
    assert worker.run_once()
    assert refresh(worker_dsn) == "unchanged" and not revisions(owner)
    deliver(backend, client)
    reply = reply_id(backend, 1)
    assert refresh(worker_dsn) == "published"
    (first,) = revisions(owner)
    assert first[:4] == (1, None, 2, ["run-1"]) and first[-1] is True
    assert first[4] == [
        {"text": QUESTION, "sources": [["run-1", "m-1", 1]]},
        {"text": ANSWER, "sources": [["run-1", reply, 0]]},
    ]
    before = owner.execute("SELECT xmin,ctid,* FROM ai_local_summaries").fetchall()
    assert refresh(worker_dsn) == "unchanged"
    assert owner.execute("SELECT xmin,ctid,* FROM ai_local_summaries").fetchall() == before
    turn(backend, client, worker_dsn, 2, "Решение принято?", ANSWER)
    assert refresh(worker_dsn) == "published"
    old, second = revisions(owner)
    assert old == first
    assert second[:4] == (2, 1, 4, ["run-1", "run-2"]) and second[-1] is True
    assert second[4][1] == {
        "text": ANSWER,
        "sources": [["run-1", reply, 0], ["run-2", reply_id(backend, 2), 0]],
    }
    assert [f["text"] for f in second[4]] == [QUESTION, ANSWER, "Решение принято?"]
    assert backend.execute("SELECT DISTINCT written_by FROM messages").fetchall() == [("backend",)]


def test_next_call_combines_summary_delta_and_input_once(
    backend, client, worker_dsn, owner, caplog
):
    start = turn(backend, client, worker_dsn, 1, "Внутренняя строка не про задачу\n" + QUESTION)
    assert len(start.dialogue) == 1
    assert refresh(worker_dsn) == "published"
    second = turn(
        backend, client, worker_dsn, 2, "Срок переносим на вторник?", "Срок не подтверждён."
    )
    assert len(second.dialogue) == 2 and second.dialogue[0].startswith("Сводка #1")
    current = "Что осталось решить?"
    request = turn(backend, client, worker_dsn, 3, current)
    summary, question, answer, latest = request.dialogue
    assert summary == second.dialogue[0] and latest == current
    assert "Внутренняя строка" not in summary
    assert "run-1" in summary and "m-1" in summary and reply_id(backend, 1) in summary
    assert "run-2" in question and "run-2" in answer
    all_data = "\n".join(request.dialogue)
    for value in (QUESTION, ANSWER, "Срок переносим на вторник?", "Срок не подтверждён.", current):
        assert all_data.count(value) == 1
        assert value not in request.system + repr(request) + caplog.text
    assert len(revisions(owner)) == 1
    assert owner.execute("SELECT count(*) FROM ai_agent_events").fetchone() == (3,)


def test_unpublished_result_is_not_memory(backend, client, worker_dsn, owner):
    enqueue(backend, client, 1, QUESTION)
    assert Worker(worker_dsn, FakeProvider(ANSWER)).run_once()
    assert refresh(worker_dsn) == "unchanged"
    enqueue(backend, client, 2, "Следующий вопрос")
    provider = FakeProvider("Уточните.")
    assert Worker(worker_dsn, provider).run_once()
    assert provider.calls[0].dialogue == (QUESTION, "Следующий вопрос")
    assert not revisions(owner)


def test_late_revision_falls_back_to_input_boundary(backend, client, worker_dsn, owner):
    turn(backend, client, worker_dsn, 1)
    assert refresh(worker_dsn) == "published"
    enqueue(backend, client, 2, "Ранний вопрос")
    enqueue(backend, client, 3, "Позднее подтверждение срока")
    # Hold the earlier job, finish and deliver the later one first.
    with owner.transaction():
        owner.execute("SELECT 1 FROM ai_runs WHERE run_id='run-2' FOR UPDATE")
        assert Worker(worker_dsn, FakeProvider("Утверждена среда.")).run_once()
    backend.execute("UPDATE deliveries SET next_at=NULL WHERE run_id='run-2'")
    deliver(backend, client)
    assert refresh(worker_dsn) == "published"
    assert len(revisions(owner)) == 2
    provider = FakeProvider("Ответ на ранний вопрос.")
    assert Worker(worker_dsn, provider).run_once()
    summary, current = provider.calls[0].dialogue
    assert current == "Ранний вопрос" and summary.startswith("Сводка #1")
    assert "Позднее" not in summary and "среда" not in summary
    assert owner.execute("SELECT context_ids FROM ai_runs WHERE run_id='run-2'").fetchone() == (
        ["m-1", reply_id(backend, 1), "m-2"],
    )


@pytest.mark.parametrize("lost", [1, 2])
def test_revoked_sources_fallback_without_late_quotes(backend, client, worker_dsn, owner, lost):
    turn(backend, client, worker_dsn, 1)
    assert refresh(worker_dsn) == "published"
    turn(backend, client, worker_dsn, 2, "Решён ли вопрос?", "Утверждена среда.")
    assert refresh(worker_dsn) == "published"
    before = revisions(owner)
    backend.execute(
        "UPDATE messages SET hidden=true WHERE role='assistant' AND run_id=%s", (f"run-{lost}",)
    )
    request = turn(backend, client, worker_dsn, 3, "Дальше?")
    data = "\n".join(request.dialogue)
    assert (ANSWER if lost == 1 else "Утверждена среда.") not in data
    assert ("Сводка #1" in data) == (lost == 2) and "Сводка #2" not in data
    assert request.dialogue[-1] == "Дальше?" and revisions(owner) == before


@pytest.mark.parametrize("other", [("P-17", "d-42", "analyst"), ("p-17", "D-42", "analyst")])
def test_scope_and_foreign_reference(backend, client, worker_dsn, owner, other):
    turn(backend, client, worker_dsn, 1)
    assert refresh(worker_dsn) == "published"
    before = revisions(owner)
    backend.execute("INSERT INTO dialogs(profile_id,dialog_id) VALUES (%s,%s)", other[:2])
    # Deliberately reuse a message key: it is not unique outside the pair.
    second = command(1, other) | {"run_id": "run-2"}
    save(backend, second, "Чужой срок?", NOW)
    assert DeliveryClient(backend, client).tick(NOW) == "poll"
    provider = FakeProvider("Утверждена среда.")
    assert Worker(worker_dsn, provider).run_once()
    assert provider.calls[0].dialogue == ("Чужой срок?",)
    deliver(backend, client)
    assert refresh(worker_dsn, other) == "published"
    store = local_memory.SummaryWorker(worker_dsn)
    with psycopg.connect(worker_dsn, autocommit=True) as db:
        with pytest.raises(psycopg.errors.CheckViolation):
            store._publish(db, SCOPE, 1, 2, ["run-1", "run-2"])
    request = turn(backend, client, worker_dsn, 3, "Каков итог?")
    assert revisions(owner) == before and len(revisions(owner, other)) == 1
    assert ANSWER in request.dialogue[0]
    assert "Чужой" not in str(request.dialogue) and "среда" not in str(request.dialogue)


def test_same_dialog_no_neighbor_agent_history(backend, owner, ai_dsn, worker_dsn, token):
    agents = (ANALYST, replace(ANALYST, code="other"))
    with TestClient(
        create_app(ai_dsn, token, registrations=agents),
        headers={"Authorization": f"Bearer {token}"},
    ) as http:
        turn(backend, http, worker_dsn, 1)
        assert refresh(worker_dsn) == "published"
        other = (*SCOPE[:2], "other")
        enqueue(backend, http, 2, "Другой агент?", other)
        other_model = FakeProvider("Доступный ответ другого агента")
        assert Worker(worker_dsn, other_model, registry=Registry(agents)).run_once()
        assert other_model.calls[0].dialogue == (QUESTION, ANSWER, "Другой агент?")
        deliver(backend, http)
        assert refresh(worker_dsn) == "unchanged"
        request = turn(backend, http, worker_dsn, 3, "Дальше?")
        assert request.dialogue[0].startswith("Сводка #1")
        assert request.dialogue[1:] == (
            "Другой агент?",
            "Доступный ответ другого агента",
            "Дальше?",
        )
        assert "run-2" not in str(request.dialogue)
        assert refresh(worker_dsn) == "published"
        assert revisions(owner)[-1][3] == ["run-1", "run-3"]
        assert not revisions(owner, other)
        assert owner.execute(
            "SELECT agent_id FROM ai_agent_events WHERE run_id='run-2'"
        ).fetchone() == ("other",)


def test_refresh_rechecks_access_and_cannot_remove_previous(backend, client, owner, worker_dsn):
    turn(backend, client, worker_dsn, 1)
    assert refresh(worker_dsn) == "published"
    turn(backend, client, worker_dsn, 2)
    before = revisions(owner)
    backend.execute("UPDATE messages SET ai_allowed=false WHERE message_id='m-1'")
    with psycopg.connect(worker_dsn, autocommit=True) as db:
        with pytest.raises(psycopg.errors.CheckViolation):
            local_memory.SummaryWorker(worker_dsn)._publish(db, SCOPE, 1, 4, ["run-1", "run-2"])
    assert refresh(worker_dsn) == "inaccessible"
    assert revisions(owner) == before
    backend.execute("UPDATE messages SET ai_allowed=true WHERE message_id='m-1'")
    assert refresh(worker_dsn) == "published"
    assert revisions(owner)[-1][3] == ["run-1", "run-2"]


def test_mismatched_response_not_confirmed(backend, client, owner, worker_dsn):
    enqueue(backend, client, 1, QUESTION)
    assert Worker(worker_dsn, FakeProvider(ANSWER)).run_once()
    backend.execute("""
      INSERT INTO messages(profile_id,dialog_id,message_id,position,role,content,agent_id,run_id)
      VALUES ('p-17','d-42','wrong',2,'assistant','Подмена','analyst','run-1')
    """)
    assert refresh(worker_dsn) == "unchanged"
    assert not revisions(owner)
    assert DeliveryClient(backend, client).tick(NOW + POLL) == "conflict"


def test_published_revision_is_atomic_with_historian_signal(backend, client, worker_dsn, owner):
    turn(backend, client, worker_dsn, 1)
    assert refresh(worker_dsn) == "published"
    turn(backend, client, worker_dsn, 2)
    before = revisions(owner)
    runs = owner.execute("SELECT xmin,ctid,* FROM ai_runs ORDER BY run_id").fetchall()
    owner.execute("""
        CREATE FUNCTION abort_summary() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'synthetic commit failure'; END; $$;
        CREATE CONSTRAINT TRIGGER refuse_summary AFTER INSERT ON ai_local_summaries
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN(NEW.review_pending)
        EXECUTE FUNCTION abort_summary()
    """)
    try:
        with pytest.raises(psycopg.errors.RaiseException, match="synthetic commit failure"):
            refresh(worker_dsn)
        assert revisions(owner) == before
        assert client.get("/api/v1/runs/run-2?profile_id=p-17&dialog_id=d-42").json()["result"] == {
            "text": ANSWER
        }
        assert client.post("/api/v1/runs", json=command(2)).json()["result"] == {"text": ANSWER}
        model = FakeProvider("never")
        assert not Worker(worker_dsn, model).run_once() and not model.calls
        assert owner.execute("SELECT xmin,ctid,* FROM ai_runs ORDER BY run_id").fetchall() == runs
    finally:
        owner.execute(
            "DROP TRIGGER refuse_summary ON ai_local_summaries; DROP FUNCTION abort_summary()"
        )
    assert refresh(worker_dsn) == "published"
    assert len(revisions(owner)) == 2
    assert owner.execute(
        "SELECT count(*) FROM ai_local_summaries WHERE review_pending"
    ).fetchone() == (2,)


def test_two_simultaneous_updates_one_revision(backend, client, worker_dsn, owner):
    turn(backend, client, worker_dsn, 1)
    barrier = Barrier(2, timeout=5)

    class Racing(local_memory.SummaryWorker):
        def _publish(self, *args):
            barrier.wait()
            return super()._publish(*args)

    with ThreadPoolExecutor(max_workers=2) as pool:
        writes = [pool.submit(Racing(worker_dsn).run_once, *SCOPE) for _ in range(2)]
        assert sorted(w.result(timeout=10) for w in writes) == ["published", "stale"]
    assert len(revisions(owner)) == 1 and refresh(worker_dsn) == "unchanged"


def test_slow_update_cannot_erase_newer_delivery(backend, client, worker_dsn, owner):
    turn(backend, client, worker_dsn, 1)
    started = Event()
    resume = Event()

    class Slow(local_memory.SummaryWorker):
        def _publish(self, db, *args):
            assert db.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
            started.set()
            assert resume.wait(8)
            return super()._publish(db, *args)

    with ThreadPoolExecutor(max_workers=1) as pool:
        slow = pool.submit(Slow(worker_dsn).run_once, *SCOPE)
        try:
            assert started.wait(4)
            # Summary A is still pending. B can finish and deliver an actual answer.
            turn(backend, client, worker_dsn, 2, "Решён ли вопрос?", "Срок утверждён в четверг.")
            assert refresh(worker_dsn) == "published"
            fresh = revisions(owner)
            assert len(fresh) == 1 and fresh[0][3] == ["run-1", "run-2"]
        finally:
            resume.set()
        assert slow.result(timeout=5) == "stale"
    assert revisions(owner) == fresh
    assert owner.execute("SELECT count(*) FROM ai_agent_events").fetchone() == (2,)


def test_reverse_answer_order_keeps_exact_covered_set(backend, client, owner, worker_dsn):
    enqueue(backend, client, 1, QUESTION)
    enqueue(backend, client, 2, "Второй срок?")
    with owner.transaction():
        owner.execute("SELECT 1 FROM ai_runs WHERE run_id='run-1' FOR UPDATE")
        assert Worker(worker_dsn, FakeProvider("Утверждена среда.")).run_once()
    backend.execute("UPDATE deliveries SET next_at=NULL WHERE run_id='run-1'")
    deliver(backend, client)
    assert refresh(worker_dsn) == "published"
    (first,) = revisions(owner)
    assert first[:4] == (1, None, 3, ["run-2"])
    assert Worker(worker_dsn, FakeProvider(ANSWER)).run_once()
    backend.execute("UPDATE deliveries SET next_at=%s WHERE run_id='run-1'", (NOW,))
    deliver(backend, client)
    assert refresh(worker_dsn) == "published"
    old, current = revisions(owner)
    assert old == first and current[:4] == (2, 1, 4, ["run-2", "run-1"])
    request = turn(backend, client, worker_dsn, 3, "Каков итог?")
    assert len(request.dialogue) == 2 and request.dialogue[0].startswith("Сводка #2")
    assert all(
        request.dialogue[0].count(value) == 1
        for value in (QUESTION, ANSWER, "Второй срок?", "Утверждена среда.")
    )


def test_history_failure_rolls_back_completion_then_reclaims(backend, client, owner, worker_dsn):
    enqueue(backend, client, 1, QUESTION)
    provider = FakeProvider(ANSWER)
    owner.execute("""
        CREATE FUNCTION abort_history() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'synthetic history commit failure'; END; $$;
        CREATE CONSTRAINT TRIGGER refuse_history AFTER INSERT ON ai_agent_events
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION abort_history()
    """)
    try:
        with pytest.raises(psycopg.errors.RaiseException, match="synthetic history commit failure"):
            Worker(worker_dsn, provider).run_once()
        assert owner.execute(
            "SELECT status,result_text,checkpoint_text FROM ai_runs"
        ).fetchone() == ("running", None, ANSWER)
        assert owner.execute("SELECT count(*) FROM ai_agent_events").fetchone() == (0,)
    finally:
        owner.execute(
            "DROP TRIGGER refuse_history ON ai_agent_events; DROP FUNCTION abort_history()"
        )
    owner.execute("UPDATE ai_runs SET lease_until=clock_timestamp()-interval '1 second'")
    assert Worker(worker_dsn, provider).run_once()
    deliver(backend, client)
    assert len(provider.calls) == 1
    assert refresh(worker_dsn) == "published"
    assert owner.execute("SELECT run_id,facts FROM ai_agent_events").fetchall() == [
        ("run-1", {"input": [0], "result": [0]})
    ]


def test_stale_worker_cannot_append_history(backend, client, owner, worker_dsn):
    enqueue(backend, client, 1, QUESTION)
    store = Jobs(worker_dsn)
    job = store.claim()
    assert job is not None
    prefix = job.source.read()
    owner.execute("UPDATE ai_runs SET lease_until=clock_timestamp()-interval '1 second'")
    old = replace(job, checkpoint_text="Подмена")
    with pytest.raises(LeaseLost):
        store.publish(old, prefix)
    assert Worker(worker_dsn, FakeProvider(ANSWER)).run_once()
    before = owner.execute("SELECT xmin,ctid,* FROM ai_agent_events").fetchall()
    with pytest.raises(LeaseLost):
        store.publish(old, prefix)
    assert (
        len(before) == 1
        and owner.execute("SELECT xmin,ctid,* FROM ai_agent_events").fetchall() == before
    )


@pytest.mark.parametrize("role", ["ai", "backend", "ai_worker"])
def test_memory_grants_are_separate(owner, cluster, role):
    with psycopg.connect(cluster[role], autocommit=True) as db:
        denied = [
            "SELECT ai_set_result('run-1',NULL,NULL)",
            "INSERT INTO ai_agent_events DEFAULT VALUES",
            "UPDATE ai_agent_events SET facts='{}'",
            "DELETE FROM ai_agent_events",
            "DELETE FROM ai_local_summaries",
            "UPDATE ai_local_summaries SET review_pending=false",
            "INSERT INTO ai_local_summaries(facts) VALUES ('[]')",
            "INSERT INTO ai_local_summaries(review_pending) VALUES (false)",
        ]
        if role != "ai_worker":
            denied.extend(
                [
                    "SELECT * FROM ai_visible_events",
                    "SELECT * FROM ai_agent_events",
                    "SELECT * FROM ai_local_summaries",
                    "SELECT ai_finish('run-1',NULL,NULL,'{}','{}')",
                    "INSERT INTO ai_local_summaries(revision) VALUES (1)",
                ]
            )
        for statement in denied:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                db.execute(cast(LiteralString, statement))


def test_publish_after_another_delivery_requires_fresh_snapshot(backend, client, owner, worker_dsn):
    turn(backend, client, worker_dsn, 1)
    turn(backend, client, worker_dsn, 2)
    worker = local_memory.SummaryWorker(worker_dsn)
    with psycopg.connect(worker_dsn, autocommit=True) as db:
        assert worker._publish(db, SCOPE, None, 2, ["run-1"]) == "stale"
        assert not revisions(owner)
    assert refresh(worker_dsn) == "published"
    assert revisions(owner)[0][:4] == (1, None, 4, ["run-1", "run-2"])


def test_previous_finish_path_cannot_skip_event(backend, client, owner, worker_dsn):
    enqueue(backend, client, 1, QUESTION)
    store = Jobs(worker_dsn)
    job = store.claim()
    assert job and store.reserve(job, 3)
    with psycopg.connect(worker_dsn) as db:
        db.execute("SELECT ai_save('run-1', %s, %s, 2, ARRAY['m-1'])", (job.key, ANSWER))
        db.execute("SELECT ai_finish('run-1', %s, NULL)", (job.key,))
    assert owner.execute("SELECT run_id, input_id FROM ai_agent_events").fetchall() == [
        ("run-1", "m-1")
    ]
    assert owner.execute("SELECT status FROM ai_runs").fetchone() == ("succeeded",)


@pytest.mark.parametrize("relation", ["ai_agent_events", "ai_visible_events", "ai_local_summaries"])
def test_setup_requires_context_permissions(owner, ai_dsn, worker_dsn, relation):
    name = sql.Identifier(relation)
    owner.execute(sql.SQL("REVOKE SELECT ON {} FROM ai_worker").format(name))
    try:
        with pytest.raises(ValueError, match="ai_worker"):
            Jobs(worker_dsn).check_setup(ai_dsn)
    finally:
        owner.execute(sql.SQL("GRANT SELECT ON {} TO ai_worker").format(name))


def test_analyst_keeps_confirmations_denials_and_open_questions(backend, client, owner, worker_dsn):
    proposed = "Предложение: до 18.12."
    denied = "Заказчик отказался."
    open_question = "Вопрос остаётся открытым."
    first = "Добрый день!\n" + proposed + "\n" + denied
    reply = "Да.\nНет.\n" + open_question
    turn(backend, client, worker_dsn, 1, first, reply)
    assert refresh(worker_dsn) == "published"
    (revision,) = revisions(owner)
    assert [f["text"] for f in revision[4]] == [proposed, denied, "Да.", "Нет.", open_question]
    assert owner.execute("SELECT facts FROM ai_agent_events").fetchone() == (
        {"input": [1, 2], "result": [0, 1, 2]},
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"text": QUESTION, "sources": [["run-2", "m-1", 0]]},
        {"text": "Вымышленный срок", "sources": [["run-1", "m-1", 0]]},
        {"text": QUESTION, "sources": [["run-1", "m-1", 0]], "extra": "Недоступно"},
        {"text": QUESTION, "sources": [["run-1", "m-1"]]},
        {"text": QUESTION, "sources": [["run-1", "m-1", False]]},
    ],
)
def test_unverifiable_summary_not_forwarded(backend, client, worker_dsn, owner, bad):
    turn(backend, client, worker_dsn, 1)
    assert refresh(worker_dsn) == "published"
    turn(backend, client, worker_dsn, 2, "Новое предложение?", "Вторник.")
    assert refresh(worker_dsn) == "published"
    # Damage a test copy as owner: the application itself has no UPDATE privilege.
    owner.execute("UPDATE ai_local_summaries SET facts=%s WHERE revision=2", (Jsonb([bad]),))
    request = turn(backend, client, worker_dsn, 3, "Когда?")
    assert request.dialogue[0].startswith("Сводка #1")
    assert request.dialogue[-1] == "Когда?" and "Вторник." in request.dialogue[-2]
    assert len(revisions(owner)) == 2


def test_fresher_writer_can_extend_concurrent_older_revision(backend, client, owner, worker_dsn):
    turn(backend, client, worker_dsn, 1)
    store = local_memory.SummaryWorker(worker_dsn)
    planned = Event()
    resume = Event()

    class Newer(local_memory.SummaryWorker):
        def _publish(self, db, scope, previous, through, runs):
            if previous is None:
                planned.set()
                assert resume.wait(8)
            return super()._publish(db, scope, previous, through, runs)

    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            with psycopg.connect(worker_dsn) as db, db.transaction():
                # The older revision is inserted but not yet committed.
                assert store._publish(db, SCOPE, None, 2, ["run-1"]) == "published"
                turn(backend, client, worker_dsn, 2, "Вторник?", "Вторник не утверждён.")
                newer = pool.submit(Newer(worker_dsn).run_once, *SCOPE)
                assert planned.wait(4)
        finally:
            resume.set()
        assert newer.result(timeout=5) == "published"
    first, second = revisions(owner)
    assert first[:4] == (1, None, 2, ["run-1"])
    assert second[:4] == (2, 1, 4, ["run-1", "run-2"])


def test_invalid_fact_offset_rejected_before_publication(backend, client, owner, worker_dsn):
    turn(backend, client, worker_dsn, 1)
    assert refresh(worker_dsn) == "published"
    before = revisions(owner)
    turn(backend, client, worker_dsn, 2)
    owner.execute(
        "UPDATE ai_agent_events SET facts=%s WHERE run_id='run-2'",
        (Jsonb({"input": [1], "result": [0]}),),
    )
    with pytest.raises(psycopg.errors.CheckViolation):
        refresh(worker_dsn)
    assert revisions(owner) == before


def test_refresh_requires_explicit_database_and_valid_scope(worker_dsn):
    with pytest.raises(ValueError, match="database"):
        local_memory.SummaryWorker("  ")
    worker = local_memory.SummaryWorker(worker_dsn)
    assert worker_dsn not in repr(worker)
    for scope in (("", "d-42", "analyst"), ("p-17", "*", "analyst"), ("p-17", "d-42", "A")):
        with pytest.raises(ValueError, match="scope"):
            worker.run_once(*scope)


def test_older_question_with_later_answer_is_primary_only(backend, client, owner, worker_dsn):
    enqueue(backend, client, 1, QUESTION)
    assert Worker(worker_dsn, FakeProvider(ANSWER)).run_once()
    enqueue(backend, client, 2, "Ещё вопрос")
    backend.execute("UPDATE deliveries SET next_at=NULL WHERE run_id='run-2'")
    deliver(backend, client)
    assert refresh(worker_dsn) == "published"
    assert revisions(owner)[0][2] == 3
    provider = FakeProvider("Ещё ответ")
    assert Worker(worker_dsn, provider).run_once()
    assert provider.calls[0].dialogue == (QUESTION, "Ещё вопрос")


def test_revoked_after_summary_selection_blocks_dispatch(backend, client, owner, worker_dsn):
    from langchain_core.callbacks import BaseCallbackHandler

    turn(backend, client, worker_dsn, 1)
    assert refresh(worker_dsn) == "published"
    enqueue(backend, client, 2, "Следующий вопрос")

    class Revoke(BaseCallbackHandler):
        raise_error = True

        def on_chain_start(self, *args, **kwargs):
            backend.execute("UPDATE messages SET hidden=true WHERE message_id='m-1'")

    graph = ANALYST.graph.with_config(callbacks=[Revoke()])
    provider = FakeProvider("never")
    registry = Registry((replace(ANALYST, graph=graph),))
    assert Worker(worker_dsn, provider, registry=registry).run_once()
    assert not provider.calls
    assert owner.execute("SELECT run_id FROM ai_agent_events").fetchall() == [("run-1",)]
    assert owner.execute("SELECT error_code FROM ai_runs WHERE run_id='run-2'").fetchone() == (
        "EXECUTION_FAILED",
    )
