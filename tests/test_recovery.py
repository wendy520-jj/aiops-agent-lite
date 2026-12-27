import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone

import pytest

from app import remediation, storage, tasks, worker
from app.monitor import DetectionQuery
from app.schemas import MetricSample

T = datetime(2020, 1, 1, 12, tzinfo=UTC)


def point(second, value=0.01, *, service="orders", metric="error_rate", tz=UTC):
    return MetricSample(
        service=service, metric=metric, value=value,
        observed_at=(T + timedelta(seconds=second)).astimezone(tz),
    )


def stamp(second):
    return (T + timedelta(seconds=second)).isoformat(timespec="microseconds")


def effects():
    with closing(sqlite3.connect(storage.DB_PATH)) as db:
        return db.execute("""
            SELECT incident_id, performed_at, first_low_at, verified_at FROM effects
        """).fetchall()


@pytest.fixture
def restarted(monkeypatch):
    monkeypatch.setattr(remediation, "now_utc", lambda: T)
    storage.init_db()
    assert storage.save_samples([point(-180, 0.06), point(-120, 0.07)])
    storage.detect_pending(DetectionQuery())
    assert worker.run_once() == "succeeded"
    # 故障仍开放，但执行前已经累计了一个低值。
    assert storage.save_sample(point(-60))
    assert storage.detect_pending(DetectionQuery())[0].streak == 1
    approval_id = remediation.perform("request", 1)["approval_id"]
    remediation.perform("approve", approval_id)
    remediation.perform("execute", approval_id)
    assert effects() == [(1, stamp(0), None, None)]


def test_only_distinct_samples_strictly_after_execution_count(restarted):
    local = timezone(timedelta(hours=8))
    assert storage.save_samples([point(-30), point(0, tz=local)])
    assert storage.detect_pending(DetectionQuery()) == []

    assert storage.save_sample(point(2))
    first, = storage.detect_pending(DetectionQuery())
    assert first.abnormal and first.streak == 1
    assert not storage.save_sample(point(2, tz=local))
    assert storage.save_sample(point(1))  # 迟到，已落在检测进度之前。
    assert storage.detect_pending(DetectionQuery()) == []
    assert storage.get_incident(1).status == "open"
    assert effects() == [(1, stamp(0), None, None)]

    assert storage.save_sample(point(4, 0.02))
    assert storage.detect_pending(DetectionQuery())[0].transition == "confirmed_recovery"
    assert storage.save_sample(point(3, 0.09))  # 事后补录不能替换已验证的两条依据。
    assert storage.detect_pending(DetectionQuery()) == []
    assert effects() == [(1, stamp(0), stamp(2), stamp(4))]
    samples = remediation.history(1)["effect"]["samples"]
    assert [MetricSample.model_validate(row) for row in samples] == [point(2), point(4, 0.02)]


def test_other_services_and_metrics_can_recover_without_verifying_restart(restarted):
    for service, metric, high in [
        ("billing", "error_rate", 0.08), ("orders", "latency_ms", 600),
    ]:
        assert storage.save_samples([
            point(i, value, service=service, metric=metric)
            for i, value in enumerate([high, high, 0.02, 0.01], 1)
        ])
        results = storage.detect_pending(DetectionQuery(service=service, metric="all"))
        assert results[-1].transition == "confirmed_recovery"
    assert storage.get_incident(1).status == "open"
    assert effects() == [(1, stamp(0), None, None)]


@pytest.mark.parametrize("limit", [1, 100])
def test_gap_recovery_and_recurrence_across_pages_or_in_one_batch(restarted, limit):
    # 301 秒打断计数，接下来的 300 秒仍算连续。复发的新单可自然恢复。
    assert storage.save_samples([
        point(1), point(302), point(602), point(603, 0.08), point(604, 0.09),
        point(605), point(606),
    ])
    results = []
    for _ in range(7 if limit == 1 else 1):
        results.extend(storage.detect_pending(DetectionQuery(limit=limit)))
    assert [r.transition for r in results] == [
        "none", "none", "confirmed_recovery", "none", "confirmed_abnormal",
        "none", "confirmed_recovery",
    ]
    assert storage.get_incident(1).resolved_at == point(602).observed_at
    assert storage.get_incident(2).resolved_at == point(606).observed_at
    assert tasks.get_task(2).status == "queued"
    assert effects() == [(1, stamp(0), stamp(302), stamp(602))]


def test_progress_failure_rolls_back_recovery_and_evidence_together(restarted):
    assert storage.save_samples([point(1), point(2)])
    before = storage.get_incident(1)
    with closing(sqlite3.connect(storage.DB_PATH)) as db:
        db.execute("""
            CREATE TRIGGER fail_progress BEFORE UPDATE ON detection_state
            BEGIN SELECT RAISE(ABORT, 'progress failed'); END
        """)
        with pytest.raises(sqlite3.IntegrityError, match="progress failed"):
            storage.detect_pending(DetectionQuery())
        db.execute("DROP TRIGGER fail_progress")
    assert storage.get_incident(1) == before
    assert effects() == [(1, stamp(0), None, None)]
    assert len(storage.detect_pending(DetectionQuery())) == 2
    assert storage.get_incident(1).status == "resolved"
    assert effects() == [(1, stamp(0), stamp(1), stamp(2))]
