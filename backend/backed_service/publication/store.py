"""Local SQLite adapter. Never creates a database or installs a schema."""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from threading import Lock
from uuid import uuid4

from .model import PublicBrief, Refusal, key_reused


def not_found():
    return Refusal(404, "NOT_FOUND", "Объект не найден.")


class PublicationStore:
    def __init__(self, path: Path):
        self.uri = path.resolve().as_uri() + "?mode=rw"
        self.active = {}  # Only in-flight visibility; never the deduplication ledger.
        self.lock = Lock()

    @contextmanager
    def receiving(self, scope, diagnosis_id, intent):
        with self.lock:
            if scope in self.active:
                if self.active[scope] != (diagnosis_id, intent):
                    raise key_reused()
                raise Refusal(409, "COMMAND_PENDING", "Команда ещё обрабатывается.")
            self.active[scope] = (diagnosis_id, intent)
        try:
            yield
        finally:
            with self.lock:
                del self.active[scope]

    @contextmanager
    def connection(self, write=False):
        with closing(sqlite3.connect(self.uri, uri=True, timeout=3)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db

    @staticmethod
    def source(db, actor, diagnosis_id):
        if actor.role != "customer":
            raise Refusal(403, "FORBIDDEN", "Публикация доступна только Заказчику.")
        row = db.execute(
            """SELECT * FROM publication_source WHERE diagnosis_id=?
                            AND owner_id=? AND workspace_id=?""",
            (diagnosis_id, actor.user_id, actor.workspace_id),
        ).fetchone()
        if not row:
            raise not_found()
        return row

    def publish(self, actor, diagnosis_id, key, selection):
        scope = (actor.user_id, actor.workspace_id, key)
        # Fixed method and canonical route; query is disallowed at the boundary.
        intent = json.dumps(
            ["POST", f"/diagnoses/{diagnosis_id}/publication", selection.model_dump()],
            sort_keys=True,
        )
        with self.connection() as db:
            self.source(
                db, actor, diagnosis_id
            )  # No pending receipt before authorization.
            previous = self.replay(db, scope, intent)
            if previous:
                return previous
        with (
            self.receiving(scope, diagnosis_id, intent),
            self.connection(write=True) as db,
        ):
            source = self.source(db, actor, diagnosis_id)
            previous = self.replay(db, scope, intent)  # Recheck under the writer lock.
            if previous:
                return previous
            try:
                status, body = self.create(db, source, selection)
            except Refusal as rejection:  # Business preconditions, before any mutation.
                status, body = rejection.status, rejection.body
            db.execute(
                """INSERT INTO publication_receipt
                (user_id,workspace_id,command_key,diagnosis_id,intent,http_status,body)
                VALUES (?,?,?,?,?,?,?)""",
                (*scope, diagnosis_id, intent, status, json.dumps(body)),
            )
            return status, body

    @staticmethod
    def replay(db, scope, intent):
        saved = db.execute(
            """SELECT intent,http_status,body FROM publication_receipt
                WHERE user_id=? AND workspace_id=? AND command_key=?""",
            scope,
        ).fetchone()
        if saved is not None:
            if intent != saved["intent"]:
                raise key_reused()
            return saved["http_status"], json.loads(saved["body"])
        return None

    def receipt(self, actor, key):
        with self.lock:
            pending = self.active.get((actor.user_id, actor.workspace_id, key))
        with self.connection() as db:
            row = db.execute(
                """SELECT r.http_status,r.body FROM publication_receipt r
                JOIN publication_source s USING (diagnosis_id)
                WHERE r.user_id=? AND r.workspace_id=? AND r.command_key=?
                  AND s.owner_id=r.user_id AND s.workspace_id=r.workspace_id""",
                (actor.user_id, actor.workspace_id, key),
            ).fetchone()
            if row is None and pending:
                try:
                    self.source(db, actor, pending[0])
                except Refusal:
                    pass  # Hidden source and unknown key are indistinguishable in C2.
                else:
                    return 200, dict(state="processing", http_status=None, body=None)
            if not row or actor.role != "customer":
                raise Refusal(404, "COMMAND_UNKNOWN", "Доступная квитанция не найдена.")
            return 200, dict(
                state="committed" if row["http_status"] < 400 else "rejected",
                http_status=row["http_status"],
                body=json.loads(row["body"]),
            )

    @staticmethod
    def create(db, source, selection):
        if source["selected_prd_id"] is not None:
            raise Refusal(409, "ALREADY_PUBLISHED", "Задача уже опубликована.")
        if selection.base_revision != source["revision"]:
            raise Refusal(
                409,
                "REVISION_CONFLICT",
                "Версия процесса изменилась.",
                source["revision"],
            )
        if source["stage"] != "ready":
            raise Refusal(409, "INVALID_STATE", "Выбор PRD сейчас недоступен.")
        prd = db.execute(
            """SELECT * FROM publication_prd
                            WHERE prd_id=? AND diagnosis_id=? AND proposal_id=?""",
            (selection.prd_id, source["diagnosis_id"], selection.proposal_id),
        ).fetchone()
        if not prd or selection.proposal_id != source["proposal_id"]:
            raise Refusal(409, "PRD_STALE", "Список согласованных PRD изменился.")
        brief = PublicBrief.from_reviewed_prd(prd)
        task = uuid4().hex
        now = (
            datetime.now(timezone.utc)
            .isoformat(timespec="seconds")
            .replace("+00:00", "Z")
        )
        db.execute(
            """INSERT INTO published_task
            (task_id, diagnosis_id, prd_id, brief, fragment_xml, published_at,
             task_revision, state, samples_status, sandbox_status)
            VALUES (?,?,?,?,?,?,1,'open','requested','waiting_samples')""",
            (
                task,
                source["diagnosis_id"],
                prd["prd_id"],
                json.dumps(brief),
                prd["fragment_xml"],
                now,
            ),
        )
        db.execute(
            """UPDATE publication_source SET revision=revision+1,
                   stage='published', selected_prd_id=? WHERE diagnosis_id=?""",
            (prd["prd_id"], source["diagnosis_id"]),
        )
        db.execute(
            "INSERT INTO sandbox_registration (task_id, delivered_at) VALUES (?,NULL)",
            (task,),
        )
        return 201, dict(
            process_id=source["process_id"],
            revision=source["revision"] + 1,
            selected_prd_id=prd["prd_id"],
            task_id=task,
            publication_status="published",
            samples_status="requested",
            sandbox_status="waiting_samples",
        )

    def card(self, actor, task_id):
        with self.connection() as db:
            t = db.execute(
                """SELECT t.*, s.owner_id FROM published_task t
                              JOIN publication_source s USING (diagnosis_id)
                              WHERE t.task_id=? AND s.workspace_id=?""",
                (task_id, actor.workspace_id),
            ).fetchone()
            if not t or not (
                actor.role == "executor"
                or (actor.role == "customer" and actor.user_id == t["owner_id"])
            ):
                raise not_found()
            owner = actor.role == "customer"
            brief = json.loads(t["brief"])
            actions = ["view_fragment", "view_rating"]
            if owner:
                actions += ["view_samples", "view_costs", "view_selection_history"]
                if t["state"] == "open":
                    actions.append("edit_listing")  # No participation in the A6 slice.
            elif t["state"] == "open":
                actions.append("join")
            return 200, dict(
                task_id=task_id,
                task_revision=t["task_revision"],
                state=t["state"],
                title=brief["title"],
                summary=brief["goal"],
                published_at=t["published_at"],
                sandbox_status=t["sandbox_status"],
                brief=brief,
                participation_id=None,
                participation_status=None if owner else "none",
                actions=actions,
                notice=None,
            )
