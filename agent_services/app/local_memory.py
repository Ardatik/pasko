"""Per-agent work history and local summaries; never a graph checkpoint."""

import json
import re
from contextlib import closing
from dataclasses import dataclass, field
from typing import Literal

import psycopg

from .memory import Prefix, Source
from .text import ID_PATTERN, is_agent_code, is_visible_text

# Select whole lines, never rewrite an assertion or drop a negation inside it.
# Offsets into the immutable input / checked result are the evidence, not chat copies.
_FOCUS = re.compile(
    r"срок|предл[ао]|соглас|утвер|подтвер|одобр|решени|дедлайн|перен[ео]|отмен|"
    r"отказ|отклон|не реш[её]н|нереш[её]н|вопрос|уточни|возраж|принят|"
    r"понедель|вторник|сред[ауые]|четверг|пятниц|суббот|воскресен|"
    r"^\s*(?:да|не|нет|нельзя)\b|\d[./-]\d|\?",
    re.IGNORECASE,
)


def evidence(question: str, answer: str) -> tuple[list[int], list[int]]:
    def selected(text: str) -> list[int]:
        return [i for i, line in enumerate(text.split("\n")) if _FOCUS.search(line)]

    return selected(question), selected(answer)


@dataclass(frozen=True)
class SummaryWorker:
    """One explicitly scheduled tick. Never invoked by the HTTP or answer worker."""

    dsn: str = field(repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.dsn, str) or not self.dsn.strip():
            raise ValueError("Missing AI database configuration")

    def run_once(self, profile_id: str, dialog_id: str, agent_id: str) -> str:
        scope = (profile_id, dialog_id, agent_id)
        if not is_agent_code(agent_id) or not all(
            isinstance(key, str) and re.fullmatch(ID_PATTERN, key) for key in scope[:2]
        ):
            raise ValueError("Invalid memory scope")
        with closing(psycopg.connect(self.dsn, autocommit=True)) as db:
            outcome = "unchanged"
            # One bounded rebase: a shorter snapshot might have won the same revision.
            for _ in range(2):
                head = db.execute(
                    """
                    SELECT revision,covered_runs FROM public.ai_local_summaries
                    WHERE (profile_id,dialog_id,agent_id)=(%s,%s,%s)
                    ORDER BY revision DESC LIMIT 1
                """,
                    scope,
                ).fetchone()
                target = db.execute(
                    """
                    SELECT max(reply_position),array_agg(run_id ORDER BY reply_position)
                    FROM public.ai_visible_events WHERE (profile_id,dialog_id,agent_id)=(%s,%s,%s)
                    HAVING count(*)>0
                """,
                    scope,
                ).fetchone()
                if head and (not target or not set(head[1]).issubset(target[1])):
                    return "inaccessible"
                if target is None or (head and head[1] == target[1]):
                    return outcome
                outcome = self._publish(db, scope, head[0] if head else None, *target)
                if outcome == "published":
                    break
            return outcome

    def _publish(
        self,
        db: psycopg.Connection,
        scope: tuple[str, str, str],
        previous: int | None,
        through: int,
        runs: list[str],
    ) -> str:
        with db.transaction():
            db.execute("SET LOCAL synchronous_commit = on")
            inserted = db.execute(
                """
                INSERT INTO public.ai_local_summaries
                (profile_id,dialog_id,agent_id,revision,previous,through_position,covered_runs)
                VALUES (%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (profile_id,dialog_id,agent_id,revision) DO NOTHING
            """,
                (*scope, (previous or 0) + 1, previous, through, runs),
            )
            return "published" if inserted.rowcount else "stale"


