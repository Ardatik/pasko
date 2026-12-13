from dataclasses import replace

import psycopg
import pytest
from langchain_core.callbacks import BaseCallbackHandler

from app.memory import Source
from app.providers import FakeProvider
from app.registry import ANALYST, Agents


def test_projection_and_restricted_login(ai_dsn):
    with psycopg.connect(ai_dsn, autocommit=True) as db:
        assert db.execute("SELECT current_user, session_user").fetchone() == ("ai", "ai")
        view = db.execute("SELECT * FROM public.v_ai_messages_v1")
        assert view.description is not None
        assert [c.name for c in view.description] == [
            "profile_id",
            "dialog_id",
            "message_id",
            "position",
            "role",
            "content",
            "agent_id",
            "run_id",
        ]
        for statement in (
            "SELECT * FROM public.messages",
            "SELECT * FROM public.dialogs",
            "UPDATE public.messages SET content = 'edited'",
            "INSERT INTO public.messages DEFAULT VALUES",
            "DELETE FROM public.messages",
            "TRUNCATE public.messages",
            "UPDATE public.dialogs SET ai_allowed = true",
            "CREATE TABLE public.extra (key int)",
            "SET ROLE backend",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                db.execute(statement)
        for action in ("INSERT", "UPDATE", "DELETE"):
            assert db.execute(
                "SELECT has_table_privilege('public.v_ai_messages_v1', %s)", (action,)
            ).fetchone() == (False,)


SOURCE = dict(
    profile_id="p-17", dialog_id="d-42", message_id="m-108", run_id="r-9001", agent_id="analyst"
)


def test_analyst_sees_only_bound_prefix(backend, ai_dsn):
    provider = FakeProvider("Не утверждены.")
    answer = Agents(provider).run_command(ai_dsn, **SOURCE)
    assert answer.text == "Не утверждены."
    (request,) = provider.calls
    assert request.metadata.agent_id == "analyst"
    assert request.dialogue == ("Предложена пятница", "Какие сроки утверждены?")
    assert all(text not in request.system for text in request.dialogue)


@pytest.mark.parametrize(
    "override",
    [
        {"run_id": "R-9001"},
        {"profile_id": "P-17"},  # Same message ID, but bound to its own run.
        {"dialog_id": "D-42"},
        {"message_id": "m-109"},  # Same run and agent, but an assistant response.
        {"message_id": "m-107"},  # Not bound to a run.
    ],
)
def test_source_mismatch(backend, ai_dsn, override):
    provider = FakeProvider("Недопустимый ответ")
    with pytest.raises(ValueError, match="^SOURCE_MISMATCH$"):
        Agents(provider).run_command(ai_dsn, **(SOURCE | override))
    assert not provider.calls


def test_other_agent_on_visible_input(backend, ai_dsn):
    backend.execute("""
        INSERT INTO messages
            (profile_id, dialog_id, message_id, position, role, content, agent_id, run_id)
        VALUES ('p-17', 'd-42', 'm-110', 4, 'user', 'Другая задача', 'other', 'r-9002')
    """)
    source = dict(SOURCE, message_id="m-110", run_id="r-9002")
    provider = FakeProvider("Нет")
    with pytest.raises(ValueError, match="^SOURCE_MISMATCH$"):
        Agents(provider).run_command(ai_dsn, **source)
    assert not provider.calls


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE messages SET hidden = true WHERE run_id = 'r-9001'",
        "UPDATE messages SET deleted = true WHERE run_id = 'r-9001'",
        "UPDATE messages SET ai_allowed = false WHERE run_id = 'r-9001'",
        "UPDATE dialogs SET ai_allowed = false WHERE profile_id = 'p-17' AND dialog_id = 'd-42'",
        "DELETE FROM messages WHERE run_id = 'r-9001'",
    ],
)
def test_unavailable_never_falls_back_to_another_scope(backend, ai_dsn, change):
    backend.execute(change)
    provider = FakeProvider("Нет")
    with pytest.raises(ValueError, match="^NOT_FOUND$"):
        Agents(provider).run_command(ai_dsn, **SOURCE)
    assert not provider.calls


