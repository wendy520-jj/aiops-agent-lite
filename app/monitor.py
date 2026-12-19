"""手动生成一次观测，按实际错误率判断异常。这里不读写数据库。"""

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas import MetricSample

RULE_ID = "error_rate_high_v1"
HIGH = 0.05
LOW = 0.03
REQUIRED = 2


class ServiceQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    service: str = Field(default="orders", min_length=1, max_length=50)


class SimulationQuery(ServiceQuery):
    scenario: Literal[
        "normal", "orders_error_rate", "database_connections", "downstream_timeout"
    ] = "normal"


class DetectionQuery(ServiceQuery):
    limit: int = Field(default=100, ge=1, le=500)


class Detection(MetricSample):
    rule_id: str = RULE_ID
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

    return [
        MetricSample(service=query.service, metric=name, value=value, observed_at=now)
        for name, value in values.items()
    ]


def evaluate(sample: MetricSample, abnormal: bool, streak: int) -> Detection:
    """正常时只数连续高值，异常时只数连续低值。切换状态后重新计数。"""
    if sample.metric != "error_rate":
        raise ValueError("Only error_rate is supported")

    if abnormal:
        matches = sample.value < LOW
    else:
        matches = sample.value > HIGH
    streak = streak + 1 if matches else 0
    transition = "none"
    if streak == REQUIRED:
        abnormal = not abnormal
        streak = 0
        transition = "confirmed_abnormal" if abnormal else "confirmed_recovery"

    return Detection(
        **sample.model_dump(), abnormal=abnormal, streak=streak, transition=transition
    )
