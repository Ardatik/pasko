import json
import os
import secrets
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient

from app.api import create_app
from app.registry import ANALYST

URL = "/api/v1/runs"
LOCATION = f"{URL}/r-9001?profile_id=p-17&dialog_id=d-42"
COMMAND = {
    "run_id": "r-9001",
    "profile_id": "p-17",
    "dialog_id": "d-42",
    "message_id": "m-108",
    "agent_id": "analyst",
}
QUEUED = {"run_id": "r-9001", "status": "queued", "result": None, "error": None}


@pytest.fixture(scope="module")
def schema(cluster):
    with psycopg.connect(cluster["ai_owner"]) as db:
        db.execute((Path(__file__).parents[1] / "sql/001_ai_runs.sql").read_text())


@pytest.fixture
def owner(schema, cluster, backend):
    with psycopg.connect(cluster["ai_owner"], autocommit=True) as db:
        db.execute("TRUNCATE public.ai_runs")
        yield db


@pytest.fixture
def token():
    return secrets.token_urlsafe(32)


@pytest.fixture
def client(owner, ai_dsn, token):
    with TestClient(
        create_app(ai_dsn, token), headers={"Authorization": f"Bearer {token}"}
    ) as http:
        yield http


def counts(owner):
    return owner.execute("""
        SELECT count(*), count(*) FILTER (WHERE status='queued') FROM public.ai_runs
    """).fetchone()


def test_first_response_is_already_durable(client, owner):
    response = client.post(URL, json=COMMAND)
    assert response.status_code == 202
    assert response.headers["location"] == LOCATION
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == QUEUED
    assert counts(owner) == (1, 1)
    assert owner.execute("""
        SELECT run_id,profile_id,dialog_id,message_id,agent_id,status,result_text,error_code
        FROM public.ai_runs
    """).fetchall() == [("r-9001", "p-17", "d-42", "m-108", "analyst", "queued", None, None)]


def assert_error(response, status, code):
    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"] == "application/json"
    body = response.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message"}
    assert body["error"]["code"] == code
    assert isinstance(body["error"]["message"], str) and body["error"]["message"].strip()
    assert all(value not in response.text for value in [*COMMAND.values(), "Какие сроки", "Позже"])


def test_repeat_and_get_never_invoke_or_rewrite(client, owner):
    with patch.object(ANALYST.graph, "invoke", side_effect=AssertionError) as invoke:
        assert client.post(URL, json=COMMAND).status_code == 202
        version = owner.execute("SELECT xmin, ctid, * FROM ai_runs").fetchall()
        for response in (
            client.get(LOCATION),
            client.get(LOCATION),
            client.post(URL, json=dict(reversed(COMMAND.items()))),
        ):
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            assert response.json() == QUEUED
        invoke.assert_not_called()
    assert counts(owner) == (1, 1)
    assert owner.execute("SELECT xmin, ctid, * FROM ai_runs").fetchall() == version


@pytest.mark.parametrize(
    ("change", "status", "code"),
    [
        ({"agent_id": "reviewer"}, 409, "RUN_CONFLICT"),
        ({"message_id": "missing"}, 409, "RUN_CONFLICT"),
        ({"profile_id": "P-17"}, 404, "NOT_FOUND"),
        ({"dialog_id": "D-42", "agent_id": "unknown"}, 404, "NOT_FOUND"),
        ({"run_id": "r-9002"}, 409, "SOURCE_MISMATCH"),
    ],
)
def test_changed_repeat(client, owner, change, status, code):
    assert client.post(URL, json=COMMAND).status_code == 202
    before = owner.execute("SELECT xmin, ctid, * FROM ai_runs").fetchall()
    assert_error(client.post(URL, json=COMMAND | change), status, code)
    assert owner.execute("SELECT xmin, ctid, * FROM ai_runs").fetchall() == before


