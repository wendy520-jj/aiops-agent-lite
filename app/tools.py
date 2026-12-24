"""调查只允许两种只读查询，查询范围由确认样本决定。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict

from app import storage
from app.monitor import MAX_GAP
from app.schemas import MetricName, MetricSample

Action = Literal["related", "previous", "finish"]
RELATED: dict[MetricName, MetricName] = {
    "error_rate": "latency_ms",
    "latency_ms": "error_rate",
    "cpu_percent": "memory_percent",
    "memory_percent": "cpu_percent",
    "db_connections": "latency_ms",
}


class Decision(BaseModel):
    """规划器只能选动作。finish 由图处理，不执行查询。"""

    model_config = ConfigDict(extra="forbid")
    action: Action


class ToolResultError(ValueError):
    """查询返回了不属于本次调查的观测。"""


def execute(action: str, anchor: MetricSample) -> tuple[MetricName, MetricSample | None]:
    """先限定查询范围，再复查返回的观测。查空和过旧都没有可用样本。"""
    if action == "related":
        metric = RELATED[anchor.metric]
    elif action == "previous":
        metric = anchor.metric
    else:
        raise ValueError("Unknown query")

    sample = storage.lookup_sample(anchor, metric, previous=action == "previous")
    if sample is None:
        return metric, None
    if not isinstance(sample, MetricSample):
        raise ToolResultError("Expected a metric sample")
    if sample.service != anchor.service or sample.metric != metric:
        raise ToolResultError("Unexpected service or metric")

    if action == "related":
        if sample.observed_at != anchor.observed_at:
            raise ToolResultError("Expected a sample at the confirmation time")
    else:
        if sample.observed_at >= anchor.observed_at:
            raise ToolResultError("Expected an earlier sample")
        if anchor.observed_at - sample.observed_at > MAX_GAP:
            return metric, None
    return metric, sample
