from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app import storage
from app.main import app
from app.schemas import MetricSample

SERIES = {"service": "orders", "metric": "error_rate"}
SAMPLE = SERIES | {"observed_at": "2026-12-17T10:00:00+08:00", "value": 0.07}
NORMALIZED = SAMPLE | {"observed_at": "2026-12-17T02:00:00Z"}


def test_sample_survives_restart():
    with TestClient(app) as client:
        assert client.get("/metrics", params=SERIES).json() == []
        saved = client.post("/metrics", json=SAMPLE | {"service": " orders "})
        assert saved.status_code == 201
        assert saved.json() == NORMALIZED

    with TestClient(app) as restarted:
        result = restarted.get("/metrics", params=SERIES)
        assert result.status_code == 200
        assert result.json() == [NORMALIZED]


def test_removed_preview_route_does_not_write_samples():
    with TestClient(app) as client:
        assert client.post("/metrics/validate", json=SAMPLE).status_code == 404
        assert "/metrics/validate" not in client.get("/openapi.json").json()["paths"]
        assert client.get("/metrics", params=SERIES).json() == []


def test_invalid_write_leaves_history_unchanged():
    with TestClient(app) as client:
        assert client.post("/metrics", json=SAMPLE).status_code == 201
        later = SAMPLE | {"observed_at": "2026-12-17T02:01:00Z"}
        assert client.post("/metrics", json=later | {"value": 7}).status_code == 422
        assert client.get("/metrics", params=SERIES).json() == [NORMALIZED]
        assert client.post("/metrics", json=later).status_code == 201


def test_same_instant_cannot_overwrite_an_observation():
    with TestClient(app) as client:
        assert client.post("/metrics", json=SAMPLE).status_code == 201
        assert client.post("/metrics", json=SAMPLE).status_code == 409
        changed = NORMALIZED | {"value": 0.9}
        assert client.post("/metrics", json=changed).status_code == 409
        assert client.get("/metrics", params=SERIES).json() == [NORMALIZED]


def test_concurrent_inserts_store_one_sample():
    storage.init_db()
    sample = MetricSample.model_validate(SAMPLE)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(storage.save_sample, [sample] * 4))
    assert results.count(True) == 1
    with TestClient(app) as client:
        assert client.get("/metrics", params=SERIES).json() == [NORMALIZED]


def test_service_and_metric_isolate_series():
    with TestClient(app) as client:
        for changes in [{}, {"service": "billing"}, {"metric": "cpu_percent"}]:
            assert client.post("/metrics", json=SAMPLE | changes).status_code == 201
        assert client.get("/metrics", params=SERIES).json() == [NORMALIZED]
        unknown = SERIES | {"service": "orders' OR 1=1 --"}
        assert client.get("/metrics", params=unknown).json() == []


def test_history_orders_by_time_and_uses_half_open_window():
    middle = SAMPLE | {"observed_at": "2026-12-17T02:00:00.000001Z"}
    last = SAMPLE | {"observed_at": "2026-12-17T02:01:00Z"}
    with TestClient(app) as client:
        for sample in [last, middle, SAMPLE]:
            assert client.post("/metrics", json=sample).status_code == 201
        window = SERIES | {"start": SAMPLE["observed_at"], "end": last["observed_at"]}
        assert client.get("/metrics", params=window).json() == [NORMALIZED, middle]
        limited = SERIES | {"start": middle["observed_at"], "limit": 1}
        assert client.get("/metrics", params=limited).json() == [middle]
        early = SERIES | {"end": middle["observed_at"]}
        assert client.get("/metrics", params=early).json() == [NORMALIZED]


@pytest.mark.parametrize(
    "changes",
    [
        {"service": "  "},
        {"metric": "unknown"},
        {"start": "2026-12-17T10:00:00"},
        {"end": "123"},
        {"start": "0001-01-01T00:00:00+08:00"},
        {"start": SAMPLE["observed_at"], "end": NORMALIZED["observed_at"]},
        {"start": "2026-12-18T02:00:00Z", "end": NORMALIZED["observed_at"]},
        {"limit": 0},
        {"limit": 501},
    ],
)
def test_invalid_history_query(changes):
    with TestClient(app) as client:
        response = client.get("/metrics", params=SERIES | changes)
        assert response.status_code == 422
