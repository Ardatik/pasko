import os
import secrets
import shlex
import socket
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo

from app.api import create_app


@pytest.fixture(scope="module")
def cluster():
    # Never use an existing cluster, libpq service or inherited host address.
    with pytest.MonkeyPatch.context() as env, TemporaryDirectory(prefix="p") as root:
        env.setenv("LC_ALL", "C")  # Keep PostgreSQL startup locale-independent on macOS.
        for name in list(os.environ):
            if name.startswith(("PG", "AI_WORKER_", "AI_PROVIDER_")) or name in {
                "AI_LEASE_SECONDS",
                "AI_TEST_REPLY",
            }:
                env.delenv(name)
        root = str(Path(root).resolve())
        if "," in root or len(os.fsencode(root + "/.s.PGSQL.5432")) >= 104:
            pytest.fail("Set TMPDIR to a short local directory without commas")
        data = Path(root) / "data"
        admin_password = secrets.token_hex(24)
        pwfile = Path(root) / "pwfile"
        pwfile.write_text(admin_password, encoding="ascii")
        subprocess.run(
            [
                "initdb",
                "-D",
                data,
                "-U",
                "postgres",
                "--no-locale",
                "-E",
                "UTF8",
                "--auth-local=scram-sha-256",
                "--auth-host=reject",
                "--pwfile",
                pwfile,
                "--no-sync",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        pwfile.unlink()
        ctl = ["pg_ctl", "-D", data, "-w"]
        options = shlex.join(["-c", "listen_addresses=", "-k", root, "-p", "5432"])
        log = Path(root) / "server.log"
        try:
            subprocess.run([*ctl, "-l", log, "-o", options, "start"], check=True)
        except subprocess.CalledProcessError:
            if log.exists():
                print(log.read_text(encoding="utf-8"))
            raise
        try:
            dsn = make_conninfo(host=root, port=5432, dbname="postgres", connect_timeout=3)
            roles = {}
            with psycopg.connect(dsn, user="postgres", password=admin_password) as admin:
                assert admin.execute("SHOW data_directory").fetchone() == (str(data.resolve()),)
                assert admin.execute("SHOW listen_addresses").fetchone() == ("",)
                for role in ("backend", "ai", "ai_owner", "ai_worker"):
                    password = secrets.token_hex(24)
                    admin.execute(
                        sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                            sql.Identifier(role), sql.Literal(password)
                        )
                    )
                    roles[role] = make_conninfo(dsn, user=role, password=password)
                admin.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
                admin.execute("GRANT USAGE, CREATE ON SCHEMA public TO backend, ai_owner")
                admin.execute("GRANT USAGE ON SCHEMA public TO ai, ai_worker")
            with psycopg.connect(roles["backend"]) as owner:
                owner.execute(Path(__file__).with_name("backend.sql").read_text(encoding="utf-8"))
            yield roles
        finally:
            subprocess.run([*ctl, "-m", "fast", "stop"], check=True)


@pytest.fixture
def ai_dsn(cluster):
    return cluster["ai"]


@pytest.fixture
def backend(cluster):
    with psycopg.connect(cluster["backend"], autocommit=True) as db:
        db.execute("TRUNCATE messages, dialogs")
        db.execute("""
            INSERT INTO dialogs (profile_id, dialog_id) VALUES
                ('p-17', 'd-42'), ('P-17', 'd-42'), ('p-17', 'D-42');
            INSERT INTO messages
                (profile_id, dialog_id, message_id, position, role, content, agent_id, run_id)
            VALUES
                ('p-17', 'd-42', 'm-109', 3, 'assistant', 'Позже', 'analyst', 'r-9001'),
                ('P-17', 'd-42', 'm-108', 1, 'user', 'Чужой профиль', 'analyst', 'r-other'),
                ('p-17', 'D-42', 'm-108', 1, 'user', 'Чужой диалог', 'analyst', 'r-next'),
                ('p-17', 'd-42', 'm-108', 2, 'user',
                 'Какие сроки утверждены?', 'analyst', 'r-9001'),
                ('p-17', 'd-42', 'm-107', 1, 'assistant', 'Предложена пятница', NULL, NULL)
        """)
        yield db


@pytest.fixture(scope="module")
def schema(cluster):
    with psycopg.connect(cluster["ai_owner"]) as db:
        for name in (
            "001_ai_runs.sql",
            "002_ai_worker.sql",
            "003_ai_state_migration.sql",
            "004_ai_local_memory.sql",
            "005_ai_historian.sql",
        ):
            db.execute((Path(__file__).parents[1] / "sql" / name).read_text(encoding="utf-8"))


@pytest.fixture
def owner(schema, cluster, backend):
    with psycopg.connect(cluster["ai_owner"], autocommit=True) as db:
        db.execute(
            "TRUNCATE public.ai_summary_reviews, public.ai_local_summaries, "
            "public.ai_agent_events, public.ai_runs"
        )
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


@pytest.fixture
def worker_dsn(cluster):
    return cluster["ai_worker"]


@pytest.fixture
def loopback(ai_dsn, token):
    @contextmanager
    def start(**extra):
        # Listen before passing the socket to the child: no free-port race or startup sleep.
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
                env={**os.environ, "AI_DATABASE_URL": ai_dsn, "AI_SERVICE_TOKEN": token, **extra},
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            try:
                yield port
            finally:
                server.terminate()
                output, _ = server.communicate(timeout=10)
                assert token not in output and ai_dsn not in output
                assert not any(value in output for value in extra.values())

    return start
