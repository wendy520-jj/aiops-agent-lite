from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import storage
from app.main import app
from app.monitor import DetectionQuery, SimulationQuery, evaluate, simulate
from app.schemas import MetricQuery, MetricSample


def point(second, value, service="orders"):
    return MetricSample(
        service=service,
        metric="error_rate",
        value=value,
        observed_at=datetime(2020, 1, 1, tzinfo=UTC) + timedelta(seconds=second),
    )


@pytest.mark.parametrize("boundary", [0.03, 0.04, 0.05])
@pytest.mark.parametrize("abnormal", [False, True])
def test_boundaries_break_streak_without_changing_state(boundary, abnormal):
    result = evaluate(point(1, boundary), abnormal, streak=1)
    assert result.streak == 0
    assert result.abnormal is abnormal
    assert result.transition == "none"


def test_only_two_consecutive_values_change_state():
    values = [0.06, 0.04, 0.06, 0.07, 0.09, 0.02, 0.04, 0.01, 0.02, 0.01]
    abnormal, streak = False, 0
    changes = []
    for second, value in enumerate(values):
        result = evaluate(point(second, value), abnormal, streak)
        abnormal, streak = result.abnormal, result.streak
        if result.transition != "none":
            changes.append((second, result.transition))
    assert changes == [(3, "confirmed_abnormal"), (8, "confirmed_recovery")]
    assert not abnormal


@pytest.mark.parametrize(
    "scenario, rate, latency, connections",
    [
        ("normal", 0.01, 90, 24),
        ("orders_error_rate", 0.35, 420, 24),
        ("database_connections", 0.01, 260, 92),
        ("downstream_timeout", 0.18, 1500, 24),
    ],
)
def test_simulation_persists_one_snapshot_without_scenario(
    scenario, rate, latency, connections
):
    with TestClient(app) as client:
        response = client.post("/metrics/simulate", params={"scenario": scenario})
        assert response.status_code == 201
        samples = response.json()
        assert len(samples) == 5
        assert len({s["observed_at"] for s in samples}) == 1
        assert {s["metric"]: s["value"] for s in samples} == {
            "error_rate": rate,
            "latency_ms": latency,
            "db_connections": connections,
            "cpu_percent": 35,
            "memory_percent": 58,
        }
        for sample in samples:
            assert set(sample) == {"service", "metric", "observed_at", "value"}
            params = {"service": "orders", "metric": sample["metric"]}
            assert client.get("/metrics", params=params).json() == [sample]
        results = client.post("/detections/run").json()
        assert len(results) == 1
        assert results[0]["value"] == rate
        assert results[0]["streak"] == (1 if rate > 0.05 else 0)
        assert results[0]["transition"] == "none"
        assert "scenario" not in results[0]


def test_one_conflict_rolls_back_the_whole_snapshot():
    storage.init_db()
    samples = simulate(SimulationQuery())
    assert storage.save_sample(samples[-1])
    assert not storage.save_samples(samples)
    for sample in samples:
        query = MetricQuery(service=sample.service, metric=sample.metric)
        assert storage.list_samples(query) == ([sample] if sample == samples[-1] else [])


def test_detection_resumes_after_restart_and_ignores_late_and_duplicate_samples():
    with TestClient(app) as client:
        assert client.post("/detections/run").json() == []
        first = point(10, 0.06).model_dump(mode="json")
        assert client.post("/metrics", json=first).status_code == 201
        assert client.post("/detections/run").json()[0]["streak"] == 1
        assert client.post("/metrics", json=first).status_code == 409
        assert storage.save_sample(point(5, 0.01))
        assert client.post("/detections/run").json() == []

    with TestClient(app) as client:
        assert storage.save_samples([point(40, 0.01), point(20, 0.08), point(30, 0.02)])
        results = client.post("/detections/run").json()
        assert [item["value"] for item in results] == [0.08, 0.02, 0.01]
        assert [item["abnormal"] for item in results] == [True, True, False]
        assert [item["transition"] for item in results] == [
            "confirmed_abnormal", "none", "confirmed_recovery"
        ]
        assert client.post("/detections/run").json() == []


def test_future_sample_cannot_skip_present_observations():
    storage.init_db()
    query = DetectionQuery()
    future = MetricSample(
        service="orders",
        metric="error_rate",
        value=0.8,
        observed_at=datetime.now(UTC) + timedelta(days=1),
    )
    assert storage.save_sample(future)
    assert storage.detect_pending(query) == []
    assert storage.save_samples([point(1, 0.07), point(2, 0.09)])
    results = storage.detect_pending(query)
    assert [result.transition for result in results] == ["none", "confirmed_abnormal"]
    assert storage.list_samples(MetricQuery(service="orders", metric="error_rate"))[-1] == future


def test_only_error_rate_of_the_selected_service_counts():
    with TestClient(app) as client:
        assert storage.save_samples([point(0, 0.08), point(1, 0.09, "billing")])
        cpu = {
            "service": "orders",
            "metric": "cpu_percent",
            "value": 85,
            "observed_at": "2020-01-01T00:00:02Z",
        }
        assert client.post("/metrics", json=cpu).status_code == 201
        for service in ["orders", "billing"]:
            items = client.post("/detections/run", params={"service": service}).json()
            assert len(items) == 1
            assert items[0]["service"] == service
            assert items[0]["metric"] == "error_rate"
            assert not items[0]["abnormal"]
            assert items[0]["streak"] == 1


def test_detection_reaches_rows_after_first_page():
    with TestClient(app) as client:
        normal = [point(i, 0.01) for i in range(100)]
        assert storage.save_samples(normal + [point(100, 0.06), point(101, 0.07)])
        assert len(client.post("/detections/run").json()) == 100
        assert client.post("/detections/run?limit=1").json()[0]["streak"] == 1
        assert client.post("/detections/run").json()[0]["transition"] == "confirmed_abnormal"


def test_concurrent_detection_does_not_count_the_same_samples_twice():
    storage.init_db()
    assert storage.save_samples([point(0, 0.06), point(1, 0.07)])
    with ThreadPoolExecutor(max_workers=4) as pool:
        batches = list(pool.map(storage.detect_pending, [DetectionQuery()] * 4))
    assert sorted(len(batch) for batch in batches) == [0, 0, 0, 2]
    transitions = [item.transition for batch in batches for item in batch]
    assert transitions == ["none", "confirmed_abnormal"]


@pytest.mark.parametrize(
    "path",
    [
        "/metrics/simulate?scenario=unknown",
        "/metrics/simulate?service=%20",
        "/detections/run?scenario=downstream_timeout",
        "/detections/run?limit=0",
        "/detections/run?limit=501",
    ],
)
def test_invalid_requests_do_not_write_or_advance_detection(path):
    with TestClient(app) as client:
        assert storage.save_sample(point(0, 0.06))
        assert client.post(path).status_code == 422
        assert len(client.post("/detections/run").json()) == 1
