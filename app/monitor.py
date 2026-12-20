"""手动生成一次观测，按各指标的实际数值判断异常。这里不读写数据库。"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas import MetricName, MetricSample

REQUIRED = 2
MAX_GAP = timedelta(minutes=5)


@dataclass(frozen=True)
class Rule:
    rule_id: str
    high: float
    low: float


# 演示阈值使用各指标的原始单位。保留旧错误率规则 ID 以接续已有进度。
RULES: dict[MetricName, Rule] = {
    "error_rate": Rule("error_rate_high_v1", 0.05, 0.03),
    "cpu_percent": Rule("cpu_percent_high_v1", 85, 70),
    "memory_percent": Rule("memory_percent_high_v1", 90, 75),
    "latency_ms": Rule("latency_ms_high_v1", 500, 300),
    "db_connections": Rule("db_connections_high_v1", 80, 60),
}


class ServiceQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    service: str = Field(default="orders", min_length=1, max_length=50)


class SimulationQuery(ServiceQuery):
    scenario: Literal[
        "normal", "orders_error_rate", "database_connections", "downstream_timeout",
        "cpu_pressure", "memory_pressure",
    ] = "normal"


class DetectionQuery(ServiceQuery):
    metric: Literal[MetricName, "all"] = Field(
        default="error_rate", description="指定单项或 all。limit 限制本次返回的总条数。"
    )
    limit: int = Field(default=100, ge=1, le=500)


class Detection(MetricSample):
    rule_id: str
    abnormal: bool
    streak: int
    transition: Literal["none", "confirmed_abnormal", "confirmed_recovery"]


def simulate(query: SimulationQuery) -> list[MetricSample]:
    """固定取值便于复现。五项指标共用一次采集时间，不携带场景名。"""
    now = datetime.now(UTC)
    values = {
        "cpu_percent": 35,
        "memory_percent": 58,
        "latency_ms": 90,
        "error_rate": 0.01,
        "db_connections": 24,
    }
    if query.scenario == "orders_error_rate":
        values.update(error_rate=0.35, latency_ms=420)
    elif query.scenario == "database_connections":
        values.update(db_connections=92, latency_ms=260)
    elif query.scenario == "downstream_timeout":
        values.update(error_rate=0.18, latency_ms=1500)
    elif query.scenario == "cpu_pressure":
        values.update(cpu_percent=95)
    elif query.scenario == "memory_pressure":
        values.update(memory_percent=96)

    return [
        MetricSample(service=query.service, metric=name, value=value, observed_at=now)
        for name, value in values.items()
    ]


def evaluate(
    sample: MetricSample, abnormal: bool, streak: int, previous_at: datetime | None = None
) -> Detection:
    """正常时只数连续高值，异常时只数连续低值。切换状态后重新计数。"""
    rule = RULES[sample.metric]
    # 断采只中断连续计数，不自动确认异常或恢复。
    if previous_at is not None and sample.observed_at - previous_at > MAX_GAP:
        streak = 0

    if abnormal:
        matches = sample.value < rule.low
    else:
        matches = sample.value > rule.high
    streak = streak + 1 if matches else 0
    transition = "none"
    if streak == REQUIRED:
        abnormal = not abnormal
        streak = 0
        transition = "confirmed_abnormal" if abnormal else "confirmed_recovery"

    return Detection(
        **sample.model_dump(),
        rule_id=rule.rule_id,
        abnormal=abnormal,
        streak=streak,
        transition=transition,
    )
