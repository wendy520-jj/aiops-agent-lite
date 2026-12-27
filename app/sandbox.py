"""一次只读补查使用一个短命子进程。仅运行本文件的固定查询，不接收脚本或 SQL。"""

import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

TIMEOUT_SECONDS = 2
MAX_BYTES = 2048  # 一条最多 50 字的服务名、指标名、时间与数值


class SandboxError(RuntimeError):
    """子进程或通信失败，与正常查空区分。"""


def lookup(
    path: Path, service: str, metric: str, observed_at: str, *, previous: bool
) -> dict | None:
    """数据库路径由后端指定。子进程只接收本次查询，无权继承模型凭据。"""
    payload = json.dumps({
        "service": service, "metric": metric, "observed_at": observed_at, "previous": previous,
    }).encode()
    if len(payload) > MAX_BYTES:
        raise SandboxError("Query too large")
    command = [sys.executable, "-I", "-S", "-B", str(Path(__file__).resolve()), str(path.resolve())]
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
    try:
        result = subprocess.run(
            command, input=payload, env=env, timeout=TIMEOUT_SECONDS, check=True,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        row = json.loads(result.stdout)
    except subprocess.TimeoutExpired:
        raise TimeoutError("Sample lookup timed out") from None
    except (OSError, subprocess.CalledProcessError, ValueError):
        raise SandboxError("Sample lookup failed") from None
    if row is not None and (
        not isinstance(row, dict) or set(row) != {"service", "metric", "observed_at", "value"}
    ):
        raise SandboxError("Unexpected sample fields")
    return row


def _read_only(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    db.execute("PRAGMA query_only = ON")
    db.row_factory = sqlite3.Row
    return db


def _select(path: Path, *, service: str, metric: str, observed_at: str, previous: bool) -> dict | None:
    if not isinstance(previous, bool):
        raise ValueError("Expected a boolean query selector")
    sql = """
        SELECT service, metric, observed_at, value FROM metric_samples
        WHERE service = ? AND metric = ?
    """
    if previous:
        sql += " AND observed_at < ? ORDER BY observed_at DESC LIMIT 1"
    else:
        sql += " AND observed_at = ?"
    with closing(_read_only(path)) as db:
        row = db.execute(sql, (service, metric, observed_at)).fetchone()
    return dict(row) if row is not None else None


if __name__ == "__main__":
    request = json.load(sys.stdin.buffer)
    sample = _select(Path(sys.argv[1]), **request)
    output = json.dumps(sample, allow_nan=False).encode()
    if len(output) > MAX_BYTES:
        raise SystemExit(1)
    sys.stdout.buffer.write(output)
