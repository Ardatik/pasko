"""One scheduler tick of a synthetic Backend. No AI imports or access to AI storage."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from random import uniform
from uuid import uuid4

import httpx
import psycopg
from psycopg.rows import dict_row

URL = "/api/v1/runs"
POLL = timedelta(seconds=2)
BACKOFF = (2, 4, 8, 16, 30)


def retry_at(now, failure, retry_after=None):
    if failure >= len(BACKOFF):
        return None  # The pending intent survives for explicit deferred reconciliation.
    due = now + timedelta(seconds=BACKOFF[failure] + uniform(0, 0.25))
    if not retry_after:
        return due
    try:
        if retry_after.isdecimal():
            minimum = now + timedelta(seconds=int(retry_after))
        else:
            minimum = parsedate_to_datetime(retry_after)
        return max(due, minimum)
    except (TypeError, ValueError, OverflowError):
        return due


def parse_reply(body, status, run_id, *, post):
    """Consume only v1 fields. A proxy error or unrelated run is not a delivery receipt."""
    if not isinstance(body, dict):
        raise ValueError("Expected an object")
    error = body.get("error")
    if status >= 400:
        state = "rejected"
    else:
        state = body.get("status")
        if status != 200 and not (post and status == 202 and state == "queued"):
            raise ValueError("Unexpected HTTP status")
        if body.get("run_id") != run_id or "result" not in body or "error" not in body:
            raise ValueError("Missing fields or unrelated run")
        result = body["result"]
        if state in ("queued", "running") and result is None and error is None:
            return "poll", None
        if state == "succeeded" and isinstance(result, dict) and error is None:
            text = result.get("text")
            if isinstance(text, str) and text.strip() and "\x00" not in text:
                return "succeeded", text
        if state != "failed" or result is not None:
            raise ValueError("Invalid run state")
    if (
        not isinstance(error, dict)
        or not isinstance(error.get("code"), str)
        or not error["code"]
        or not isinstance(error.get("message"), str)
    ):
        raise ValueError("Incomplete error")
    return state, error["code"]


def _append(db, command, content, role, message_id):
    # The caller locks the dialog for position allocation, never during HTTP.
    db.execute(
        """
        INSERT INTO messages(profile_id,dialog_id,message_id,position,role,content,agent_id,run_id)
        SELECT %(profile_id)s::text, %(dialog_id)s::text, %(id)s, coalesce(max(position),0)+1,
               %(role)s, %(text)s, %(agent_id)s, %(run_id)s
        FROM messages WHERE profile_id=%(profile_id)s AND dialog_id=%(dialog_id)s
        ON CONFLICT (run_id) WHERE role='assistant' DO NOTHING
    """,
        command | {"text": content, "role": role, "id": message_id},
    )


def save(db, command: dict, content: str, now: datetime):
    with db.transaction():
        if not db.execute(
            """
            SELECT 1 FROM dialogs WHERE profile_id=%(profile_id)s AND dialog_id=%(dialog_id)s
            AND ai_allowed FOR UPDATE
        """,
            command,
        ).fetchone():
            raise PermissionError("Dialog unavailable")
        _append(db, command, content, "user", command["message_id"])
        db.execute(
            "INSERT INTO deliveries(run_id,next_at) VALUES (%s,%s)", (command["run_id"], now)
        )


def _accessible(db, command):
    return (
        db.execute(
            """
        SELECT 1 FROM dialogs d JOIN messages m USING(profile_id,dialog_id)
        WHERE m.profile_id=%(profile_id)s AND m.dialog_id=%(dialog_id)s
          AND m.message_id=%(message_id)s AND m.input_run=%(run_id)s AND m.agent_id=%(agent_id)s
          AND d.ai_allowed AND m.ai_allowed AND NOT m.hidden AND NOT m.deleted
        FOR UPDATE OF d,m
    """,
            command,
        ).fetchone()
        is not None
    )


def _publish(db, command, text):
    if not _accessible(db, command):
        return "blocked"
    _append(db, command, text, "assistant", uuid4().hex)
    stored, visible = db.execute(
        """
        SELECT content, ai_allowed AND NOT hidden AND NOT deleted FROM messages
        WHERE run_id=%s AND role='assistant' FOR UPDATE
    """,
        (command["run_id"],),
    ).fetchone()
    if stored != text:
        return "conflict"
    return "delivered" if visible else "blocked"


@dataclass
class DeliveryClient:
    db: psycopg.Connection
    http: httpx.Client

    def tick(self, now: datetime) -> str | None:
        """One due command, one HTTP request. Recreate this object after a restart."""
        with self.db.transaction():
            with self.db.cursor(row_factory=dict_row) as cur:
                command = cur.execute(
                    """
                    SELECT m.profile_id,m.dialog_id,m.message_id,m.agent_id,m.run_id,d.phase
                    FROM deliveries d JOIN messages m ON m.input_run=d.run_id
                    WHERE d.next_at <= %s ORDER BY d.next_at, d.run_id
                    LIMIT 1 FOR UPDATE OF d SKIP LOCKED
                """,
                    (now,),
                ).fetchone()
            if not command:
                return None
            post = command.pop("phase") == "send"
            run_id = command["run_id"]
            if post and not _accessible(self.db, command):
                self._mark(run_id, "blocked")
                return "blocked"
            # Commit uncertainty BEFORE sending. A crash here must lead to GET, not POST.
            claim = self.db.execute(
                """
                UPDATE deliveries SET phase=CASE WHEN phase='send' THEN 'unknown' ELSE phase END,
                    revision=revision+1 WHERE run_id=%s RETURNING revision
            """,
                (run_id,),
            ).fetchone()
            if claim is None:
                raise RuntimeError("Intent disappeared")
            (revision,) = claim

        try:
            if post:
                response = self.http.post(URL, json=command)
            else:
                scope = {k: command[k] for k in ("profile_id", "dialog_id")}
                response = self.http.get(f"{URL}/{run_id}", params=scope)
        except httpx.RequestError:
            response = None

        with self.db.transaction():
            # A late response cannot overwrite the decision of a restarted client.
            current = self.db.execute(
                """
                SELECT phase,replayed,failures FROM deliveries
                WHERE run_id=%s AND revision=%s FOR UPDATE
            """,
                (run_id, revision),
            ).fetchone()
            if not current:
                return "stale"
            previous, replayed, failures = current
            if response is None:
                return self._retry(run_id, now, failures, "TRANSPORT")
            status = response.status_code
            if status == 429 or status >= 500:
                return self._retry(
                    run_id, now, failures, f"HTTP_{status}", response.headers.get("Retry-After")
                )
            try:
                outcome, value = parse_reply(response.json(), status, run_id, post=post)
            except ValueError:
                return self._retry(run_id, now, failures, "BAD_RESPONSE")
            if status == 404 and value == "NOT_FOUND":
                # Only a missing acknowledgement can justify a single checked replay.
                if (
                    not post
                    and previous == "unknown"
                    and not replayed
                    and _accessible(self.db, command)
                ):
                    self.db.execute(
                        """
                        UPDATE deliveries SET phase='send',replayed=true,next_at=%s WHERE run_id=%s
                    """,
                        (now, run_id),
                    )
                    return "send"
                self._mark(run_id, "blocked")
                return "blocked"
            if outcome in ("failed", "rejected"):
                self._mark(run_id, outcome, diagnostic=value)
            elif outcome == "poll":
                self._mark(run_id, outcome, now + POLL)
            else:
                outcome = _publish(self.db, command, value)
                self._mark(run_id, outcome)
            return outcome

    def _mark(self, run_id, phase, next_at=None, diagnostic=None):
        self.db.execute(
            """
            UPDATE deliveries SET phase=%s,next_at=%s,diagnostic=%s,failures=0 WHERE run_id=%s
        """,
            (phase, next_at, diagnostic, run_id),
        )

    def _retry(self, run_id, now, failures, diagnostic, retry_after=None):
        due = retry_at(now, failures, retry_after)
        self.db.execute(
            """
            UPDATE deliveries SET next_at=%s, failures=failures+1,diagnostic=%s WHERE run_id=%s
        """,
            (due, diagnostic, run_id),
        )
        return "retry" if due else "deferred"

    def resume_deferred(self, now):
        with self.db.transaction():
            return self.db.execute(
                """
                UPDATE deliveries SET failures=0, next_at=%s
                WHERE phase IN ('unknown','poll') AND next_at IS NULL AND failures>0
            """,
                (now,),
            ).rowcount
