from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from langgraph.graph import END, START
from langgraph.graph.state import CompiledStateGraph
from langsmith import tracing_context

from .analyst import State, build_graph
from .memory import Source
from .prompt_manager import PROMPTS, load_prompts
from .providers import Metadata, Provider, Request
from .text import is_agent_code, is_visible_text


@dataclass(frozen=True)
class Agent:
    code: str
    external: bool
    graph: CompiledStateGraph[State, Provider, State, State]
    task: str
    state_version: int = 1


ANALYST = Agent("analyst", True, build_graph(), "analyst.tasks.analyze", state_version=2)
HISTORIAN = Agent("historian", False, build_graph(), "historian.tasks.review")


@dataclass(frozen=True)
class Answer:
    text: str = field(repr=False)
    metadata: Metadata


class _CheckedProvider:
    def __init__(self, delegate: Provider, recheck: Callable[[], None]):
        self.model = delegate.model
        self.delegate = delegate
        self.recheck = recheck

    def generate(self, request: Request) -> object:
        self.recheck()
        return self.delegate.generate(request)


class MigrationFailed(Exception):
    """The stored checkpoint cannot safely continue in the registered graph."""


class UnknownAgent(ValueError):
    pass


class Registry:
    def __init__(
        self, registrations: tuple[Agent, ...] = (ANALYST, HISTORIAN), *, root: Path = PROMPTS
    ):
        self.prompts = load_prompts(root)
        self.by_code: dict[str, Agent] = {}
        for agent in registrations:
            if (
                not is_agent_code(agent.code)
                or agent.code in self.by_code
                or (agent.code == HISTORIAN.code and agent.external)
                or not isinstance(agent.external, bool)
                or not isinstance(agent.graph, CompiledStateGraph)
                or type(agent.state_version) is not int
                or agent.state_version < 1
                or not isinstance(agent.task, str)
            ):
                raise ValueError(f"Invalid agent registration: {agent.code}")
            if agent.task not in self.prompts:
                raise ValueError(f"Invalid registration: missing prompt {agent.task}")
            if not self.prompts[agent.task].required:
                raise ValueError(f"{agent.task}: missing required dialogue")
            self.by_code[agent.code] = agent

    def public_agent(self, agent_id: str) -> Agent:
        agent = self.by_code.get(agent_id) if isinstance(agent_id, str) else None
        if agent is None or not agent.external:
            raise UnknownAgent("UNKNOWN_AGENT")
        return agent

    def run_graph(
        self,
        agent_id: str,
        provider: Provider,
        values: dict[str, object],
        *,
        next_step: str | None = None,
    ) -> Answer:
        return self._invoke(self.public_agent(agent_id), provider, values, next_step)

    def review(
        self, provider: Provider, dialogue: list[str], recheck: Callable[[], None]
    ) -> Answer:
        agent = self.by_code[HISTORIAN.code]
        return self._invoke(
            agent, _CheckedProvider(provider, recheck), {"dialogue": dialogue}, None
        )

    def _invoke(
        self, agent: Agent, provider: Provider, values: dict[str, object], next_step: str | None
    ) -> Answer:
        prompt = self.prompts[agent.task]
        metadata = Metadata(agent.code, provider.model, agent.state_version, prompt.versions)
        request = Request(metadata, prompt.system, prompt.bind(values))
        state: State = {"request": request}
        stop_before = None
        if next_step is not None:
            # This continuation has exactly one remaining node. A changed router
            # must stop *before* a completed node, even if it ignores the cursor.
            state["next_step"] = next_step
            stop_before = [
                name
                for name in agent.graph.get_graph().nodes
                if name not in (START, END, next_step)
            ]
        with tracing_context(enabled=False):
            result = agent.graph.invoke(state, context=provider, interrupt_before=stop_before)
        if next_step is not None and "text" not in result:
            raise MigrationFailed
        return Answer(result["text"], metadata)


class Agents(Registry):
    def __init__(
        self,
        provider: Provider,
        registrations: tuple[Agent, ...] = (ANALYST,),
        *,
        root: Path = PROMPTS,
    ):
        model = getattr(provider, "model", None)
        if not is_visible_text(model) or not callable(getattr(provider, "generate", None)):
            raise ValueError("Invalid provider or model")
        super().__init__(registrations, root=root)
        self.provider = provider

    def run_command(
        self,
        dsn: str,
        /,
        *,
        profile_id: str,
        dialog_id: str,
        message_id: str,
        run_id: str,
        agent_id: str,
    ) -> Answer:
        """The trusted caller supplies the DSN separately from the five command fields."""
        source = Source(dsn, profile_id, dialog_id, message_id, run_id, agent_id)
        prefix = source.read()
        provider = _CheckedProvider(self.provider, lambda: source.recheck(prefix))
        answer = self.run_graph(agent_id, provider, {"dialogue": [text for _, text in prefix]})
        source.recheck(prefix)
        return answer

    def run(self, agent_id: str, **values: object) -> Answer:
        return self.run_graph(agent_id, self.provider, values)
