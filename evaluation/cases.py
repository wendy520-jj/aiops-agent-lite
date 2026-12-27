"""固定实验输入。预期关联指标独立于 app.tools 的映射，场景信息不进模型请求。"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.schemas import MetricSample


@dataclass(frozen=True)
class Case:
    name: str
    metric: str
    previous: float
    current: float
    related: str
    concurrent: float | None
    service: str = "orders"
    gap: int = 60
    repeat: bool = False
    block: str = ""  # 负对照：缺手册、工具超时、错误服务

    def observations(self) -> list[MetricSample]:
        at = datetime(2026, 1, 1, 10, 5, tzinfo=UTC)

        def point(metric, value, offset, service=self.service):
            return MetricSample(service=service, metric=metric, value=value,
                                observed_at=at + timedelta(seconds=offset))

        samples = []
        if self.repeat:
            # 提前自然恢复一次，检验历史与当前观测的边界。
            for i, value in enumerate((self.previous, self.current, 0, 0)):
                samples.append(point(self.metric, value, -900 + 60 * i))
        samples += [
            point(self.metric, self.previous, -self.gap),
            point(self.metric, self.current, 0),
            point(self.related, 1, -1),              # 同服务错时刻
            point(self.related, 0.2, 0, "other"),   # 同时刻错服务
            point(self.metric, 0, 5),                # 延迟领取时已出现一个低值
        ]
        if self.concurrent is not None:
            samples.append(point(self.related, self.concurrent, 0))
        return samples


CASES = (
    Case("E01", "error_rate", .08, .17, "latency_ms", 950),
    Case("E02", "error_rate", .11, .09, "latency_ms", 85, repeat=True),
    Case("E03", "error_rate", .09, .09, "latency_ms", None, service="billing"),
    Case("E04", "error_rate", .07, .12, "latency_ms", None, gap=300),
    Case("L01", "latency_ms", 660, 1200, "error_rate", .14),
    Case("L02", "latency_ms", 870, 680, "error_rate", 0),
    Case("L03", "latency_ms", 610, 610, "error_rate", None, repeat=True),
    Case("L04", "latency_ms", 750, 570, "error_rate", None, gap=300),
    Case("C01", "cpu_percent", 88, 96, "memory_percent", 93, repeat=True),
    Case("C02", "cpu_percent", 94, 89, "memory_percent", 51),
    Case("C03", "cpu_percent", 87, 87, "memory_percent", None),
    Case("C04", "cpu_percent", 86, 99, "memory_percent", None, gap=300),
    Case("M01", "memory_percent", 91, 99, "cpu_percent", 95),
    Case("M02", "memory_percent", 98, 92, "cpu_percent", 38),
    Case("M03", "memory_percent", 95, 95, "cpu_percent", None, repeat=True),
    Case("M04", "memory_percent", 92, 98, "cpu_percent", None, gap=300),
    Case("D01", "db_connections", 85, 110, "latency_ms", 850),
    Case("D02", "db_connections", 98, 82, "latency_ms", 115, repeat=True),
    Case("D03", "db_connections", 92, 92, "latency_ms", None),
    Case("D04", "db_connections", 88, 103, "latency_ms", None, gap=300),
    Case("N01", "cpu_percent", 86, 92, "memory_percent", 70, service="billing", block="no_book"),
    Case("N02", "latency_ms", 650, 900, "error_rate", None, service="shipping", block="no_book"),
    Case("F01", "error_rate", .06, .15, "latency_ms", 620, block="wrong_service"),
    Case("F02", "memory_percent", 93, 96, "cpu_percent", None, block="timeout"),
)
