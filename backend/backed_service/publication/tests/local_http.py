"""Loopback-only test composition, never imported by the publication module."""

import argparse
import json
import multiprocessing
import secrets
import socket
import sqlite3
import tempfile
from contextlib import contextmanager, closing
from http.client import HTTPConnection
from pathlib import Path

import uvicorn
from fastapi import FastAPI

PREFIX = "/api/ui/v1"
A6 = "/diagnoses/d1/publication"
INTENT = {"base_revision": 15, "proposal_id": "a1", "prd_id": "prd2"}
BRIEF = {
    "title": "Проверка реквизитов",
    "goal": "Проверить номер заказа.",
    "constraints": ["Без реальной отправки."],
    "steps": [
        {
            "step_id": "s1",
            "title": "Проверка",
            "description": "Проверить реквизиты.",
            "input_description": "Карточка заказа.",
            "output_description": "Признак полноты.",
            "scenarios": [
                {"scenario_id": "sc1", "label": "Есть номер", "required": True}
            ],
        }
    ],
}


def serve(path, sessions, ready):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    from backed_service.publication.model import Actor, Refusal
    from backed_service.publication.router import publication_router
    from backed_service.publication.store import PublicationStore

    identities = {
        "owner": Actor("customer1", "w1", "customer"),
        "executor": Actor("exec1", "w1", "executor"),
        "other": Actor("customer2", "w1", "customer"),
        "other_space": Actor("customer1", "w2", "customer"),
    }
    by_cookie = {
        value[0]: (identities[name], value[1]) for name, value in sessions.items()
    }

    async def resolve_actor(request, *, write):
        session = by_cookie.get(request.cookies.get("local_session"))
        if not session:
            return None
        if write:
            csrf = request.headers.getlist("x-csrf-token")
            if not csrf:
                raise Refusal(400, "BAD_REQUEST", "Отсутствует обязательный заголовок.")
            if (
                request.headers.get("origin")
                not in (None, "http://" + request.headers["host"])
                or len(csrf) != 1
                or not secrets.compare_digest(csrf[0].encode(), session[1].encode())
            ):
                raise Refusal(403, "CSRF_INVALID", "Запись не разрешена.")
        return session[0]

    app.include_router(
        publication_router(PublicationStore(path), resolve_actor), prefix=PREFIX
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        ready.send(sock.getsockname()[1])
        ready.close()
        config = uvicorn.Config(
            app, access_log=False, log_level="error", lifespan="off"
        )
        uvicorn.Server(config).run(sockets=[sock])


class LocalHTTP:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="pasko-be-core-")
        self.path = Path(self.tmp.name) / "publication.sqlite"
        self.sessions = {
            role: (secrets.token_urlsafe(), secrets.token_urlsafe())
            for role in ("owner", "executor", "other", "other_space")
        }
        self.proc = None

    def seed(self):
        # Only the test composition can initialise/seed a new database.
        with closing(sqlite3.connect(self.path)) as db, db:
            schema = Path(__file__).with_name("local_schema.sql")
            db.executescript(schema.read_text())
            db.execute(
                "INSERT INTO publication_source VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ("d1", "p1", "customer1", "w1", 15, "a1", "ready", None),
            )
            for prd, title in [("prd1", "Другой вариант"), ("prd2", BRIEF["title"])]:
                db.execute(
                    "INSERT INTO publication_prd VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        prd,
                        "d1",
                        "a1",
                        json.dumps(dict(BRIEF, title=title)),
                        '<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL"><process id="public"><task id="s1"/></process></definitions>',
                        1,
                    ),
                )

    def start(self):
        ctx = multiprocessing.get_context("spawn")
        read, write = ctx.Pipe(duplex=False)
        self.proc = ctx.Process(target=serve, args=(self.path, self.sessions, write))
        self.proc.start()
        write.close()
        with read:
            if not read.poll(10):
                raise RuntimeError("Test HTTP server did not start")
            self.port = read.recv()

    def stop(self):
        if self.proc is not None:
            self.proc.terminate()
            self.proc.join(5)
            if self.proc.is_alive():
                self.proc.kill()
                self.proc.join()
            self.proc.close()
            self.proc = None

    def call(
        self,
        method,
        path,
        *,
        who="owner",
        key=None,
        body=None,
        raw=None,
        headers=None,
        discard=False,
    ):
        fields = {}
        if who is not None:
            token, csrf = self.sessions[who]
            fields.update({"Cookie": f"local_session={token}", "X-CSRF-Token": csrf})
        if key is not None:
            fields["Idempotency-Key"] = key
        if raw is not None or body is not None:
            fields["Content-Type"] = "application/json"
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=8)) as http:
            http.request(
                method,
                PREFIX + path,
                raw
                if raw is not None
                else json.dumps(body).encode()
                if body is not None
                else None,
                {**fields, **(headers or {})},
            )
            if discard:  # Close the TCP connection without reading any response bytes.
                return
            response = http.getresponse()
            return response.status, json.loads(response.read()), response.headers


@contextmanager
def running():
    test = LocalHTTP()
    try:
        test.seed()
        test.start()
        yield test
    finally:
        test.stop()
        test.tmp.cleanup()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Изолированное HTTP-демо A6 → T2/C2")
    parser.add_argument(
        "--hold", action="store_true", help="оставить стенд до нажатия Enter"
    )
    args = parser.parse_args()
    with running() as app:
        print(f"Тестовый HTTP: http://127.0.0.1:{app.port}{PREFIX}", flush=True)
        status, result, _ = app.call("POST", A6, key="demo-intent", body=INTENT)
        if status != 201:
            raise RuntimeError(f"A6: {status} {result}")
        print("A6", status, json.dumps(result, ensure_ascii=False))
        task = "/tasks/" + result["task_id"]
        for path in (task, "/commands/demo-intent"):
            status, body, _ = app.call("GET", path)
            if status != 200:
                raise RuntimeError(f"{path}: {status} {body}")
            print(
                "T2" if path == task else "C2",
                status,
                json.dumps(body, ensure_ascii=False),
            )
        if args.hold:
            input("Без тестовой сессии карточка закрыта. Enter — остановить стенд.\n")