@pytest.mark.parametrize(
    ("change", "status", "code"),
    [
        ({"agent_id": "missing"}, 422, "UNKNOWN_AGENT"),
        ({"message_id": "missing"}, 404, "NOT_FOUND"),
        ({"message_id": "m-109"}, 409, "SOURCE_MISMATCH"),
        ({"profile_id": "P-17"}, 409, "SOURCE_MISMATCH"),
    ],
)
def test_rejected_new_run(client, owner, change, status, code):
    assert_error(client.post(URL, json=COMMAND | change), status, code)
    assert counts(owner) == (0, 0)


@pytest.mark.parametrize("length", [1, 64])
def test_registered_agent_and_id_boundaries(owner, backend, ai_dsn, token, length):
    agent = replace(ANALYST, code="a" + "_" * (length - 1))
    key = "0" + "-" * (length - 1)
    command = dict.fromkeys(("run_id", "message_id", "profile_id", "dialog_id"), key)
    command["agent_id"] = agent.code
    backend.execute("INSERT INTO dialogs(profile_id,dialog_id) VALUES (%s,%s)", (key, key))
    backend.execute(
        """
        INSERT INTO messages (profile_id,dialog_id,message_id,position,role,content,agent_id,run_id)
        VALUES (%s,%s,%s,1,'user','Какие сроки утверждены?',%s,%s)
    """,
        (key, key, key, agent.code, key),
    )
    app = create_app(ai_dsn, token, registrations=(ANALYST, agent))
    with TestClient(app, headers={"Authorization": f"Bearer {token}"}) as http:
        response = http.post(URL, json=command)
        assert response.status_code == 202
        assert response.json() == QUEUED | {"run_id": key}
        read = http.get(response.headers["location"])
        assert read.status_code == 200 and read.json() == response.json()
        assert owner.execute("SELECT agent_id FROM ai_runs").fetchall() == [(agent.code,)]


def test_failed_example_from_contract(client, owner, backend):
    backend.execute("""
        INSERT INTO messages (profile_id,dialog_id,message_id,position,role,content,agent_id,run_id)
        VALUES ('p-17','d-42','m-110',4,'user','Уточнение','analyst','r-9002')
    """)
    command = COMMAND | {"run_id": "r-9002", "message_id": "m-110"}
    accepted = client.post(URL, json=command)
    assert accepted.status_code == 202
    owner.execute("UPDATE ai_runs SET status='failed', error_code='STATE_MIGRATION_FAILED'")
    for response in (client.get(accepted.headers["location"]), client.post(URL, json=command)):
        assert response.status_code == 200
        assert response.json() == {
            "run_id": "r-9002",
            "status": "failed",
            "result": None,
            "error": {
                "code": "STATE_MIGRATION_FAILED",
                "message": "Не удалось привести сохранённые данные к новой структуре.",
            },
        }
    assert counts(owner) == (1, 0)


def test_private_agent_and_replay_after_registry_change(owner, ai_dsn, token, client):
    private = replace(ANALYST, external=False)
    app = create_app(ai_dsn, token, registrations=(private,))
    with TestClient(app, headers={"Authorization": f"Bearer {token}"}) as http:
        assert_error(http.post(URL, json=COMMAND), 422, "UNKNOWN_AGENT")
        assert counts(owner) == (0, 0)
        assert client.post(URL, json=COMMAND).status_code == 202
        replay = http.post(URL, json=COMMAND)
        assert replay.status_code == 200 and replay.json() == QUEUED
        assert counts(owner) == (1, 1)


@pytest.mark.parametrize(
    "override", [{"profile_id": "P-17"}, {"dialog_id": "D-42"}, {"run_id": "R-9001"}]
)
def test_get_wrong_scope(client, owner, override):
    assert_error(client.get(LOCATION), 404, "NOT_FOUND")
    assert counts(owner) == (0, 0)
    assert client.post(URL, json=COMMAND).status_code == 202
    q = COMMAND | override
    assert_error(
        client.get(
            f"{URL}/{q['run_id']}",
            params={"profile_id": q["profile_id"], "dialog_id": q["dialog_id"]},
        ),
        404,
        "NOT_FOUND",
    )
    assert counts(owner) == (1, 1)


