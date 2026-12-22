import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import storage, tasks, worker
from app.main import app
from app.monitor import DetectionQuery
from app.schemas import MetricSample


def point(second, value):
    return MetricSample(
        service="orders", metric="error_rate", value=value,
        observed_at=datetime(2020, 1, 1, tzinfo=UTC) + timedelta(seconds=second),
    )


def test_confirmed_incident_queues_one_task_and_recurrence_gets_another():
    storage.init_db()
    values = [0.06, 0.07, 0.09, 0.01, 0.02, 0.07, 0.08]
    assert storage.save_samples([point(i, value) for i, value in enumerate(values)])
    storage.detect_pending(DetectionQuery(limit=1))
    with closing(sqlite3.connect(storage.DB_PATH)) as db:
        assert db.execute("SELECT count(*) FROM tasks").fetchone()[0] == 0
        storage.detect_pending(DetectionQuery())
        assert storage.detect_pending(DetectionQuery()) == []
        assert db.execute("SELECT incident_id, status FROM tasks ORDER BY incident_id").fetchall() == [
            (1, "queued"), (2, "queued")
        ]


@pytest.fixture
def queued():
    storage.init_db()
    assert storage.save_samples([point(0, 0.06), point(1, 0.07)])
    storage.detect_pending(DetectionQuery())
    return 1


def test_api_to_worker_uses_the_confirmation_sample_even_after_recovery():
    with TestClient(app) as client:
        for second, value in enumerate([0.06, 0.07, 0.09, 0.02, 0.01]):
            sample = point(second, value)
            assert client.post("/metrics", json=sample.model_dump(mode="json")).status_code == 201
        client.post("/detections/run").raise_for_status()
        incident, = client.get("/incidents").json()
        assert incident["status"] == "resolved"
        path = f"/incidents/{incident['id']}/task"
        assert client.get(path).json()["status"] == "queued"

        assert worker.run_once() == "succeeded"
        task = client.get(path).json()
        assert task["status"] == "succeeded"
        assert task["attempts"] == 1
        assert task["evidence"] == point(1, 0.07).model_dump(mode="json")
        assert task["lease_until"] is None
        assert client.post(path + "/cancel").status_code == 409
        assert worker.run_once() == "idle"
        assert client.get("/incidents").json() == [incident]


@pytest.mark.parametrize("table", ["tasks", "detection_state"])
def test_failed_write_rolls_back_event_and_task_together(table):
    storage.init_db()
    assert storage.save_samples([point(0, 0.06), point(1, 0.07)])
    with closing(sqlite3.connect(storage.DB_PATH)) as db:
        db.execute(f"""
            CREATE TRIGGER fail_write BEFORE INSERT ON {table}
            BEGIN SELECT RAISE(ABORT, 'simulated failure'); END
        """)
        with pytest.raises(sqlite3.IntegrityError, match="simulated failure"):
            storage.detect_pending(DetectionQuery())
        for name in ("tasks", "incidents", "detection_state"):
            assert db.execute(f"SELECT count(*) FROM {name}").fetchone()[0] == 0
        db.execute("DROP TRIGGER fail_write")
    assert len(storage.detect_pending(DetectionQuery())) == 2
    assert tasks.get_task(1).status == "queued"


def test_concurrent_workers_claim_only_once(queued):
    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(lambda _: worker.run_once(), range(4)))
    assert sorted(outcomes) == ["idle", "idle", "idle", "succeeded"]
    task = tasks.get_task(queued)
    assert task.attempts == 1
    assert task.evidence == point(1, 0.07)


def test_handler_releases_write_lock_and_persists_result(queued, monkeypatch):
    def check_lock(incident_id):
        with closing(sqlite3.connect(storage.DB_PATH, timeout=0)) as db:
            db.execute("BEGIN IMMEDIATE")
            db.rollback()
        return point(1, 0.07)

    monkeypatch.setattr(worker, "collect_evidence", check_lock)
    assert worker.run_once() == "succeeded"
    task = tasks.get_task(queued)
    assert task.status == "succeeded"
    assert task.evidence == point(1, 0.07)


def test_expired_worker_cannot_finish_before_or_after_reclaim(queued, monkeypatch):
    now = 1000
    monkeypatch.setattr(tasks, "time", lambda: now)
    first = tasks.claim_next()
    assert tasks.get_task(queued).status == "running"
    now += tasks.LEASE_SECONDS - 1
    assert tasks.claim_next() is None
    now += 1
    assert not tasks.finish(first, evidence=point(1, 0.07))
    second = tasks.claim_next()
    assert second == tasks.Claim(queued, 2)
    assert not tasks.finish(first, error="late failure")
    assert not tasks.finish(first, evidence=point(0, 0.06))
    assert tasks.finish(second, evidence=point(1, 0.07))
    assert not tasks.finish(second, error="duplicate")
    assert tasks.get_task(queued).evidence == point(1, 0.07)


def test_expired_last_attempt_fails_on_next_poll(queued, monkeypatch):
    now = 1000
    monkeypatch.setattr(tasks, "time", lambda: now)
    for _ in range(tasks.MAX_ATTEMPTS):
        assert tasks.claim_next() is not None
        now += tasks.LEASE_SECONDS
    assert worker.run_once() == "idle"
    task = tasks.get_task(queued)
    assert task.status == "failed"
    assert task.error == "lease_expired"
    assert task.attempts == tasks.MAX_ATTEMPTS
    assert task.lease_until is None


@pytest.mark.parametrize("running", [False, True])
def test_cancel_survives_restart_and_prevents_late_writes(queued, running):
    path = f"/incidents/{queued}/task"
    with TestClient(app) as client:
        if running:
            claim = tasks.claim_next()
            assert client.get(path).json()["lease_until"] is not None
        assert client.post(path + "/cancel").json()["status"] == "cancelled"
        assert client.post(path + "/cancel").status_code == 200
        if running:
            assert not tasks.finish(claim, evidence=point(1, 0.07))
            assert not tasks.finish(claim, error="late")
    storage.init_db()
    assert worker.run_once() == "idle"
    assert tasks.get_task(queued).status == "cancelled"
    assert storage.get_incident(queued).status == "open"


def test_missing_confirmation_sample_fails_without_using_another_sample(queued):
    with closing(sqlite3.connect(storage.DB_PATH)) as db:
        db.execute("DELETE FROM metric_samples WHERE value = 0.07")
        db.commit()
    assert worker.run_once() == "failed"
    task = tasks.get_task(queued)
    assert task.status == "failed"
    assert task.evidence is None
    assert task.error == "LookupError"
    assert worker.run_once() == "idle"


def test_upgrade_backfills_only_known_open_incidents_once(queued):
    assert storage.save_samples([point(i, v) for i, v in enumerate([0.01, 0.02, 0.08, 0.09], 2)])
    storage.detect_pending(DetectionQuery())
    with closing(sqlite3.connect(storage.DB_PATH)) as db:
        db.execute("DROP TABLE tasks")
    storage.init_db()
    assert tasks.get_task(1) is None
    assert tasks.get_task(2).status == "queued"
    assert worker.run_once() == "succeeded"
    storage.init_db()
    assert tasks.get_task(2).evidence == point(5, 0.09)
    assert worker.run_once() == "idle"


def test_task_api_invalid_or_missing_incident():
    with TestClient(app) as client:
        assert client.get("/incidents/0/task").status_code == 422
        assert client.get("/incidents/1/task").status_code == 404
        assert client.post("/incidents/1/task/cancel").status_code == 404
