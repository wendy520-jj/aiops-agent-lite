"""围绕确认样本做只读调查。当前由本地规则决定下一步。"""

from copy import deepcopy
from typing import Literal, NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph

from app import tools
from app.schemas import Investigation, MetricSample, QueryStep

TOOL_BUDGET = 2


class State(TypedDict):
    evidence: MetricSample
    steps: list[QueryStep]
    action: NotRequired[tools.Action]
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
    action = state["action"]
    metric, sample = tools.execute(action, state["evidence"])
    step = QueryStep(
        action=action, metric=metric, sample=sample,
        remaining=TOOL_BUDGET - len(state["steps"]) - 1,
    )
    return {"steps": [*state["steps"], step]}


def finish(state: State) -> dict:
    reason = "finished" if state["action"] == "finish" else "budget_exhausted"
    return {"result": Investigation(steps=state["steps"], stop_reason=reason)}


def build_graph(planner=plan):
    def checked_plan(state: State) -> dict:
        # 规划器读取副本。只有通过校验的动作能写回图状态。
        proposal = planner(deepcopy(state))
        decision = tools.Decision.model_validate(proposal)
        return {"action": decision.action}

    graph = StateGraph(State)
    graph.add_node("plan", checked_plan)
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