def test_hidden_history_is_not_appended(backend, ai_dsn):
    backend.execute("UPDATE messages SET hidden = true WHERE message_id = 'm-107'")
    provider = FakeProvider("Нет")
    Agents(provider).run_command(ai_dsn, **SOURCE)
    (request,) = provider.calls
    assert request.dialogue == ("Какие сроки утверждены?",)


@pytest.mark.parametrize(
    "override",
    [
        {"profile_id": " p-17"},
        {"profile_id": "p-17\n"},
        {"dialog_id": ""},
        {"dialog_id": None},
        {"message_id": 108},
        {"message_id": "m' OR true --"},
        {"run_id": "r" * 65},
        {"run_id": "_run"},
        {"agent_id": "Analyst"},
        {"agent_id": "analyst\n"},
        {"agent_id": "a" * 65},
    ],
)
def test_invalid_command(backend, ai_dsn, override):
    provider = FakeProvider("Нет")
    with pytest.raises(ValueError, match="^INVALID_REQUEST$"):
        Agents(provider).run_command(ai_dsn, **(SOURCE | override))
    assert not provider.calls


def test_opaque_ids_at_maximum_length(backend, ai_dsn):
    key = "0_" + "Z-" * 31
    code = "a" + "_" * 63
    backend.execute("INSERT INTO dialogs (profile_id, dialog_id) VALUES (%s, %s)", (key, key))
    backend.execute(
        """
        INSERT INTO messages
            (profile_id, dialog_id, message_id, position, role, content, agent_id, run_id)
        VALUES (%s,%s,%s,1,'user','На границе',%s,%s)
    """,
        (key, key, key, code, key),
    )
    provider = FakeProvider("Да")
    Agents(provider, (replace(ANALYST, code=code),)).run_command(
        ai_dsn, profile_id=key, dialog_id=key, message_id=key, run_id=key, agent_id=code
    )
    (request,) = provider.calls
    assert request.dialogue == ("На границе",)


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE messages SET hidden = true WHERE message_id = 'm-108'",
        "UPDATE messages SET hidden = true WHERE message_id = 'm-107'",
        "UPDATE dialogs SET ai_allowed = false WHERE profile_id = 'p-17'",
    ],
)
def test_revoke_after_read_before_provider(backend, ai_dsn, change):
    # The real graph starts after loading context, before its node calls generate().
    class Revoke(BaseCallbackHandler):
        raise_error = True
        revoked = False

        def on_chain_start(self, *args, **kwargs):
            if not self.revoked:
                backend.execute(change)
                self.revoked = True

    revoke = Revoke()
    graph = ANALYST.graph.with_config(callbacks=[revoke])
    provider = FakeProvider("Недопустимый ответ")
    agents = Agents(provider, (replace(ANALYST, graph=graph),))
    with pytest.raises(ValueError) as failure:
        agents.run_command(ai_dsn, **SOURCE)
    assert failure.value.args == ("NOT_FOUND",)
    assert str(failure.value) == "NOT_FOUND"
    assert revoke.revoked
    assert not provider.calls


def test_revoked_during_provider_cannot_return_answer(backend, ai_dsn):
    class RevokeOnGenerate(FakeProvider):
        def generate(self, request):
            # A second connection as the same restricted role sees its own sessions.
            with psycopg.connect(ai_dsn) as observer:
                assert observer.execute("""
                    SELECT count(*) FROM pg_stat_activity
                    WHERE usename = current_user AND pid <> pg_backend_pid()
                      AND xact_start IS NOT NULL
                """).fetchone() == (0,)
            backend.execute("UPDATE dialogs SET ai_allowed = false WHERE profile_id = 'p-17'")
            return super().generate(request)

    provider = RevokeOnGenerate("Скрытый результат")
    with pytest.raises(ValueError, match="^NOT_FOUND$"):
        Agents(provider).run_command(ai_dsn, **SOURCE)
    assert len(provider.calls) == 1


