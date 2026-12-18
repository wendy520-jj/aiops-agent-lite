"""SQLite 持久化。每次操作只在当前线程打开一个短连接。"""

import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from app.schemas import MetricQuery, MetricSample

DB_PATH = Path("aiops-lite.db")


def init_db() -> None:
    with closing(sqlite3.connect(DB_PATH)) as db:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS metric_samples (
                service     TEXT NOT NULL,
                metric      TEXT NOT NULL,
                observed_at TEXT NOT NULL,
                value       REAL NOT NULL,
                PRIMARY KEY (service, metric, observed_at)
            ) WITHOUT ROWID
            """
        )
        db.commit()


def _timestamp(instant: datetime) -> str:
    # 模型已统一成 UTC。固定微秒位数后，文本顺序与时间顺序一致。
    return instant.isoformat(timespec="microseconds")


def save_sample(sample: MetricSample) -> bool:
    """只接受该时刻的第一条观测。重复时返回 False，保留原值。"""
    with closing(sqlite3.connect(DB_PATH)) as db:
        cursor = db.execute(
            """
            INSERT INTO metric_samples (service, metric, observed_at, value)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (service, metric, observed_at) DO NOTHING
            """,
            (sample.service, sample.metric, _timestamp(sample.observed_at), sample.value),
        )
        db.commit()
        return cursor.rowcount == 1


def list_samples(query: MetricQuery) -> list[MetricSample]:
    sql = """
        SELECT service, metric, observed_at, value
        FROM metric_samples
        WHERE service = ? AND metric = ?
    """
    params: list[object] = [query.service, query.metric]
    if query.start is not None:
        sql += " AND observed_at >= ?"
        params.append(_timestamp(query.start))
    if query.end is not None:
        sql += " AND observed_at < ?"
        params.append(_timestamp(query.end))
    sql += " ORDER BY observed_at ASC LIMIT ?"
    params.append(query.limit)

    with closing(sqlite3.connect(DB_PATH)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(sql, params).fetchall()
    return [MetricSample.model_validate(dict(row)) for row in rows]
