"""One internal background review, independent of subject runs and delivery."""

import json
import re
from contextlib import closing
from dataclasses import dataclass, field

import psycopg
from psycopg.rows import class_row
from psycopg.types.json import Jsonb

from .analyst import InvalidAgentResult
from .local_memory import grounded
from .providers import FakeProvider, ProviderUnavailable
from .registry import Registry
from .text import ID_PATTERN


@dataclass(frozen=True, repr=False)
class Head:
    agent_id: str
    revision: int
    through_position: int
    covered_runs: list[str]
    facts: list
    attempts: int = field(compare=False)
    due: bool = field(compare=False)


def _heads(db, pair):
    with db.cursor(row_factory=class_row(Head)) as rows:
        return rows.execute(
            """SELECT agent_id,revision,through_position,covered_runs,facts,attempts,due
               FROM public.ai_review_heads WHERE (profile_id,dialog_id)=(%s,%s)
               ORDER BY agent_id""",
            pair,
        ).fetchall()


class Inaccessible(Exception):
    pass


class Stale(Exception):
    pass


@dataclass(frozen=True, repr=False)
class ReviewSlice:
    dialogue: list[str]
    pairs: dict[str, tuple[str, str]]
    texts: dict[str, str]

    @classmethod
    def read(cls, db, pair, heads):
        # All participants' permissions and messages must come from one snapshot.
        rows = db.execute(
            """SELECT agent_id,run_id,input_id,question,reply_id,answer,reply_position
               FROM public.ai_visible_events
               WHERE (profile_id,dialog_id)=(%s,%s) AND run_id=ANY(%s::text[])
               ORDER BY reply_position""",
            (*pair, [run for h in heads for run in h.covered_runs]),
        ).fetchall()
        dialogue, visible, texts = [], {}, {}
        by_agent = {h.agent_id: [] for h in heads}
        for agent, run, q, question, a, answer, position in rows:
            if agent not in by_agent:
                raise Inaccessible
            visible[run] = (q, a)
            texts[q], texts[a] = question, answer
            by_agent[agent].append(
                dict(run_id=run, user=[q, question], assistant=[a, answer], reply_position=position)
            )
        for head in heads:
            events = by_agent[head.agent_id]
            if [event["run_id"] for event in events] != head.covered_runs or events[-1][
                "reply_position"
            ] != head.through_position:
                raise Inaccessible
            if head.facts and not grounded(
                head.facts, set(head.covered_runs), visible, texts, mode="review_input"
            ):
                raise Inaccessible
            dialogue.append(
                json.dumps(
                    dict(
                        agent=head.agent_id,
                        revision=head.revision,
                        target=head.due,
                        facts=head.facts,
                        events=events,
                    ),
                    ensure_ascii=False,
                )
            )
        return cls(dialogue, visible, texts)

    def parse(self, text, targets):
        reviews = json.loads(text)
        if not isinstance(reviews, list) or len(reviews) != len(targets):
            raise InvalidAgentResult
        for facts in reviews:
            if facts is not None and not grounded(
                facts, set(self.pairs), self.pairs, self.texts, mode="correction"
            ):
                raise InvalidAgentResult
        return reviews


