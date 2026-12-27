"""实验规划器。程序先查相关指标，模型只决定要不要再查前一次读数。"""

import json
from collections.abc import Callable

from app.investigation import State
from app.tools import Decision

INSTRUCTIONS = """为值班人员调查这次告警。alert 是确认样本，related 是同一时刻的相关指标查询，
sample 为 null 表示未找到。还可查一次。权衡补充证据的价值与查询开销。
previous 查告警指标的前一次读数，可用来比较变化。finish 用现有观测结束调查。
只输出 JSON 对象，唯一字段 action，值只能是 previous 或 finish。"""


def hybrid_plan(state: State, *, ask: Callable[[list[dict]], str]) -> dict:
    steps = state["steps"]
    if not steps:
        return {"action": "related"}
    if len(steps) != 1 or steps[0].action != "related" or not steps[0].remaining:
        return {"action": "finish"}

    context = {
        "alert": state["evidence"].model_dump(mode="json"),
        "related": steps[0].model_dump(mode="json"),
    }
    answer = ask([
        {"role": "system", "content": INSTRUCTIONS},
        {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
    ])
    decision = Decision.model_validate_json(answer)
    if decision.action == "related":
        raise ValueError("Related query already completed")
    return decision.model_dump()
