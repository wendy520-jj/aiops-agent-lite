from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.main import app
from app.schemas import MetricSample


SAMPLE = {
    "service": "orders",
    "metric": "error_rate",
    "value": 0.07,
    "observed_at": "2026-12-17T10:00:00+08:00",
}


@pytest.mark.parametrize(
    ("metric", "value"),
    [
        ("error_rate", 0),
        ("error_rate", 1),
        ("cpu_percent", 100),
        ("memory_percent", 62.5),
        ("latency_ms", 1500.5),
        ("db_connections", 85),
    ],
)
def test_valid_sample(metric, value):
    sample = MetricSample.model_validate(SAMPLE | {"metric": metric, "value": value})
    assert sample.metric == metric
    assert sample.value == value


@pytest.mark.parametrize(
    "changes",
    [
        {"service": "   "},
        {"service": "x" * 51},
        {"metric": "unknown"},
        {"value": 7},
        {"value": "0.07"},
        {"value": True},
        {"value": float("nan")},
        {"value": float("inf")},
        {"metric": "cpu_percent", "value": 100.1},
        {"metric": "memory_percent", "value": 101},
        {"metric": "latency_ms", "value": -1},
        {"metric": "db_connections", "value": 3.5},
        {"observed_at": "2026-12-17T10:00:00"},
        {"observed_at": 123},
        {"observed_at": "123"},
        {"scenario_id": "orders_error_rate"},
    ],
)
def test_invalid_sample(changes):
    with pytest.raises(ValidationError):
        MetricSample.model_validate(SAMPLE | changes)


def test_collector_and_api_represent_the_same_instant():
    timestamp = datetime(2026, 12, 17, 2, tzinfo=UTC)
    collected = MetricSample.model_validate(SAMPLE | {"observed_at": timestamp})
    assert collected == MetricSample.model_validate(SAMPLE)


def test_create_metric_accepts_cpu_percentage_and_normalizes_sample():
    payload = SAMPLE | {"service": " orders ", "metric": "cpu_percent", "value": 7}
    with TestClient(app) as client:
        response = client.post("/metrics", json=payload)

    assert response.status_code == 201
    assert response.json() == payload | {"service": "orders", "observed_at": "2026-12-17T02:00:00Z"}


def test_create_metric_rejects_wrong_error_rate_unit():
    with TestClient(app) as client:
        response = client.post("/metrics", json=SAMPLE | {"value": 7})

    assert response.status_code == 422
    assert "error_rate" in response.json()["detail"][0]["msg"]
    assert "input" not in response.json()["detail"][0]


def test_create_metric_rejects_utc_overflow():
    payload = SAMPLE | {"observed_at": "0001-01-01T00:00:00+08:00"}
    with TestClient(app) as client:
        response = client.post("/metrics", json=payload)

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "observed_at"]


def test_create_metric_rejects_number_too_large_for_float():
    # Send the literal JSON number so the HTTP client doesn't convert it to infinity.
    payload = (
        '{"service":"orders","metric":"latency_ms","value":1e999,'
        '"observed_at":"2026-12-17T02:00:00Z"}'
    )
    with TestClient(app) as client:
        response = client.post(
            "/metrics", content=payload, headers={"Content-Type": "application/json"}
        )

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "value"]