@pytest.mark.parametrize(
    "revoke",
    [
        "UPDATE messages SET hidden=true WHERE run_id='r-9001'",
        "UPDATE dialogs SET ai_allowed=false WHERE profile_id='p-17'",
    ],
)
def test_revoked_original_precedes_conflict(client, owner, backend, revoke):
    assert client.post(URL, json=COMMAND).status_code == 202
    backend.execute(revoke)
    assert_error(client.get(LOCATION), 404, "NOT_FOUND")
    for change in ({}, {"agent_id": "unknown"}, {"message_id": "m-107"}):
        assert_error(client.post(URL, json=COMMAND | change), 404, "NOT_FOUND")
    assert counts(owner) == (1, 1)


def test_other_client_cannot_replay_or_read(owner, client):
    owner.execute("""
        INSERT INTO ai_runs (run_id, client_id, profile_id, dialog_id, message_id, agent_id)
        VALUES ('r-9001','other','p-17','d-42','m-108','analyst')
    """)
    assert_error(client.get(LOCATION), 404, "NOT_FOUND")
    assert_error(client.post(URL, json=COMMAND), 404, "NOT_FOUND")
    assert counts(owner) == (1, 1)


@pytest.mark.parametrize(
    "auth", [None, "Basic wrong", "Bearer wrong", "Bearer", "Bearer ", "wrong"]
)
def test_bad_auth_never_reaches_validation(owner, ai_dsn, token, auth, caplog):
    with TestClient(create_app(ai_dsn, token)) as http:
        headers = {} if auth is None else {"Authorization": auth}
        for response in (
            http.post(URL, headers=headers, json=COMMAND),
            http.get(LOCATION, headers=headers),
            http.post(URL, headers=headers, content=b"{"),
            http.get(URL + "/bad!", headers=headers),
        ):
            assert_error(response, 401, "UNAUTHENTICATED")
            assert response.headers["www-authenticate"] == "Bearer"
            assert token not in response.text
    assert counts(owner) == (0, 0)
    assert token not in caplog.text


def test_duplicate_auth_header(client, token, owner):
    auth = ("Authorization", f"Bearer {token}")
    assert_error(client.post(URL, headers=[auth, auth], json=COMMAND), 401, "UNAUTHENTICATED")
    assert counts(owner) == (0, 0)


@pytest.mark.parametrize("token", [None, "", " ", "a b", "bad\n", "ключ"])
def test_no_default_credential(ai_dsn, token):
    with pytest.raises(ValueError):
        create_app(ai_dsn, token)


def test_factory_fails_closed(ai_dsn, monkeypatch):
    from app.api import from_env

    monkeypatch.setenv("AI_DATABASE_URL", ai_dsn)
    monkeypatch.delenv("AI_SERVICE_TOKEN", raising=False)
    with pytest.raises(ValueError):
        from_env()
    monkeypatch.setenv("AI_SERVICE_TOKEN", secrets.token_urlsafe(32))
    monkeypatch.delenv("AI_DATABASE_URL")
    with pytest.raises(ValueError):
        from_env()


@pytest.mark.parametrize(
    "body",
    [
        b"{",
        b"",
        b" ",
        b"{}{}",
        b'{"run_id": "\xff"}',
        b'{"run_id": NaN}',
        json.dumps(COMMAND).encode("utf-16"),
        b'{"run_id":"r-9002",' + json.dumps(COMMAND).encode()[1:],
        b'{"run\\u005fid":"r-9001",' + json.dumps(COMMAND).encode()[1:],
        b'{"a":{"b":0,"b":1}}',
        b"[" * 2000,
    ],
)
def test_invalid_json(client, owner, body):
    response = client.post(URL, content=body, headers={"Content-Type": "application/json"})
    assert_error(response, 400, "INVALID_JSON")
    assert counts(owner) == (0, 0)


@pytest.mark.parametrize(
    "content_type",
    [
        None,
        "text/plain",
        "application/jsonp",
        "application/x+json",
        "application/json; charset=utf-16",
        "application/json; charset=ascii; charset=utf-8",
    ],
)
def test_media_type(client, owner, content_type):
    headers = {} if content_type is None else {"Content-Type": content_type}
    response = client.post(URL, content=json.dumps(COMMAND), headers=headers)
    assert_error(response, 415, "UNSUPPORTED_MEDIA_TYPE")
    assert counts(owner) == (0, 0)