@dataclass(frozen=True, repr=False)
class Historian:
    dsn: str
    provider: FakeProvider
    registry: Registry = field(default_factory=Registry)

    def __post_init__(self):
        if not isinstance(self.dsn, str) or not self.dsn.strip():
            raise ValueError("Missing AI database configuration")
        if not isinstance(self.provider, FakeProvider):
            raise ValueError("Only the test provider is enabled")

    def run_pending(self) -> list[str]:
        """Consume durable events on a test background tick, not in the HTTP path."""
        with psycopg.connect(self.dsn) as db:
            pairs = db.execute(
                """SELECT DISTINCT profile_id,dialog_id FROM public.ai_review_heads
                   WHERE due ORDER BY profile_id,dialog_id"""
            ).fetchall()
        results = []
        for pair in pairs:
            outcome = self.run_once(*pair)
            results.append(outcome)
            if outcome == "failed":
                # No sleeping or infinite loop. Even after restart the DB caps calls.
                retry = self.run_once(*pair)
                if retry != "idle":
                    results.append(retry)
        return results

    def run_once(self, profile_id: str, dialog_id: str) -> str:
        pair = (profile_id, dialog_id)
        if not all(isinstance(k, str) and re.fullmatch(ID_PATTERN, k) for k in pair):
            raise ValueError("Invalid review scope")
        # Session lock only between historians. No transaction or row lock spans
        # generation. Closing the connection also releases a crashed worker's lock.
        with closing(psycopg.connect(self.dsn, autocommit=True)) as db:
            if not db.execute(
                "SELECT pg_try_advisory_lock(hashtextextended(%s,0))",
                (f"historian:{profile_id}:{dialog_id}",),
            ).fetchone()[0]:
                return "busy"
            heads = _heads(db, pair)
            targets = [h for h in heads if h.due]
            if not targets:
                return "idle"
            self._reserve(db, pair, heads, targets)
            return self._review(db, pair, heads, targets)

    @staticmethod
    def _reserve(db, pair, heads, targets):
        # Commit the attempt before dispatch, including all comparison inputs.
        bases = Jsonb({h.agent_id: h.revision for h in heads})
        runs = sorted(run for h in heads for run in h.covered_runs)
        with db.transaction():
            db.execute("SET LOCAL synchronous_commit = on")
            for h in targets:
                db.execute(
                    """INSERT INTO public.ai_summary_reviews
                       (profile_id,dialog_id,agent_id,revision,attempt,bases,source_runs)
                       VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                    (*pair, h.agent_id, h.revision, h.attempts + 1, bases, runs),
                )

    def _review(self, db, pair, heads, targets):
        try:
            snapshot = self._read(db, pair, heads)

            def recheck() -> None:
                if self._read(db, pair, heads) != snapshot:
                    raise Inaccessible

            result = self.registry.review(self.provider, snapshot.dialogue, recheck)
            reviews = snapshot.parse(result.text, targets)
            with db.transaction():
                db.execute("SET LOCAL synchronous_commit = on")
                recheck()
                for h, facts in zip(targets, reviews, strict=True):
                    if facts is not None:
                        db.execute(
                            """INSERT INTO public.ai_corrections
                               (profile_id,dialog_id,agent_id,previous,facts,review_pending)
                               VALUES (%s,%s,%s,%s,%s,false)""",
                            (*pair, h.agent_id, h.revision, Jsonb(facts)),
                        )
                    self._record(db, pair, h, "corrected" if facts else "checked")
                # A blocked INSERT may have waited while access was revoked.
                recheck()
            return "corrected" if any(reviews) else "checked"
        except (Stale, psycopg.errors.UniqueViolation):
            failure = "stale"
        except (Inaccessible, psycopg.errors.CheckViolation):
            failure = "inaccessible"
        except (ProviderUnavailable, TimeoutError):
            failure = "failed"
        except (InvalidAgentResult, json.JSONDecodeError, RecursionError):
            failure = "invalid"
        with db.transaction():
            for h in targets:
                self._record(db, pair, h, failure)
        return failure

    @staticmethod
    def _read(db, pair, heads):
        if _heads(db, pair) != heads:
            raise Stale
        return ReviewSlice.read(db, pair, heads)

    @staticmethod
    def _record(db, pair, head, outcome):
        saved = db.execute(
            """UPDATE public.ai_summary_reviews SET outcome=%s
               WHERE (profile_id,dialog_id,agent_id,revision,attempt)=(%s,%s,%s,%s,%s)
                 AND outcome='started'""",
            (outcome, *pair, head.agent_id, head.revision, head.attempts + 1),
        )
        if not saved.rowcount:
            raise Stale
