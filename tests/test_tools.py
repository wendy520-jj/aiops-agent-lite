from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from app import investigation, storage, tasks, tools, worker
from app.monitor import DetectionQuery
from app.schemas import MetricSample


def sample(offset=0, metric="error_rate", value=0.07, service="orders"):
    return MetricSample(
        service=service, metric=metric, value=value,
        observed_at=datetime(2020, 1, 1, 10, 1, tzinfo=UTC) + timedelta(seconds=offset),
    )


@pytest.mark.parametrize("decision", [
    {}, {"action": 1}, {"action": "delete"}, {"action": "related", "service": "payments"},
    {"action": "previous", "metric": "cpu_percent"},
    {"action": "related", "observed_at": "2020-01-01T10:02:00Z"},
    {"action": "related", "evidence": sample(service="payments")},
    {"action": "previous", "steps": []}, {"action": "finish", "result": {}},
])
def test_invalid_plan_rejected_before_lookup(decision, monkeypatch):
    lookup = Mock()
    monkeypatch.setattr(storage, "lookup_sample", lookup)
    graph = investigation.build_graph(lambda state: decision)
    with pytest.raises(ValidationError):
        graph.invoke({"evidence": sample(), "steps": []})
    lookup.assert_not_called()


def test_finish_stops_without_a_lookup(monkeypatch):
    lookup = Mock()
    monkeypatch.setattr(storage, "lookup_sample", lookup)
    graph = investigation.build_graph(lambda state: {"action": "finish"})
    result = graph.invoke({"evidence": sample(), "steps": []})["result"]
    assert result.steps == [] and result.stop_reason == "finished"
    lookup.assert_not_called()


def test_planner_cannot_change_service_or_reset_budget_in_place(monkeypatch):
    def planner(state):
        state["evidence"].service = "payments"
        state["steps"].clear()
        return {"action": "related"}

    lookup = Mock(return_value=None)
    monkeypatch.setattr(storage, "lookup_sample", lookup)
    graph = investigation.build_graph(planner)
    result = graph.invoke({"evidence": sample(), "steps": []})["result"]
    assert result.stop_reason == "budget_exhausted"
    assert [step.remaining for step in result.steps] == [1, 0]
    assert lookup.call_count == 2
    assert all(call.args[0].service == "orders" for call in lookup.call_args_list)


@pytest.mark.parametrize("action", ["finish", "delete"])
def test_only_query_actions_can_execute(action, monkeypatch):
    lookup = Mock()
    monkeypatch.setattr(storage, "lookup_sample", lookup)
    with pytest.raises(ValueError, match="Unknown query"):
        tools.execute(action, sample())
    lookup.assert_not_called()


@pytest.mark.parametrize(("action", "unexpected"), [
    ("related", sample(0, "latency_ms", 420, "payments")),
    ("related", sample(0, "cpu_percent", 80)),
    ("related", sample(-1, "latency_ms", 420)),
    ("related", sample(1, "latency_ms", 420)),
    ("previous", sample(-1, service="payments")),
    ("previous", sample(-1, "latency_ms", 420)),
    ("previous", sample(0)), ("previous", sample(1)),
    ("related", {"value": 420}),
])
def test_wrong_result_is_rejected_instead_of_treated_as_empty(action, unexpected, monkeypatch):
    lookup = Mock(return_value=unexpected)
    monkeypatch.setattr(storage, "lookup_sample", lookup)
    with pytest.raises(tools.ToolResultError):
        tools.execute(action, sample())
    lookup.assert_called_once()


@pytest.mark.parametrize("error", ["ToolResultError", "TimeoutError"])
def test_worker_never_publishes_invalid_or_timed_out_result(error, monkeypatch):
    storage.init_db()
    assert storage.save_samples([sample(-60, value=0.06), sample()])
    storage.detect_pending(DetectionQuery())
    lookup = Mock(return_value=sample(0, "latency_ms", 420, "payments"))
    if error == "TimeoutError":
        lookup.side_effect = TimeoutError("private details")
    monkeypatch.setattr(storage, "lookup_sample", lookup)

    assert worker.run_once() == "failed"
    lookup.assert_called_once_with(sample(), "latency_ms", previous=False)
    task = tasks.get_task(1)
    assert task.status == "failed" and task.error == error
    assert task.investigation is None and task.evidence is None