def test_utf8_json(client, owner):
    response = client.post(
        URL,
        content=json.dumps(COMMAND),
        headers={"Content-Type": 'application/json; charset="UTF-8"'},
    )
    assert response.status_code == 202 and counts(owner) == (1, 1)


@pytest.mark.parametrize(
    "body",
    [
        [],
        "string",
        123,
        True,
        {},
        {**COMMAND, "extra": "private"},
        {**COMMAND, "agent_id": "Analyst"},
        {**COMMAND, "agent_id": "x-y"},
        {**COMMAND, "agent_id": "a" * 65},
        {**COMMAND, "run_id": "a" * 65},
        {**COMMAND, "profile_id": "p-17\n"},
        {**COMMAND, "message_id": "_bad"},
        {**COMMAND, "dialog_id": "Диалог"},
        {**COMMAND, "run_id": " r-9001"},
        {**COMMAND, "profile_id": "p-17 "},
        {**COMMAND, "run_id": "\ud800"},
        *[{k: v for k, v in COMMAND.items() if k != key} for key in COMMAND],
        *[COMMAND | {key: bad} for key in COMMAND for bad in (None, "", 1, True, [], {})],
    ],
)
def test_strict_body(client, owner, body):
    response = client.post(
        URL, content=json.dumps(body), headers={"Content-Type": "application/json"}
    )
    assert_error(response, 422, "INVALID_REQUEST")
    assert counts(owner) == (0, 0)


@pytest.mark.parametrize(
    "path",
    [
        URL + "/r-9001",
        LOCATION + "&unknown=1",
        LOCATION + "&profile_id=p-17",
        LOCATION + "&dialog_id=x",
        LOCATION.replace("p-17", ""),
        LOCATION.replace("d-42", "_bad"),
        LOCATION.replace("p-17", "p-17%0A"),
        LOCATION.replace("r-9001", "a" * 65),
        LOCATION.replace("r-9001", "a%20"),
    ],
)
def test_strict_get(client, owner, path):
    assert_error(client.get(path), 422, "INVALID_REQUEST")
    assert counts(owner) == (0, 0)


def test_no_get_body_or_post_query(client, owner):
    assert_error(client.request("GET", LOCATION, content=b"{}"), 422, "INVALID_REQUEST")
    assert_error(client.post(URL + "?agent_id=extra", json=COMMAND), 422, "INVALID_REQUEST")
    assert counts(owner) == (0, 0)


def test_auth_precedes_bad_json(owner, ai_dsn, token):
    with TestClient(create_app(ai_dsn, token)) as http:
        response = http.post(URL, content=b"{", headers={"Content-Type": "application/json"})
    assert_error(response, 401, "UNAUTHENTICATED")
    assert counts(owner) == (0, 0)


@pytest.mark.parametrize("revoke", [False, True])
def test_parallel_insert_waits_for_real_database_winner(owner, ai_dsn, token, backend, revoke):
    # SHARE allows both SELECTs but blocks both RowExclusiveLocks at INSERT.
    # Waiting at the HTTP client alone would not demonstrate a database race.
    app = create_app(ai_dsn, token)

    def send():
        with TestClient(app) as http:
            return http.post(URL, json=COMMAND, headers={"Authorization": f"Bearer {token}"})

    with ThreadPoolExecutor(max_workers=2) as pool:
        with owner.transaction():
            owner.execute("LOCK TABLE public.ai_runs IN SHARE MODE")
            futures = [pool.submit(send) for _ in range(2)]
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                waiting = owner.execute("""
                    SELECT DISTINCT pid FROM pg_locks WHERE relation='public.ai_runs'::regclass
                    AND mode='RowExclusiveLock' AND NOT granted
                """).fetchall()
                if len(waiting) == 2:
                    break
                time.sleep(0.01)
            assert len(waiting) == 2
            assert not any(f.done() for f in futures)
            if revoke:
                backend.execute("UPDATE dialogs SET ai_allowed=false WHERE profile_id='p-17'")
        responses = [f.result(timeout=10) for f in futures]
    if revoke:
        for response in responses:
            assert_error(response, 404, "NOT_FOUND")
        assert counts(owner) == (0, 0)
        return
    assert sorted(r.status_code for r in responses) == [200, 202]
    assert all(r.json() == QUEUED for r in responses)
    assert counts(owner) == (1, 1)


