from datetime import UTC, datetime
from typing import Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)


class MetricSample(BaseModel):
    """一个服务在某一时刻的一项观测。错误率用比例，CPU 和内存用百分数。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    service: str = Field(min_length=1, max_length=50, examples=["orders"])
    metric: Literal[
        "error_rate", "cpu_percent", "memory_percent", "latency_ms", "db_connections"
    ] = Field(examples=["error_rate"])
    value: float = Field(ge=0, strict=True, allow_inf_nan=False, examples=[0.07])
    observed_at: datetime = Field(examples=["2026-12-17T10:00:00+08:00"])

    @field_validator("observed_at", mode="before")
    @classmethod
    def normalize_time(cls, value: object) -> datetime:
        # Reject ambiguous Unix seconds/milliseconds before Pydantic converts them.
        if isinstance(value, str):
            try:
                value = datetime.fromisoformat(value)
            except ValueError as exc:
                raise ValueError("observed_at must be an ISO 8601 timestamp") from exc
        if not isinstance(value, datetime) or value.utcoffset() is None:
            raise ValueError("observed_at must include a time zone")
        try:
            return value.astimezone(UTC)
        except OverflowError as exc:
            raise ValueError("observed_at is out of range in UTC") from exc

    @model_validator(mode="after")
    def check_metric_range(self) -> Self:
        if self.metric == "error_rate" and self.value > 1:
            raise ValueError("error_rate must be a ratio from 0 to 1 (7% = 0.07)")
        if self.metric in ("cpu_percent", "memory_percent") and self.value > 100:
            raise ValueError(f"{self.metric} must be a percentage from 0 to 100")
        if self.metric == "db_connections" and not self.value.is_integer():
            raise ValueError("db_connections must be a whole number")
        return self
