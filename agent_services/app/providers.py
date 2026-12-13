from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class Metadata:
    agent_id: str
    model: str
    state_version: int
    prompts: tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class Request:
    metadata: Metadata
    system: str = field(repr=False)
    dialogue: tuple[str, ...] = field(repr=False)


class Provider(Protocol):
    model: str

    def generate(self, request: Request) -> object: ...


class FakeProvider:
    model = "fake-local"

    def __init__(self, response: object):
        self.response = response
        self.calls: list[Request] = []

    def generate(self, request: Request) -> object:
        self.calls.append(request)
        if isinstance(self.response, Exception):
            raise RuntimeError("PROVIDER_UNAVAILABLE")
        return self.response