def test_commit_rejection_does_not_acknowledge_or_leave_a_job(client, owner, caplog):
    owner.execute("""
        CREATE FUNCTION abort_commit() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'synthetic-private-diagnostic'; END; $$;
        CREATE CONSTRAINT TRIGGER fail_commit AFTER INSERT ON public.ai_runs
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION abort_commit()
    """)
    try:
        response = client.post(URL, json=COMMAND)
        assert_error(response, 500, "INTERNAL_ERROR")
        assert "synthetic-private-diagnostic" not in response.text + caplog.text
        assert "location" not in response.headers
        assert counts(owner) == (0, 0)
        assert_error(client.get(LOCATION), 404, "NOT_FOUND")
    finally:
        owner.execute("DROP TRIGGER fail_commit ON public.ai_runs; DROP FUNCTION abort_commit()")
    assert client.post(URL, json=COMMAND).status_code == 202
    assert counts(owner) == (1, 1)


@pytest.mark.parametrize("method", ["get", "post"])
def test_unexpected_error_is_safe_json(owner, ai_dsn, token, caplog, method):
    from app.runs import Runs

    action = "accept" if method == "post" else "get"
    with (
        patch.object(Runs, action, side_effect=RuntimeError("private-diagnostic")),
        TestClient(
            create_app(ai_dsn, token),
            headers={"Authorization": f"Bearer {token}"},
            raise_server_exceptions=False,
        ) as http,
    ):
        response = http.post(URL, json=COMMAND) if method == "post" else http.get(LOCATION)
    assert_error(response, 500, "INTERNAL_ERROR")
    assert "private-diagnostic" not in response.text + caplog.text
    assert counts(owner) == (0, 0)


def test_unavailable_database(owner, ai_dsn, token, caplog):
    from psycopg.conninfo import make_conninfo

    unavailable = make_conninfo(ai_dsn, port=5433)
    with TestClient(
        create_app(unavailable, token), headers={"Authorization": f"Bearer {token}"}
    ) as http:
        for response in (http.post(URL, json=COMMAND), http.get(LOCATION)):
            assert_error(response, 503, "UNAVAILABLE")
            for private in [token, ai_dsn, "PGSQL", "Traceback", "OperationalError"]:
                assert private not in response.text + caplog.text
    assert counts(owner) == (0, 0)


@pytest.mark.parametrize(
    ("state", "text", "code"),
    [
        ("running", None, None),
        ("succeeded", "Пятница предложена, но срок пока не утверждён.", None),
        *[
            ("failed", None, c)
            for c in (
                "STATE_MIGRATION_FAILED",
                "PROVIDER_UNAVAILABLE",
                "INVALID_AGENT_RESULT",
                "EXECUTION_FAILED",
            )
        ],
    ],
)
def test_read_current_state_after_restart(owner, client, ai_dsn, state, text, code, backend):
    assert client.post(URL, json=COMMAND).status_code == 202
    if state == "succeeded":
        owner.execute("UPDATE ai_runs SET status='running'")
    owner.execute("UPDATE ai_runs SET status=%s,result_text=%s,error_code=%s", (state, text, code))
    assert counts(owner) == (1, 0)
    before = owner.execute("SELECT xmin, ctid, * FROM ai_runs").fetchall()
    # New application and a rotated credential identify the same service client.
    new_token = secrets.token_urlsafe(32)
    app = create_app(ai_dsn, new_token)
    with TestClient(app, headers={"Authorization": f"Bearer {new_token}"}) as http:
        read = http.get(LOCATION)
        repeat = http.post(URL, json=COMMAND)
        assert read.status_code == repeat.status_code == 200
        assert read.json() == repeat.json()
        body = read.json()
        assert set(body) == set(QUEUED)
        assert body["status"] == state and body["run_id"] == "r-9001"
        assert body["result"] == ({"text": text} if text else None)
        if code:
            assert set(body["error"]) == {"code", "message"}
            assert body["error"]["code"] == code and body["error"]["message"].strip()
            assert all(v not in read.text for v in [new_token, "Какие сроки", "Traceback"])
        else:
            assert body["error"] is None
        assert owner.execute("SELECT xmin, ctid, * FROM ai_runs").fetchall() == before
        backend.execute("UPDATE dialogs SET ai_allowed=false")
        for response in (http.get(LOCATION), http.post(URL, json=COMMAND)):
            assert_error(response, 404, "NOT_FOUND")
            assert "Пятница" not in response.text