def dialogue(source: Source, prefix: Prefix) -> list[str]:
    """Use only confirmed pairs strictly before the request. Retain the full
    original prefix for the worker's revocation, checkpoint and result checks.
    """
    if len(prefix) == 1:
        return [text for _, text in prefix]
    scope = (source.profile_id, source.dialog_id, source.agent_id)
    before = dict(prefix[:-1])
    with psycopg.connect(source.dsn) as db:
        db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        db.read_only = True
        events = db.execute(
            """
            SELECT run_id,input_id,reply_id,reply_position
            FROM public.ai_visible_events
            WHERE (profile_id,dialog_id,agent_id)=(%s,%s,%s)
              AND input_id=ANY(%s::text[]) AND reply_id=ANY(%s::text[])
            ORDER BY reply_position
        """,
            (*scope, list(before), list(before)),
        ).fetchall()
        if not events:
            return [text for _, text in prefix]
        visible = {run: (question, answer) for run, question, answer, _ in events}
        result = []
        covered = set()
        # Stop reading older (potentially large) revisions at the first valid one.
        with db.cursor(name="local_summary") as rows:
            rows.itersize = 1
            rows.execute(
                """
                SELECT revision,covered_runs,facts,review_pending FROM public.ai_local_summaries
                WHERE (profile_id,dialog_id,agent_id)=(%s,%s,%s)
                  AND through_position<=%s AND covered_runs <@ %s::text[]
                ORDER BY revision DESC
            """,
                (*scope, events[-1][3], list(visible)),
            )
            for number, runs, facts, local in rows:
                if not facts:
                    continue
                if local:
                    valid = grounded(facts, set(runs), visible, before)
                else:
                    valid = _review_visible(db, scope, number - 1, runs, facts, before)
                if valid:
                    result.append(f"Сводка #{number}: " + json.dumps(facts, ensure_ascii=False))
                    covered.update(runs)
                    break
    labels = {}
    for run, (question, answer) in visible.items():
        labels[question] = (run, "вопрос")
        labels[answer] = (run, "ответ")
    for key, text in prefix:
        if key not in labels:
            result.append(text)
        else:
            run, role = labels[key]
            if run not in covered:
                result.append(f"Событие {run}, {role} [{key}]: {text}")
    return result


def _review_visible(db, scope, base, runs, facts, before) -> bool:
    # A correction may depend on another agent's later turn, even when it
    # doesn't cite it. Require the WHOLE reviewed slice in the original prefix.
    receipt = db.execute(
        """SELECT source_runs FROM public.ai_summary_reviews
           WHERE (profile_id,dialog_id,agent_id,revision)=(%s,%s,%s,%s)
             AND outcome='corrected'""",
        (*scope, base),
    ).fetchone()
    if not receipt or not set(runs).issubset(receipt[0]):
        return False
    pairs = db.execute(
        """SELECT run_id,input_id,reply_id FROM public.ai_visible_events
           WHERE (profile_id,dialog_id)=(%s,%s) AND run_id=ANY(%s::text[])""",
        (*scope[:2], receipt[0]),
    ).fetchall()
    visible = {run: (q, a) for run, q, a in pairs if q in before and a in before}
    return set(receipt[0]) == visible.keys() and grounded(
        facts, set(receipt[0]), visible, before, mode="correction"
    )


KINDS = {"decision", "proposal", "denial", "conflict", "question"}


def grounded(
    facts: list,
    runs: set[str],
    visible: dict[str, tuple[str, str]],
    before: dict[str, str],
    *,
    mode: Literal["quote", "review_input", "correction"] = "quote",
) -> bool:
    # Only the historian can inspect a misquoted claim with valid references.
    # Its own paraphrases have a separate schema. A link does not prove meaning.
    correction = mode == "correction"
    fields = {"text", "sources", "kinds"} if correction else {"text", "sources"}
    if not isinstance(facts, list) or not facts:
        return False
    for fact in facts:
        if not isinstance(fact, dict) or fact.keys() != fields or not is_visible_text(fact["text"]):
            return False
        if correction:
            kinds = fact["kinds"]
            if (
                not isinstance(kinds, list)
                or not kinds
                or not all(isinstance(k, str) and k in KINDS for k in kinds)
            ):
                return False
        if not isinstance(fact["sources"], list) or not fact["sources"]:
            return False
        for ref in fact["sources"]:
            match ref:
                case [str(run), str(key), int(line)] if not isinstance(line, bool):
                    if run not in runs or key not in visible.get(run, ()) or key not in before:
                        return False
                    lines = before[key].split("\n")
                    if not 0 <= line < len(lines) or (
                        mode == "quote" and lines[line] != fact["text"]
                    ):
                        return False
                case _:
                    return False
    return True
