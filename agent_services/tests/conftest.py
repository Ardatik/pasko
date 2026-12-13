import os
import secrets
import shlex
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo


@pytest.fixture(scope="module")
def cluster():
    # Never use an existing cluster, libpq service or inherited host address.
    with pytest.MonkeyPatch.context() as env, TemporaryDirectory(prefix="p") as root:
        env.setenv("LC_ALL", "C")  # Keep PostgreSQL startup locale-independent on macOS.
        for name in list(os.environ):
            if name.startswith("PG"):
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
                for role in ("backend", "ai", "ai_owner"):
                    password = secrets.token_hex(24)
                    admin.execute(
                        sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                            sql.Identifier(role), sql.Literal(password)
                        )
                    )
                    roles[role] = make_conninfo(dsn, user=role, password=password)
                admin.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
                admin.execute("GRANT USAGE, CREATE ON SCHEMA public TO backend, ai_owner")
                admin.execute("GRANT USAGE ON SCHEMA public TO ai")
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