@pytest.mark.parametrize(
    ("state", "text", "code"),
    [
        ("queued", "leak", None),
        ("running", None, "EXECUTION_FAILED"),
        ("failed", None, None),
        ("failed", "leak", "EXECUTION_FAILED"),
        ("failed", None, "secret-diagnostic"),
        ("succeeded", None, None),
        ("succeeded", " ", None),
        ("succeeded", "reply", "INVALID_AGENT_RESULT"),
        ("unexpected", None, None),
    ],
)
def test_database_rejects_inconsistent_state(client, owner, state, text, code):
    assert client.post(URL, json=COMMAND).status_code == 202
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            "UPDATE ai_runs SET status=%s,result_text=%s,error_code=%s", (state, text, code)
        )
    assert counts(owner) == (1, 1)


def test_runtime_rights_and_unique_input(client, owner, ai_dsn, backend):
    assert client.post(URL, json=COMMAND).status_code == 202
    with psycopg.connect(ai_dsn, autocommit=True) as db:
        with pytest.raises(psycopg.errors.UniqueViolation):
            db.execute("""
                INSERT INTO ai_runs(run_id,client_id,profile_id,dialog_id,message_id,agent_id)
                VALUES ('r-new','backend','p-17','d-42','m-108','analyst')
            """)
        for connection in (db, backend):
            for sql in ("UPDATE ai_runs SET status='running'", "DELETE FROM ai_runs"):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    connection.execute(sql)
    assert counts(owner) == (1, 1)


def test_openapi_agrees_with_contract(ai_dsn, token):
    doc = create_app(ai_dsn, token).openapi()
    assert token not in str(doc) and ai_dsn not in str(doc)
    assert set(doc["paths"]) == {URL, URL + "/{run_id}"}
    post = doc["paths"][URL]["post"]
    get = doc["paths"][URL + "/{run_id}"]["get"]
    assert "requestBody" not in get
    assert post["requestBody"]["required"] is True
    content = post["requestBody"]["content"]
    assert set(content) == {"application/json"}
    command = content["application/json"]["schema"]
    assert set(command["required"]) == set(command["properties"]) == set(COMMAND)
    assert command["additionalProperties"] is False
    for name, value in command["properties"].items():
        pattern = (
            "^[a-z][a-z0-9_]{0,63}$" if name == "agent_id" else "^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"
        )
        assert value["type"] == "string" and value["pattern"] == pattern
    assert {(p["name"], p["in"], p["required"]) for p in get["parameters"]} == {
        ("run_id", "path", True),
        ("profile_id", "query", True),
        ("dialog_id", "query", True),
    }
    assert all(
        p["schema"]["pattern"] == "^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$" for p in get["parameters"]
    )
    common = {"200", "401", "403", "404", "422", "429", "500", "503"}
    assert set(get["responses"]) == common
    assert set(post["responses"]) == common | {"202", "400", "409", "415"}
    components = doc["components"]
    assert components["securitySchemes"]["HTTPBearer"]["scheme"] == "bearer"
    for op in (post, get):
        assert op["security"] == [{"HTTPBearer": []}]
        for status, res in op["responses"].items():
            target = "RunView" if status in {"200", "202"} else "RequestError"
            assert res["content"]["application/json"]["schema"] == {
                "$ref": f"#/components/schemas/{target}"
            }
            assert res["headers"]["Cache-Control"]["schema"]["const"] == "no-store"
            assert res["headers"]["Cache-Control"]["required"] is True
            assert ("Location" in res["headers"]) == (status == "202")
            if status == "202":
                assert res["headers"]["Location"]["required"] is True
                assert "queued" in res["description"]
            if status == "401":
                assert res["headers"]["WWW-Authenticate"]["schema"]["const"] == "Bearer"
    view = components["schemas"]["RunView"]
    assert set(view["required"]) == set(view["properties"]) == set(QUEUED)
    assert set(view["properties"]["status"]["enum"]) == {"queued", "running", "succeeded", "failed"}
    assert components["schemas"]["RequestError"]["required"] == ["error"]
    assert set(components["schemas"]["ErrorDetail"]["required"]) == {"code", "message"}
    assert components["schemas"]["Result"]["properties"]["text"]["minLength"] == 1
    assert set(components["schemas"]["RunFailure"]["properties"]["code"]["enum"]) == {
        "STATE_MIGRATION_FAILED",
        "PROVIDER_UNAVAILABLE",
        "INVALID_AGENT_RESULT",
        "EXECUTION_FAILED",
    }
    assert "HTTPValidationError" not in components["schemas"]