@pytest.mark.parametrize("user", ["backend", "postgres"])
def test_ai_cannot_reconnect_as_owner(ai_dsn, user):
    with pytest.raises(psycopg.OperationalError, match="password authentication failed"):
        with psycopg.connect(ai_dsn, user=user):
            pytest.fail("Expected separate credentials")


def test_repeatable_read_during_concurrent_revocation(backend, ai_dsn):
    class ReadWhileRevoking(Source):
        def _input_position(self, db):
            position = super()._input_position(db)
            # Commit on an independent connection between the two real AI queries.
            backend.execute("UPDATE messages SET hidden = true WHERE message_id = 'm-107'")
            return position

    original = ReadWhileRevoking(ai_dsn, **SOURCE).read()
    assert original == (("m-107", "Предложена пятница"), ("m-108", "Какие сроки утверждены?"))
    current = Source(ai_dsn, **SOURCE)
    assert current.read() == (("m-108", "Какие сроки утверждены?"),)
    with pytest.raises(ValueError, match="^NOT_FOUND$"):
        current.recheck(original)


@pytest.mark.parametrize("dsn", ["", "   ", None])
def test_source_does_not_default_to_ambient_database(dsn):
    with pytest.raises(ValueError):
        Source(dsn, **SOURCE)


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE messages SET position = 17 WHERE message_id = 'm-108'",
        "UPDATE messages SET content = 'new' WHERE message_id = 'm-108'",
        "UPDATE messages SET run_id = 'r-9003' WHERE run_id = 'r-9001' AND role = 'user'",
    ],
)
def test_backend_input_cannot_be_silently_rewritten(backend, statement):
    with pytest.raises(psycopg.errors.CheckViolation):
        backend.execute(statement)


def test_configuration_cannot_come_from_command(backend, ai_dsn):
    provider = FakeProvider("не вызывать")
    with pytest.raises(TypeError):
        Agents(provider).run_command(**(SOURCE | {"dsn": ai_dsn}))
    assert not provider.calls


@pytest.mark.parametrize(
    "override", [{"profile_id": "missing"}, {"dialog_id": "missing"}, {"message_id": "missing"}]
)
def test_absent_scope_or_message(backend, ai_dsn, override):
    provider = FakeProvider("Недопустимый ответ")
    with pytest.raises(ValueError, match="^NOT_FOUND$"):
        Agents(provider).run_command(ai_dsn, **(SOURCE | override))
    assert not provider.calls


def test_projection_permission_failure_is_not_empty_context(backend, ai_dsn):
    provider = FakeProvider("Недопустимый ответ")
    backend.execute("REVOKE SELECT ON v_ai_messages_v1 FROM ai")
    try:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            Agents(provider).run_command(ai_dsn, **SOURCE)
        assert not provider.calls
    finally:
        backend.execute("GRANT SELECT ON v_ai_messages_v1 TO ai")


@pytest.mark.parametrize("registrations", [(), (replace(ANALYST, external=False),)])
def test_database_does_not_authorize_an_unregistered_or_internal_agent(
    backend, ai_dsn, registrations
):
    provider = FakeProvider("Недопустимый ответ")
    with pytest.raises(ValueError, match="^UNKNOWN_AGENT$"):
        Agents(provider, registrations).run_command(ai_dsn, **SOURCE)
    assert not provider.calls


@pytest.mark.parametrize("run_id", ["r-other", "missing"])
def test_reply_requires_matching_input_in_same_dialog(backend, run_id):
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        backend.execute(
            """
            INSERT INTO messages
                (profile_id, dialog_id, message_id, position, role, content, agent_id, run_id)
            VALUES ('p-17', 'd-42', 'reply', 4, 'assistant', 'Ответ', 'analyst', %s)
        """,
            (run_id,),
        )
