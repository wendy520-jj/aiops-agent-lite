from datetime import UTC, datetime
from typing import Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)


def parse_utc(value: object, field: str) -> datetime:
    """采样时间和查询边界使用相同的规则，避免混淆秒和毫秒。"""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"{field} must be an ISO 8601 timestamp") from exc
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError(f"{field} must include a time zone")
    try:
        return value.astimezone(UTC)
    except OverflowError as exc:
        raise ValueError(f"{field} is out of range in UTC") from exc


MetricName = Literal[
    "error_rate", "cpu_percent", "memory_percent", "latency_ms", "db_connections"
]


class MetricSeries(BaseModel):
    """同一个服务的同一种指标构成一条时间序列。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    service: str = Field(min_length=1, max_length=50, examples=["orders"])
    metric: MetricName = Field(examples=["error_rate"])


class MetricSample(MetricSeries):
    """一个服务在某一时刻的一项观测。错误率用比例，CPU 和内存用百分数。"""

    value: float = Field(ge=0, strict=True, allow_inf_nan=False, examples=[0.07])
    observed_at: datetime = Field(examples=["2026-12-17T10:00:00+08:00"])

    @field_validator("observed_at", mode="before")
    @classmethod
    def normalize_time(cls, value: object) -> datetime:
        return parse_utc(value, "observed_at")

    @model_validator(mode="after")
    def check_metric_range(self) -> Self:
        if self.metric == "error_rate" and self.value > 1:
            raise ValueError("error_rate must be a ratio from 0 to 1 (7% = 0.07)")
        if self.metric in ("cpu_percent", "memory_percent") and self.value > 100:
            raise ValueError(f"{self.metric} must be a percentage from 0 to 100")
        if self.metric == "db_connections" and not self.value.is_integer():
            raise ValueError("db_connections must be a whole number")
        return self


class MetricQuery(MetricSeries):
    """按采集时间从早到晚返回样本，包含 start，不包含 end。"""

    start: datetime | None = None
    end: datetime | None = None
    limit: int = Field(default=100, ge=1, le=500)

    @field_validator("start", "end", mode="before")
    @classmethod
    def normalize_bound(cls, value: object) -> datetime | None:
        return None if value is None else parse_utc(value, "query time")

    @model_validator(mode="after")
    def check_window(self) -> Self:
        if self.start is not None and self.end is not None and self.start >= self.end:
            raise ValueError("start must be earlier than end")
        return self


class QueryStep(BaseModel):
    action: Literal["related", "previous"]
    metric: MetricName
    sample: MetricSample | None  # 查询成功但没有数据时为 None。
    remaining: int = Field(ge=0)


class PastIncident(BaseModel):
    """只保留可回查的历史事实，排除模型草稿和自由文本。"""

    id: int
    opened_at: datetime
    resolved_at: datetime


class Investigation(BaseModel):
    steps: list[QueryStep]
    stop_reason: Literal["finished", "budget_exhausted"]
    history: list[PastIncident] = Field(default_factory=list, max_length=3)
