from dataclasses import dataclass, field
from pathlib import Path

from langgraph.graph.state import CompiledStateGraph
from langsmith import tracing_context

from .analyst import build_graph
from .memory import Prefix, Source
from .prompt_manager import PROMPTS, load_prompts
from .providers import Metadata, Provider, Request
from .text import is_agent_code, is_visible_text


@dataclass(frozen=True)
class Agent:
    code: str
    external: bool
    graph: CompiledStateGraph
    task: str
    state_version: int = 1


ANALYST = Agent("analyst", True, build_graph(), "analyst.tasks.analyze")


@dataclass(frozen=True)
class Answer:
    text: str = field(repr=False)
    metadata: Metadata


class _CheckedProvider:
    def __init__(self, delegate: Provider, source: Source, prefix: Prefix):
        self.model = delegate.model
        self.delegate = delegate
        self.source = source
        self.prefix = prefix

    def generate(self, request: Request) -> object:
        self.source.recheck(self.prefix)
        return self.delegate.generate(request)


class UnknownAgent(ValueError):
    pass


class Registry:
    def __init__(self, registrations: tuple[Agent, ...] = (ANALYST,), *, root: Path = PROMPTS):
        self.prompts = load_prompts(root)
        self.by_code: dict[str, Agent] = {}
        for agent in registrations:
            if (
                not is_agent_code(agent.code)
                or agent.code in self.by_code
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

    def run_graph(self, agent_id: str, provider: Provider, values: dict[str, object]) -> Answer:
        agent = self.public_agent(agent_id)
        prompt = self.prompts[agent.task]
        metadata = Metadata(agent.code, provider.model, agent.state_version, prompt.versions)
        request = Request(metadata, prompt.system, prompt.bind(values))
        with tracing_context(enabled=False):
            result = agent.graph.invoke({"request": request}, context=provider)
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
        provider = _CheckedProvider(self.provider, source, prefix)
        answer = self.run_graph(agent_id, provider, {"dialogue": [text for _, text in prefix]})
        source.recheck(prefix)
        return answer

    def run(self, agent_id: str, **values: object) -> Answer:
        return self.run_graph(agent_id, self.provider, values)
