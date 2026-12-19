"""SQLite 持久化。每次操作只在当前线程打开一个短连接。"""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from app.monitor import RULE_ID, Detection, DetectionQuery, evaluate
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
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS detection_state (
                service          TEXT NOT NULL,
                metric           TEXT NOT NULL,
                rule_id          TEXT NOT NULL,
                last_observed_at TEXT NOT NULL,
                abnormal         INTEGER NOT NULL CHECK (abnormal IN (0, 1)),
                streak           INTEGER NOT NULL CHECK (streak >= 0),
                PRIMARY KEY (service, metric, rule_id)
            ) WITHOUT ROWID
            """
        )
        db.commit()


def _timestamp(instant: datetime) -> str:
    # 模型已统一成 UTC。固定微秒位数后，文本顺序与时间顺序一致。
    return instant.isoformat(timespec="microseconds")


def save_sample(sample: MetricSample) -> bool:
    """只接受该时刻的第一条观测。重复时返回 False，保留原值。"""
    return save_samples([sample])


def save_samples(samples: list[MetricSample]) -> bool:
    """一批观测一起提交。任一主键重复时撤销整批。"""
    if not samples:
        raise ValueError("Expected at least one sample")
    with closing(sqlite3.connect(DB_PATH)) as db:
        cursor = db.executemany(
            """
            INSERT INTO metric_samples (service, metric, observed_at, value)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (service, metric, observed_at) DO NOTHING
            """,
            [(s.service, s.metric, _timestamp(s.observed_at), s.value) for s in samples],
        )
        if cursor.rowcount != len(samples):
            db.rollback()
            return False
        db.commit()
        return True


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


def detect_pending(query: DetectionQuery) -> list[Detection]:
    """同一写事务读取上次进度、判断新样本、保存进度，防止并发重复计数。"""
    key = (query.service, "error_rate", RULE_ID)
    with closing(sqlite3.connect(DB_PATH)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        state = db.execute(
            """
            SELECT last_observed_at, abnormal, streak FROM detection_state
            WHERE service = ? AND metric = ? AND rule_id = ?
            """,
            key,
        ).fetchone()

        # 首次检测从最早的样本开始。之后只处理严格晚于上次进度的采样。
        last_time, abnormal, streak = state or ("", False, 0)
        # 未来时间的样本先保留，避免提前推进检测进度。
        cutoff = _timestamp(datetime.now(UTC))
        rows = db.execute(
            """
            SELECT service, metric, observed_at, value FROM metric_samples
            WHERE service = ? AND metric = ? AND observed_at > ? AND observed_at <= ?
            ORDER BY observed_at LIMIT ?
            """,
            (query.service, "error_rate", last_time, cutoff, query.limit),
        ).fetchall()

        results = []
        for row in rows:
            sample = MetricSample.model_validate(dict(row))
            result = evaluate(sample, bool(abnormal), streak)
            results.append(result)
            abnormal, streak = result.abnormal, result.streak

        if results:
            db.execute(
                """
                INSERT INTO detection_state
                    (service, metric, rule_id, last_observed_at, abnormal, streak)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (service, metric, rule_id) DO UPDATE SET
                    last_observed_at = excluded.last_observed_at,
                    abnormal = excluded.abnormal,
                    streak = excluded.streak
                """,
                (*key, rows[-1]["observed_at"], abnormal, streak),
            )
        db.commit()
        return results
