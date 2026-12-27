import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import investigation, storage, tasks, worker
from app.main import app
from app.monitor import DetectionQuery
from app.schemas import MetricSample


def point(second, value, metric="error_rate", service="orders"):
    return MetricSample(
        service=service, metric=metric, value=value,
        observed_at=datetime(2020, 1, 1, tzinfo=UTC) + timedelta(seconds=second),
    )


@pytest.fixture
def queued():
    storage.init_db()
    assert storage.save_samples([point(0, 0.06), point(60, 0.07), point(120, 0.09)])
    storage.detect_pending(DetectionQuery())
    return 1


def test_same_time_sample_ends_search_and_survives_restart(queued):
    latency = point(60, 420, "latency_ms")
    assert storage.save_sample(latency)
    assert worker.run_once() == "succeeded"
    with TestClient(app) as client:
        task = client.get(f"/incidents/{queued}/task").json()
        assert task["evidence"] == point(60, 0.07).model_dump(mode="json")
        assert task["investigation"] == {
            "steps": [{
                "action": "related", "metric": "latency_ms",
                "sample": latency.model_dump(mode="json"), "remaining": 1,
            }],
            "stop_reason": "finished",
            "history": [],
        }
        assert client.get(f"/incidents/{queued}").json()["status"] == "open"


def test_no_related_sample_uses_closest_prior_observation_only(queued):
    assert storage.save_samples([
        point(60, 900, "latency_ms", "payments"), point(61, 500, "latency_ms"),
        point(59, 450, "latency_ms"), point(-30, 0.05), point(59, 0.9, service="payments"),
    ])
    assert worker.run_once() == "succeeded"
    result = tasks.get_task(queued).investigation
    first, second = result.steps
    assert (first.action, first.sample, first.remaining) == ("related", None, 1)
    assert (second.action, second.sample, second.remaining) == ("previous", point(0, 0.06), 0)
    assert result.stop_reason == "finished"


@pytest.mark.parametrize(("metric", "related"), [
    ("error_rate", "latency_ms"), ("latency_ms", "error_rate"),
    ("cpu_percent", "memory_percent"), ("memory_percent", "cpu_percent"),
    ("db_connections", "latency_ms"),
])
def test_related_metric_for_each_alarm(metric, related):
    storage.init_db()
    sample = point(1, 1, related)
    assert storage.save_sample(sample)
    result = investigation.investigate(point(1, 1, metric))
    step, = result.steps
    assert step.metric == related and step.sample == sample


@pytest.mark.parametrize("seconds", [300, 301])
def test_previous_sample_respects_gap(seconds):
    storage.init_db()
    previous = point(0, 0.09)
    assert storage.save_sample(previous)
    result = investigation.investigate(point(seconds, 0.07))
    assert result.steps[1].sample == (previous if seconds == 300 else None)


def test_loop_stops_even_if_planner_always_requests_more(monkeypatch):
    calls = []

    def lookup(*args, **kwargs):
        calls.append(args)
        return None

    monkeypatch.setattr(storage, "lookup_sample", lookup)
    graph = investigation.build_graph(lambda state: {"action": "related"})
    state = graph.invoke({"steps": [], "evidence": point(60, 0.07)})
    assert len(calls) == 2
    assert [step.remaining for step in state["result"].steps] == [1, 0]
    assert state["result"].stop_reason == "budget_exhausted"


def test_query_failure_is_not_empty_data(queued, monkeypatch):
    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("private details")

    monkeypatch.setattr(storage, "lookup_sample", broken)
    assert worker.run_once() == "failed"
    task = tasks.get_task(queued)
    assert task.error == "OperationalError"
    assert task.investigation is None and task.evidence is None


@pytest.mark.parametrize("interrupt", ["cancel", "expiry"])
def test_invalid_claim_cannot_publish_graph_result(queued, interrupt, monkeypatch):
    def run_and_interrupt(evidence):
        result = investigation.investigate(evidence)
        if interrupt == "cancel":
            assert tasks.cancel(queued)
        else:
            deadline = tasks.get_task(queued).lease_until.timestamp()
            monkeypatch.setattr(tasks, "time", lambda: deadline + 1)
        return result

    monkeypatch.setattr(worker, "investigate", run_and_interrupt)
    assert worker.run_once() == "discarded"
    task = tasks.get_task(queued)
    assert task.status == ("cancelled" if interrupt == "cancel" else "running")
    assert task.investigation is None and task.evidence is None


def test_upgrade_preserves_old_evidence_without_fabricating_steps(queued):
    sample = point(60, 0.07)
    assert tasks.finish(tasks.claim_next(), evidence=sample)
    with closing(sqlite3.connect(storage.DB_PATH)) as db:
        db.execute("ALTER TABLE tasks DROP COLUMN investigation")
    storage.init_db()
    storage.init_db()
    task = tasks.get_task(queued)
    assert task.status == "succeeded" and task.evidence == sample
    assert task.investigation is None
    assert worker.run_once() == "idle"


def test_history_is_bounded_scoped_and_frozen_at_investigation(queued):
    with closing(sqlite3.connect(storage.DB_PATH)) as db:
        original = storage.get_incident(1)
        def past(second, service="orders", metric="error_rate", rule=original.rule_id):
            end = point(second, 0).observed_at.isoformat(timespec="microseconds")
            start = point(second - 1, 0).observed_at.isoformat(timespec="microseconds")
            db.execute("""
                INSERT INTO incidents
                    (service, metric, rule_id, status, opened_at, last_observed_at, resolved_at)
                VALUES (?, ?, ?, 'resolved', ?, ?, ?)
            """, (service, metric, rule, start, end, end))

        for second in (5, 10, 20, 30):
            past(second)
        past(40, service="billing")
        past(41, metric="latency_ms")
        past(42, rule="legacy")
        past(60)
        past(61)
        db.commit()
        assert worker.run_once() == "succeeded"
        past(50)
        db.commit()

    assert [p.id for p in storage.recall_history(1)] == [11, 5, 4]
    assert [p.id for p in tasks.get_task(1).investigation.history] == [5, 4, 3]
    assert storage.recall_history(999) == []


def test_legacy_investigation_without_history_still_loads(queued):
    with closing(sqlite3.connect(storage.DB_PATH)) as db:
        db.execute("""UPDATE tasks SET investigation = '{"steps":[],"stop_reason":"finished"}'""")
        db.commit()
    assert tasks.get_task(1).investigation.history == []
