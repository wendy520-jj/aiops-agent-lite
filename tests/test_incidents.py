import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import storage
from app.main import app
from app.monitor import DetectionQuery
from app.schemas import MetricSample


def point(second, value, service="orders", metric="error_rate"):
    return MetricSample(
        service=service, metric=metric, value=value,
        observed_at=datetime(2020, 1, 1, tzinfo=UTC) + timedelta(seconds=second),
    )


def test_confirm_update_recover_and_recur_through_api():
    with TestClient(app) as client:
        def submit(second, value):
            body = point(second, value).model_dump(mode="json")
            assert client.post("/metrics", json=body).status_code == 201
            return client.post("/detections/run").json()[0]["transition"]

        assert submit(0, 0.01) == "none"
        assert submit(1, 0.06) == "none"
        assert client.get("/incidents").json() == []

        assert submit(2, 0.07) == "confirmed_abnormal"
        incident, = client.get("/incidents?status=open").json()
        assert incident["opened_at"] == "2020-01-01T00:00:02Z"
        assert incident["resolved_at"] is None
        path = f"/incidents/{incident['id']}"

        assert submit(3, 0.09) == "none"
        assert client.post("/detections/run").json() == []
        active, = client.get("/incidents").json()
        assert active == {**incident, "last_observed_at": "2020-01-01T00:00:03Z"}
        assert submit(4, 0.02) == "none"
        assert client.get(path).json()["status"] == "open"
        assert submit(5, 0.01) == "confirmed_recovery"
        assert client.get("/incidents?status=open").json() == []
        closed = client.get(path).json()
        assert closed["status"] == "resolved"
        assert closed["resolved_at"] == closed["last_observed_at"] == "2020-01-01T00:00:05Z"

        submit(6, 0.07)
        submit(7, 0.08)
        newer, older = client.get("/incidents").json()
        assert newer["id"] != older["id"]
        assert newer["status"] == "open"
        assert older == closed


def test_one_page_preserves_an_entire_cycle_and_recurrence():
    with TestClient(app) as client:
        values = [0.06, 0.07, 0.02, 0.01, 0.08, 0.09]
        assert storage.save_samples([point(i, v) for i, v in reversed(list(enumerate(values)))])
        assert len(client.post("/detections/run?limit=1").json()) == 1
        assert client.get("/incidents").json() == []
        assert len(client.post("/detections/run").json()) == 5
        newer, older = client.get("/incidents").json()
        assert older["opened_at"] == "2020-01-01T00:00:01Z"
        assert older["resolved_at"] == "2020-01-01T00:00:03Z"
        assert newer["opened_at"] == "2020-01-01T00:00:05Z"
        assert newer["status"] == "open"
        assert client.get("/incidents?limit=1").json() == [newer]
        assert client.get("/incidents?status=resolved").json() == [older]


def test_restart_late_and_duplicate_samples_do_not_change_the_incident():
    with TestClient(app) as client:
        assert storage.save_samples([point(10, 0.07), point(20, 0.07)])
        client.post("/detections/run")
        before, = client.get("/incidents").json()
    with TestClient(app) as client:
        assert not storage.save_sample(point(20, 0.01))
        assert storage.save_sample(point(15, 0.01))
        assert client.post("/detections/run").json() == []
        assert client.get("/incidents").json() == [before]
        assert storage.save_samples([point(21, 0.01), point(322, 0.01)])
        client.post("/detections/run")
        active, = client.get("/incidents").json()
        assert active["id"] == before["id"]
        assert active["status"] == "open"


def test_concurrent_single_and_all_keep_services_and_metrics_separate():
    with TestClient(app) as client:
        for service in ("orders", "billing"):
            for _ in range(2):
                params = {"service": service, "scenario": "downstream_timeout"}
                assert client.post("/metrics/simulate", params=params).status_code == 201
        queries = [
            DetectionQuery(service=service, metric=metric)
            for service in ("orders", "billing")
            for metric in ("all", "error_rate", "all")
        ]
        with ThreadPoolExecutor(max_workers=4) as pool:
            batches = list(pool.map(storage.detect_pending, queries))
        assert sum(len(batch) for batch in batches) == 20
        rows = client.get("/incidents").json()
        assert len(rows) == 4
        assert {(row["service"], row["metric"]) for row in rows} == {
            (service, metric)
            for service in ("orders", "billing")
            for metric in ("error_rate", "latency_ms")
        }
        selected, = client.get("/incidents?service=orders&metric=latency_ms&status=open").json()
        assert selected["service"] == "orders"
        assert selected["rule_id"] == "latency_ms_high_v1"


def test_database_allows_only_one_open_event_per_fingerprint():
    storage.init_db()
    assert storage.save_samples([point(0, 0.07), point(1, 0.08)])
    storage.detect_pending(DetectionQuery())
    with closing(sqlite3.connect(storage.DB_PATH)) as db:
        insert = """
            INSERT INTO incidents (service, metric, rule_id, last_observed_at)
            SELECT service, metric, ?, last_observed_at FROM incidents WHERE id = 1
        """
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            db.execute(insert, ("error_rate_high_v1",))
        assert db.execute(insert, ("error_rate_high_v2",)).rowcount == 1


def test_progress_failure_rolls_back_incident_and_retry_succeeds():
    with TestClient(app) as client:
        assert storage.save_samples([point(0, 0.07), point(1, 0.08)])
        with closing(sqlite3.connect(storage.DB_PATH)) as db:
            db.execute("""
                CREATE TRIGGER fail_progress BEFORE INSERT ON detection_state
                BEGIN SELECT RAISE(ABORT, 'progress failed'); END
            """)
            with pytest.raises(sqlite3.IntegrityError, match="progress failed"):
                storage.detect_pending(DetectionQuery())
            assert client.get("/incidents").json() == []
            assert db.execute("SELECT count(*) FROM detection_state").fetchone()[0] == 0
            db.execute("DROP TRIGGER fail_progress")
        assert len(storage.detect_pending(DetectionQuery())) == 2
        assert len(client.get("/incidents").json()) == 1


def test_upgrade_preserves_an_in_progress_recovery_without_inventing_start_time():
    storage.init_db()
    assert storage.save_samples([point(0, 0.07), point(1, 0.08), point(2, 0.01)])
    storage.detect_pending(DetectionQuery())
    # Recreate a pre-incident database with one recovery sample already counted.
    with closing(sqlite3.connect(storage.DB_PATH)) as db:
        db.execute("DROP TABLE tasks")
        db.execute("DROP TABLE incidents")
    storage.init_db()
    with TestClient(app) as client:
        migrated, = client.get("/incidents").json()
        assert migrated["opened_at"] is None
        assert client.get(f"/incidents/{migrated['id']}/task").status_code == 404
        assert migrated["last_observed_at"] == "2020-01-01T00:00:02Z"
        assert client.post("/detections/run").json() == []
        assert storage.save_sample(point(3, 0.02))
        assert client.post("/detections/run").json()[0]["transition"] == "confirmed_recovery"
        closed, = client.get("/incidents").json()
        assert closed["id"] == migrated["id"]
        assert closed["status"] == "resolved"
        assert closed["opened_at"] is None


def test_invalid_incident_reads():
    with TestClient(app) as client:
        assert client.get("/incidents/123").status_code == 404
        assert client.get("/incidents/0").status_code == 422
        assert client.get("/incidents/9223372036854775808").status_code == 422
        for query in ("status=unknown", "metric=all", "service=%20", "extra=1", "limit=0", "limit=501"):
            assert client.get(f"/incidents?{query}").status_code == 422
        assert client.post("/incidents").status_code == 405
