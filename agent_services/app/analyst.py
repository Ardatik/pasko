from typing import NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from .providers import Provider, Request
from .text import is_visible_text


class InvalidAgentResult(ValueError):
    pass


class State(TypedDict):
    request: Request
    next_step: NotRequired[str]
    text: NotRequired[str]


def analyze(state: State, runtime: Runtime[Provider]) -> dict[str, str]:
    text = runtime.context.generate(state["request"])
    if not is_visible_text(text):
        raise InvalidAgentResult("INVALID_AGENT_RESULT")
    return {"text": text}


def build_graph():
    graph = StateGraph(State, context_schema=Provider)
    graph.add_node("analyze", analyze)
    graph.add_edge(START, "analyze")
    graph.add_edge("analyze", END)
    return graph.compile()
