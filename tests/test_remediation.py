import json
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import remediation, storage, tasks, worker
from app.main import app
from app.monitor import DetectionQuery
from app.remediation import Refused, perform
from app.schemas import MetricSample

T = datetime(2020, 1, 1, 12, tzinfo=UTC)
URL = "/incidents/1/remediation"


def point(second, value):
    return MetricSample(service="orders", metric="error_rate", value=value,
                        observed_at=T + timedelta(seconds=second))


@pytest.fixture
def ready(monkeypatch):
    monkeypatch.setattr(remediation, "now_utc", lambda: T)
    storage.init_db()
    assert storage.save_samples([point(-60, 0.07), point(-30, 0.08)])
    storage.detect_pending(DetectionQuery())
    with pytest.raises(Refused):
        perform("request", 1)
    assert worker.run_once() == "succeeded"


@pytest.fixture
def pending(ready):
    return perform("request", 1)["approval_id"]


@pytest.fixture
def approved(pending):
    perform("approve", pending)
    return pending


def test_reject_revoke_and_public_read_only_api(pending):
    with TestClient(app) as client:
        assert client.post(URL).status_code == 405
        assert client.get("/incidents/999/remediation").status_code == 404
        with pytest.raises(Refused):
            perform("execute", pending)
        perform("reject", pending)
        with pytest.raises(Refused):
            perform("approve", pending)
        other = perform("request", 1)["approval_id"]
        perform("approve", other)
        perform("revoke", other)
        for ticket in (pending, other):
            with pytest.raises(Refused):
                perform("execute", ticket)
        data = client.get(URL).json()
        assert [a["decision"] for a in data["approvals"]] == ["rejected", "revoked"]
        assert data["effect"] is None and "context_hash" not in str(data)


@pytest.mark.parametrize("command", ["approve", "execute"])
@pytest.mark.parametrize("change", ["expires", "changed", "resolved", "malformed"])
def test_review_and_execution_fail_closed(pending, monkeypatch, command, change):
    if command == "execute":
        perform("approve", pending)
    if change == "expires":
        monkeypatch.setattr(remediation, "now_utc", lambda: T + remediation.TTL)
    elif change == "resolved":
        assert storage.save_samples([point(-2, 0.01), point(-1, 0.02)])
        storage.detect_pending(DetectionQuery())
    else:
        with closing(sqlite3.connect(storage.DB_PATH)) as db:
            if change == "malformed":
                db.execute("UPDATE tasks SET investigation = 'invalid'")
            else:
                db.execute("UPDATE tasks SET attempts = attempts + 1")
            db.commit()
    with pytest.raises(Refused):
        perform(command, pending)
    data = remediation.history(1)
    assert data["effect"] is None
    assert data["approvals"][0]["decision"] == ("pending" if command == "approve" else "approved")


@pytest.mark.parametrize("second", [-1, 1])
def test_unprocessed_or_prefilled_samples_block_execution(approved, second):
    assert storage.save_sample(point(second, 0.01))
    with pytest.raises(Refused, match="pending observations"):
        perform("execute", approved)
    assert remediation.history(1)["effect"] is None


def test_concurrent_approvals_share_one_effect_and_first_receipt(approved):
    other = perform("request", 1)["approval_id"]
    perform("approve", other)

    def execute(ticket):
        try:
            return perform("execute", ticket)
        except Refused as exc:
            assert "already recorded" in str(exc)
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(execute, [approved, other, approved, other]))
    receipts = [r for r in results if r]
    assert len(receipts) == 2 and sum(r["replayed"] for r in receipts) == 1
    assert {r["effect_id"] for r in receipts} == {1}
    assert {r["performed_at"] for r in receipts} == {T.isoformat(timespec="microseconds")}
    assert storage.get_incident(1).status == "open"
    with pytest.raises(Refused):
        perform("request", 1)
    with pytest.raises(Refused):
        perform("revoke", receipts[0]["approval_id"])


def test_effect_failure_rolls_back_and_retry_is_safe(approved):
    with closing(sqlite3.connect(storage.DB_PATH)) as db:
        db.execute("""CREATE TRIGGER fail_effect AFTER INSERT ON effects
                      BEGIN SELECT RAISE(ABORT, 'effect failed'); END""")
        with pytest.raises(sqlite3.IntegrityError):
            perform("execute", approved)
        db.execute("DROP TRIGGER fail_effect")
    assert remediation.history(1)["effect"] is None
    assert perform("execute", approved)["replayed"] is False
    assert perform("execute", approved)["replayed"] is True


def test_upgrade_preserves_old_tasks_and_does_not_invent_approvals(ready):
    with closing(sqlite3.connect(storage.DB_PATH)) as db:
        db.execute("DROP TABLE effects")
        db.execute("DROP TABLE approvals")
        db.execute("UPDATE tasks SET investigation = NULL")
        db.commit()
    before = tasks.get_task(1)
    storage.init_db()
    storage.init_db()
    assert before == tasks.get_task(1)
    with pytest.raises(Refused):
        perform("request", 1)
    assert remediation.history(1) == {"incident_id": 1, "approvals": [], "effect": None}


def test_cli_uses_separate_processes_and_same_database(tmp_path, monkeypatch):
    # 只在临时目录操作。确保子进程使用本次被测代码，数据库按相对路径打开。
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1]))
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "aiops-lite.db")
    storage.init_db()
    assert storage.save_samples([point(-60, 0.07), point(-30, 0.08)])
    storage.detect_pending(DetectionQuery())
    assert worker.run_once() == "succeeded"

    def cli(command, code=0):
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "app.remediation", command, "1"],
            cwd=tmp_path, capture_output=True, text=True, timeout=15,
        )
        assert proc.returncode == code, proc.stderr
        return json.loads(proc.stdout) if not code else proc.stderr

    assert cli("request")["approval_id"] == 1
    assert "Cannot execute: expected approved, found pending" in cli("execute", 1)
    assert cli("approve")["decision"] == "approved"
    assert cli("execute")["replayed"] is False
    assert cli("execute")["replayed"] is True
    with TestClient(app) as client:
        receipt = client.get(URL).json()["effect"]
        assert receipt["effect_id"] == 1 and receipt["samples"] == []
        performed_at = datetime.fromisoformat(receipt["performed_at"])
        for offset, value in enumerate((0.01, 0.02), 1):
            data = point(0, value).model_dump(mode="json")
            data["observed_at"] = (performed_at + timedelta(microseconds=offset)).isoformat()
            assert client.post("/metrics", json=data).status_code == 201
            assert client.post("/detections/run").status_code == 200
        assert client.get("/incidents/1").json()["status"] == "resolved"
        verified = client.get(URL).json()["effect"]
        assert verified["verified_at"] > receipt["performed_at"]
        assert [row["value"] for row in verified["samples"]] == [0.01, 0.02]
