import re
from dataclasses import dataclass, field
from pathlib import Path

from langgraph.graph.state import CompiledStateGraph
from langsmith import tracing_context

from .analyst import build_graph
from .prompt_manager import PROMPTS, load_prompts
from .providers import Metadata, Provider, Request
from .text import is_visible_text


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


class Agents:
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
        self.prompts = load_prompts(root)
        self.provider = provider
        self.by_code: dict[str, Agent] = {}
        for agent in registrations:
            if (
                not isinstance(agent.code, str)
                or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", agent.code)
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

    def run(self, agent_id: str, **values: object) -> Answer:
        agent = self.by_code.get(agent_id) if isinstance(agent_id, str) else None
        if agent is None or not agent.external:
            raise ValueError("UNKNOWN_AGENT")
        prompt = self.prompts[agent.task]
        metadata = Metadata(agent.code, self.provider.model, agent.state_version, prompt.versions)
        request = Request(metadata, prompt.system, prompt.bind(values))
        with tracing_context(enabled=False):
            result = agent.graph.invoke({"request": request}, context=self.provider)
        return Answer(result["text"], metadata)
