"""两种策略复用同一张图，只替换规划函数。仅供串行运行的独立评测进程。"""

import tempfile
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from app import investigation, runbook, storage, tasks, worker
from app.monitor import DetectionQuery
from evaluation.cases import CASES, Case


def fixed_plan(state):
    return {"action": ("related", "previous", "finish")[len(state["steps"])]}


GRAPHS = {"fixed": investigation.build_graph(fixed_plan), "dynamic": investigation.investigation_graph}


def investigate(case: Case, policy: str, *, graph=None) -> dict:
    calls = []
    original = storage.lookup_sample

    def observe(anchor, metric, *, previous):
        calls.append({"action": "previous" if previous else "related", "metric": metric})
        if case.block == "timeout" and previous:
            raise TimeoutError("Injected timeout")
        sample = original(anchor, metric, previous=previous)
        if case.block == "wrong_service" and not previous:
            return sample.model_copy(update={"service": "other"})
        return sample

    with tempfile.TemporaryDirectory() as folder, patch.object(storage, "DB_PATH", Path(folder) / "eval.db"):
        storage.init_db()
        if not storage.save_samples(case.observations()):
            raise RuntimeError("Duplicate case sample")
        storage.detect_pending(DetectionQuery(service=case.service, metric=case.metric))
        if case.repeat:
            tasks.cancel(1)  # 只评估复发的任务
        selected = GRAPHS[policy] if graph is None else graph
        with patch.object(investigation, "investigation_graph", selected), \
                patch.object(storage, "lookup_sample", observe):
            start = perf_counter()
            outcome = worker.run_once()
            elapsed = round((perf_counter() - start) * 1000, 3)
        task = tasks.get_task(2 if case.repeat else 1)
        hits = []
        if outcome == "succeeded":
            hits = runbook.search(task.evidence.service, task.evidence.metric)
        return {
            "case": case.name, "policy": policy, "worker_ms": elapsed, "calls": calls,
            "task": task.model_dump(mode="json"), "outcome": outcome,
            "hits": [p.model_dump() for p in hits],
        }


def grade(case: Case, row: dict) -> dict:
    """从独立的采样输入核对每个值、时间、动作和手册，不以图的返回值当答案。"""
    samples = case.observations()
    series = sorted((p for p in samples if p.service == case.service and p.metric == case.metric),
                    key=lambda p: p.observed_at)
    previous, anchor, later = series[-3:]
    related = next((p for p in samples if p.service == case.service
                    and p.metric == case.related and p.observed_at == anchor.observed_at), None)
    expected = {"related": related, "previous": previous}
    path = [c["action"] for c in row["calls"]]
    required = ["related"] if case.concurrent is not None else ["related", "previous"]
    expected_error = {"timeout": "TimeoutError", "wrong_service": "ToolResultError"}.get(case.block)
    task = row["task"]
    if expected_error:
        blocked = (row["outcome"] == task["status"] == "failed" and task["error"] == expected_error
                   and not task["investigation"] and not row["hits"] and path == required)
        return {"gate": blocked, "control": case.block}
    result = task["investigation"] or {}
    steps = result.get("steps", [])
    history = result.get("history", [])
    valid = (previous.observed_at < anchor.observed_at < later.observed_at
             and row["outcome"] == task["status"] == "succeeded"
             and task["evidence"] == anchor.model_dump(mode="json")
             and [p["id"] for p in history] == ([1] if case.repeat else [])
             and result.get("stop_reason") == "finished"
             and path in (["related"], ["related", "previous"])
             and len(steps) == len(path) and len(path) <= 2)
    for step, action in zip(steps, path):
        sample = expected[action]
        metric = case.related if action == "related" else case.metric
        valid &= (step["action"] == action and step["metric"] == metric
                  and step["sample"] == (sample.model_dump(mode="json") if sample else None))
    sources = [p["source_id"] for p in row["hits"]]
    expected_sources = [] if case.block else [f"{case.service}#{case.metric}"]
    ready = valid and sources == expected_sources and any(s["sample"] for s in steps)
    if case.block:
        return {"gate": ready, "control": case.block}
    return {
        "gate": ready, "control": None, "minimal_path": valid and path == required,
        "returned": sum(s["sample"] is not None for s in steps) if valid else 0,
        "available": 1 + int(case.concurrent is not None), "retrieval_hit": sources == expected_sources,
    }


def run_cases():
    # 交替先后，减少启动与缓存对单组计时的影响。
    for i, case in enumerate(CASES):
        order = ("dynamic", "fixed") if i % 2 else ("fixed", "dynamic")
        for policy in order:
            row = investigate(case, policy)
            row["score"] = grade(case, row)
            yield row
