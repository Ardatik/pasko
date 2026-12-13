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


class ProviderUnavailable(RuntimeError):
    """Transient failure, safe to retry within the run's dispatch budget."""


class AsyncProvider(Protocol):
    model: str

    async def agenerate(self, request: Request) -> object: ...


class FakeProvider:
    model = "fake-local"

    def __init__(self, response: object, *, record_calls: bool = True):
        self.response = response
        self.record_calls = record_calls
        self.calls: list[Request] = []

    def generate(self, request: Request) -> object:
        if self.record_calls:
            self.calls.append(request)
        if isinstance(self.response, Exception):
            raise ProviderUnavailable("PROVIDER_UNAVAILABLE")
        return self.response

    async def agenerate(self, request: Request) -> object:
        return self.generate(request)
