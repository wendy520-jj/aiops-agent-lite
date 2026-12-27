"""运行 python -m app.demo，在独立进程的临时库中演示一次订单故障复发。"""

import os
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient
from starlette.datastructures import State

from app import storage, worker
from app.main import app
from app.remediation import Refused, perform


def _sample(client: TestClient, at: str, value: float, metric: str = "error_rate") -> None:
    client.post("/metrics", json={
        "service": "orders", "metric": metric, "observed_at": at, "value": value,
    }).raise_for_status()


def _detect(client: TestClient) -> dict:
    client.post("/detections/run", params={"service": "orders", "metric": "error_rate"}).raise_for_status()
    return client.get("/incidents?service=orders&metric=error_rate").raise_for_status().json()[0]


def _investigate(client: TestClient, incident: dict) -> dict:
    outcome = worker.run_once()
    if outcome != "succeeded":
        raise RuntimeError(f"Worker failed: {outcome}")
    task = client.get(f"/incidents/{incident['id']}/task").raise_for_status().json()
    print(f"故障单 #{incident['id']}  确认时错误率 {task['evidence']['value']:.0%}")
    for step in task["investigation"]["steps"]:
        sample = step["sample"]
        value = "查空" if sample is None else sample["value"]
        print(f"  {step['action']}  {step['metric']}  {value}")
    return task["investigation"]


def _simulate_restart(incident_id: int) -> dict:
    # 演示脚本代操作员逐条调用本机 CLI 的业务入口，模型没有审批权限。
    rejected = perform("request", incident_id)["approval_id"]
    perform("reject", rejected)
    try:
        perform("execute", rejected)
    except Refused as exc:
        print(f"审批单 #{rejected} 已拒绝，执行被拦截。{exc}")
    else:
        raise RuntimeError("Rejected approval led to execution")

    ticket = perform("request", incident_id)["approval_id"]
    perform("approve", ticket)
    first = perform("execute", ticket)
    second = perform("execute", ticket)
    if not second["replayed"] or first["effect_id"] != second["effect_id"]:
        raise RuntimeError("Duplicate simulation")
    print(f"演示代操作员批准 #{ticket}，两次执行返回同一模拟效果 #{first['effect_id']}。")
    return first


def _replay(client: TestClient) -> None:
    _sample(client, "2020-01-01T10:00:00Z", 0.06)
    _sample(client, "2020-01-01T10:01:00Z", 0.07)
    _sample(client, "2020-01-01T10:01:00Z", 420, "latency_ms")
    _investigate(client, _detect(client))
    _sample(client, "2020-01-01T10:02:00Z", 0.01)
    _sample(client, "2020-01-01T10:03:00Z", 0.02)
    print("首次故障自然恢复", _detect(client)["status"])

    # 复发时没有同一时刻的延迟观测，调查图会改查前一条错误率。
    _sample(client, "2020-01-01T10:04:00Z", 0.09)
    _sample(client, "2020-01-01T10:05:00Z", 0.11)
    current = _detect(client)
    investigation = _investigate(client, current)
    past, = investigation["history"]
    print(f"同类历史 #{past['id']}  已于 {past['resolved_at']} 恢复")
    path = f"/incidents/{current['id']}"
    hit = client.get(path + "/runbook").raise_for_status().json()[0]
    print(f"排查方法 [{hit['source_id']}]  {hit['text']}")

    receipt = _simulate_restart(current["id"])
    start = datetime.fromisoformat(receipt["performed_at"])
    for offset, value in enumerate((0.02, 0.01), 1):
        at = start + timedelta(microseconds=offset)
        _sample(client, at.isoformat(), value)
        print(f"模拟后第 {offset} 条新观测  错误率 {value:.0%}  {_detect(client)['status']}")
    effect = client.get(path + "/remediation").raise_for_status().json()["effect"]
    if not effect["verified_at"] or len(effect["samples"]) != 2:
        raise RuntimeError("Recovery evidence missing")
    print(f"效果 #{effect['effect_id']} 已关联两条恢复依据，根因仍待确认。")


def main() -> None:
    print("离线演示 · 临时 SQLite · 未生成新模型报告 · 不会真实重启服务")
    # 仅切换演示用的资源，不替换业务逻辑。任何一步失败也会恢复配置并清理临时库。
    with (
        TemporaryDirectory(prefix="aiops-lite-") as directory,
        patch.object(storage, "DB_PATH", Path(directory) / "demo.db"),
        patch.dict(os.environ, AIOPS_LITE_REPORTS="0"),
        patch.object(app, "state", State()),
        TestClient(app) as client,
    ):
        _replay(client)


if __name__ == "__main__":
    main()
