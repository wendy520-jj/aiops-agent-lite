"""围绕确认样本做只读调查。当前由本地规则决定下一步。"""

from typing import Literal, NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph

from app import storage
from app.monitor import MAX_GAP
from app.schemas import Investigation, MetricName, MetricSample, QueryStep

TOOL_BUDGET = 2
RELATED: dict[MetricName, MetricName] = {
    "error_rate": "latency_ms",
    "latency_ms": "error_rate",
    "cpu_percent": "memory_percent",
    "memory_percent": "cpu_percent",
    "db_connections": "latency_ms",
}


class State(TypedDict):
    evidence: MetricSample
    steps: list[QueryStep]
    action: NotRequired[Literal["related", "previous", "finish"]]
    result: NotRequired[Investigation]


def plan(state: State) -> dict:
    """先找同一时刻的相关指标。查空时再看故障指标的前一次观测。"""
    steps = state["steps"]
    if not steps:
        return {"action": "related"}
    if steps[-1].action == "related" and steps[-1].sample is None:
        return {"action": "previous"}
    return {"action": "finish"}


def route(state: State) -> Literal["query", "finish"]:
    if state["action"] == "finish" or len(state["steps"]) >= TOOL_BUDGET:
        return "finish"
    return "query"


def query(state: State) -> dict:
    anchor = state["evidence"]
    action = state["action"]
    if action == "related":
        metric = RELATED[anchor.metric]
    elif action == "previous":
        metric = anchor.metric
    else:
        raise ValueError("Unknown query")

    sample = storage.lookup_sample(anchor, metric, previous=action == "previous")
    if sample is not None and anchor.observed_at - sample.observed_at > MAX_GAP:
        sample = None
    step = QueryStep(
        action=action, metric=metric, sample=sample,
        remaining=TOOL_BUDGET - len(state["steps"]) - 1,
    )
    return {"steps": [*state["steps"], step]}


def finish(state: State) -> dict:
    reason = "finished" if state["action"] == "finish" else "budget_exhausted"
    return {"result": Investigation(steps=state["steps"], stop_reason=reason)}


def build_graph(planner=plan):
    graph = StateGraph(State)
    graph.add_node("plan", planner)
    graph.add_node("query", query)
    graph.add_node("finish", finish)
    graph.add_edge(START, "plan")
    graph.add_conditional_edges("plan", route)
    graph.add_edge("query", "plan")
    graph.add_edge("finish", END)
    return graph.compile()


investigation_graph = build_graph()


def investigate(evidence: MetricSample) -> Investigation:
    state = investigation_graph.invoke({"evidence": evidence, "steps": []})
    return state["result"]