@pytest.mark.parametrize("lose_ack", [False, True])
def test_loopback_restart(owner, ai_dsn, token, lose_ack):
    # Listen before passing the socket to the child: no free-port race or startup sleep.
    for first in (True, False):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen()
            port = sock.getsockname()[1]
            server = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "app.api:from_env",
                    "--factory",
                    "--fd",
                    str(sock.fileno()),
                    "--no-access-log",
                ],
                pass_fds=(sock.fileno(),),
                cwd=Path(__file__).parents[1],
                env={**os.environ, "AI_DATABASE_URL": ai_dsn, "AI_SERVICE_TOKEN": token},
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            try:
                if first and lose_ack:
                    # Wait for the independent DB observer, never read the HTTP response.
                    connection = HTTPConnection("127.0.0.1", port, timeout=12)
                    try:
                        connection.request(
                            "POST",
                            URL,
                            body=json.dumps(COMMAND),
                            headers={
                                "Authorization": f"Bearer {token}",
                                "Content-Type": "application/json",
                            },
                        )
                        deadline = time.monotonic() + 12
                        while counts(owner) == (0, 0) and time.monotonic() < deadline:
                            time.sleep(0.01)
                        assert counts(owner) == (1, 1)
                    finally:
                        connection.close()
                    continue
                with httpx.Client(
                    base_url=f"http://127.0.0.1:{port}",
                    trust_env=False,
                    timeout=12,
                    headers={"Authorization": f"Bearer {token}"},
                ) as http:
                    if not first:
                        read = http.get(LOCATION)
                        assert read.status_code == 200 and read.json() == QUEUED
                    response = http.post(URL, json=COMMAND)
                    assert response.status_code == (202 if first else 200)
                    assert response.json() == QUEUED
                    assert counts(owner) == (1, 1)
            finally:
                server.terminate()
                output, _ = server.communicate(timeout=10)
                assert token not in output and ai_dsn not in output


def test_accept_does_not_inherit_async_commit(owner, ai_dsn, token):
    from psycopg.conninfo import make_conninfo

    owner.execute("""
        CREATE FUNCTION check_commit_mode() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF current_setting('synchronous_commit') = 'off' THEN
                RAISE EXCEPTION 'durability disabled';
            END IF;
            RETURN NEW;
        END; $$;
        CREATE CONSTRAINT TRIGGER verify_commit AFTER INSERT ON public.ai_runs
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_commit_mode()
    """)
    try:
        app = create_app(make_conninfo(ai_dsn, options="-c synchronous_commit=off"), token)
        with TestClient(app, headers={"Authorization": f"Bearer {token}"}) as http:
            assert http.post(URL, json=COMMAND).status_code == 202
        assert counts(owner) == (1, 1)
    finally:
        owner.execute(
            "DROP TRIGGER verify_commit ON public.ai_runs; DROP FUNCTION check_commit_mode()"
        )
