import re
from dataclasses import dataclass, field

import psycopg
from psycopg import IsolationLevel

from .text import ID_PATTERN, is_agent_code

Prefix = tuple[tuple[str, str], ...]  # ordered (message_id, content)


class SourceError(ValueError):
    pass


@dataclass(frozen=True)
class Source:
    dsn: str = field(repr=False)
    profile_id: str
    dialog_id: str
    message_id: str
    run_id: str
    agent_id: str

    def __post_init__(self):
        if not isinstance(self.dsn, str) or not self.dsn.strip():
            raise ValueError("Missing AI database configuration")
        ids = (self.profile_id, self.dialog_id, self.message_id, self.run_id)
        if not is_agent_code(self.agent_id) or not all(
            isinstance(key, str) and re.fullmatch(ID_PATTERN, key) for key in ids
        ):
            raise ValueError("INVALID_REQUEST")

    def check_input(self, db: psycopg.Connection, context_ids: list[str] | None = None) -> None:
        """Check the input and any sources used by a saved answer, without loading text."""
        position = self._input_position(db)
        if context_ids is not None:
            (count,) = db.execute(
                """SELECT count(*) FROM public.v_ai_messages_v1
                   WHERE profile_id = %s AND dialog_id = %s AND position <= %s
                     AND message_id = ANY(%s::text[])""",
                (self.profile_id, self.dialog_id, position, context_ids),
            ).fetchone()
            if count != len(context_ids):
                raise SourceError("NOT_FOUND")

    def _input_position(self, db: psycopg.Connection) -> int:
        source = db.execute(
            """SELECT position, role, run_id, agent_id FROM public.v_ai_messages_v1
               WHERE profile_id = %s AND dialog_id = %s AND message_id = %s""",
            (self.profile_id, self.dialog_id, self.message_id),
        ).fetchone()
        if source is None:
            raise SourceError("NOT_FOUND")
        position, role, run_id, agent_id = source
        if (role, run_id, agent_id) != ("user", self.run_id, self.agent_id):
            raise SourceError("SOURCE_MISMATCH")
        return position

    def read(self) -> Prefix:
        with psycopg.connect(self.dsn) as db:
            # Both queries see the same committed prefix even during a Backend update.
            db.isolation_level = IsolationLevel.REPEATABLE_READ
            db.read_only = True
            return self._prefix(db)

    def _prefix(self, db: psycopg.Connection) -> Prefix:
        position = self._input_position(db)
        rows = db.execute(
            """SELECT message_id, content FROM public.v_ai_messages_v1
               WHERE profile_id = %s AND dialog_id = %s AND position <= %s
               ORDER BY position""",
            (self.profile_id, self.dialog_id, position),
        ).fetchall()
        return tuple(rows)

    def check_prefix(self, db: psycopg.Connection, prefix: Prefix) -> None:
        if self._prefix(db) != prefix:
            raise SourceError("NOT_FOUND")

    def recheck(self, prefix: Prefix) -> None:
        # Revoking an earlier message also invalidates the prepared request/answer.
        if self.read() != prefix:
            raise SourceError("NOT_FOUND")
