import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from app import sandbox

AT = "2026-01-01T10:01:00.000000+00:00"


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "告警 #1.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE metric_samples (service, metric, observed_at, value)")
        db.executemany("INSERT INTO metric_samples VALUES (?, ?, ?, ?)", [
            ("订单", "latency_ms", AT, 240),
            ("订单", "latency_ms", AT.replace("10:01", "10:00"), 120),
            ("订单", "latency_ms", AT.replace("10:01", "09:59"), 100),
            ("billing", "latency_ms", AT, 999),
        ])
        db.commit()
    return path


def test_only_fixed_parameterized_queries_in_an_isolated_process(database, monkeypatch):
    run = subprocess.run
    monkeypatch.setenv("AIOPS_LLM_API_KEY", "test-only")

    def checked_run(command, **kwargs):
        assert command[:4] == [sys.executable, "-I", "-S", "-B"]
        assert Path(command[4]) == Path(sandbox.__file__).resolve()
        assert command[5:] == [str(database.resolve())]
        assert not kwargs.get("shell")
        assert set(kwargs["env"]) <= {"SYSTEMROOT", "WINDIR"}
        assert b"test-only" not in kwargs["input"]
        return run(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", checked_run)
    assert sandbox.lookup(database, "订单", "latency_ms", AT, previous=False) == {
        "service": "订单", "metric": "latency_ms", "value": 240, "observed_at": AT,
    }
    assert sandbox.lookup(database, "订单", "latency_ms", AT, previous=True)["value"] == 120
    assert sandbox.lookup(database, "' OR 1=1 --", "latency_ms", AT, previous=False) is None


def test_database_cannot_be_written_even_with_query_only_disabled(database):
    with closing(sandbox._read_only(database)) as db:
        assert db.execute("PRAGMA query_only").fetchone()[0] == 1
        db.execute("PRAGMA query_only = OFF")
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            db.execute("DELETE FROM metric_samples")


def test_child_failure_does_not_create_database_or_count_as_empty(tmp_path):
    missing = tmp_path / "missing.db"
    with pytest.raises(sandbox.SandboxError, match="Sample lookup failed"):
        sandbox.lookup(missing, "orders", "error_rate", AT, previous=False)
    assert not missing.exists()


def test_query_size_limit_is_checked_before_start(database, monkeypatch):
    def unexpected_start(*args, **kwargs):
        pytest.fail("Oversized query should not start a subprocess")

    monkeypatch.setattr(subprocess, "run", unexpected_start)
    with pytest.raises(sandbox.SandboxError, match="Query too large"):
        sandbox.lookup(database, "x" * sandbox.MAX_BYTES, "error_rate", AT, previous=False)


def test_busy_database_kills_child_and_next_query_still_works(database, monkeypatch):
    with closing(sqlite3.connect(database)) as db, monkeypatch.context() as patch:
        db.execute("BEGIN EXCLUSIVE")
        patch.setattr(sandbox, "TIMEOUT_SECONDS", 0.1)
        with pytest.raises(TimeoutError):
            sandbox.lookup(database, "订单", "latency_ms", AT, previous=False)
    assert sandbox.lookup(database, "订单", "latency_ms", AT, previous=False)["value"] == 240


@pytest.mark.parametrize("output", [b"", b"[]", b'{"value": 1}'])
def test_invalid_reply_cannot_count_as_empty(database, monkeypatch, output):
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess([], 0, output))
    with pytest.raises(sandbox.SandboxError):
        sandbox.lookup(database, "orders", "error_rate", AT, previous=False)
