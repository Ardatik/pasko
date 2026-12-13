"""Publication inputs and the public projection (UI API 0.2, A5/A6)."""

from dataclasses import dataclass
import re
from typing import Annotated
from uuid import uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    StringConstraints,
    ValidationError,
    field_validator,
)

ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
Identifier = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
]
Text = Annotated[str, StringConstraints(pattern=r"\S")]


@dataclass(frozen=True)
class Actor:
    user_id: str
    workspace_id: str
    role: str


class Refusal(Exception):
    def __init__(self, status, code, message, revision=None):
        super().__init__(code)
        self.status = status
        self.body = {
            "error": {
                "code": code,
                "message": message,
                "request_id": uuid4().hex,
                "issues": [],
                "current_revision": revision,
            }
        }


def key_reused():
    return Refusal(409, "KEY_REUSED", "Ключ уже относится к другой команде.")


class Fields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Selection(Fields):
    proposal_id: Identifier
    prd_id: Identifier
    base_revision: int

    @field_validator("base_revision")
    @classmethod
    def positive_revision(cls, value):
        if value < 1:
            raise ValueError("expected positive revision")
        return value


class Scenario(Fields):
    scenario_id: Identifier
    label: Text
    required: bool


class PublicStep(Fields):
    step_id: Identifier
    title: Text
    description: Text
    input_description: Text
    output_description: Text
    scenarios: list[Scenario]


class PublicBrief(Fields):
    title: Text
    goal: Text
    constraints: list[Text]
    steps: list[PublicStep]

    @classmethod
    def from_reviewed_prd(cls, row):
        # Approval belongs to the immutable A5 edition, never a browser assertion.
        if row["reviewed"] and row["fragment_xml"].strip():
            try:
                return cls.model_validate_json(row["brief"]).model_dump()
            except ValidationError:
                pass  # Do not echo invalid (possibly private) fields.
        raise Refusal(
            422, "PUBLICATION_NOT_SAFE", "Для этой редакции нет безопасной публикации."
        )
