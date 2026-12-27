"""故障事件的生命周期。所有写操作都使用检测器传入的同一事务。"""

import sqlite3
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.monitor import Detection
from app.schemas import MetricName, MetricSeries

IncidentStatus = Literal["open", "resolved"]


class Incident(MetricSeries):
    id: int
    rule_id: str
    status: IncidentStatus
    opened_at: datetime | None
    last_observed_at: datetime
    resolved_at: datetime | None


class IncidentQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    service: str | None = Field(default=None, min_length=1, max_length=50)
    metric: MetricName | None = None
    status: IncidentStatus | None = None
    limit: int = Field(default=100, ge=1, le=500)


def init_incidents(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS incidents (
            id                INTEGER PRIMARY KEY,
            service           TEXT NOT NULL,
            metric            TEXT NOT NULL,
            rule_id           TEXT NOT NULL,
            status            TEXT NOT NULL DEFAULT 'open',
            opened_at         TEXT,
            last_observed_at  TEXT NOT NULL,
            resolved_at       TEXT,
            CHECK (opened_at IS NULL OR opened_at <= last_observed_at),
            CHECK ((status = 'open' AND resolved_at IS NULL)
                OR (status = 'resolved' AND resolved_at IS NOT NULL
                    AND resolved_at = last_observed_at))
        )
    """)
    # 三列共同组成故障指纹。历史事件不占用活动事件的唯一名额。
    db.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS one_open_incident
        ON incidents (service, metric, rule_id) WHERE status = 'open'
    """)
    # 旧版只有检测进度，无法从最后一次观测反推首次确认时间。
    db.execute("""
        INSERT INTO incidents (service, metric, rule_id, last_observed_at)
        SELECT service, metric, rule_id, last_observed_at
        FROM detection_state WHERE abnormal = 1
        ON CONFLICT (service, metric, rule_id) WHERE status = 'open' DO NOTHING
    """)


def record_detection(
    db: sqlite3.Connection, result: Detection, previous_at: datetime | None = None
) -> None:
    """按采集顺序处理一次判断，保留同批次内的恢复和复发。"""
    fingerprint = (result.service, result.metric, result.rule_id)
    observed_at = result.observed_at.isoformat(timespec="microseconds")

    if result.transition == "confirmed_abnormal":
        cursor = db.execute("""
            INSERT INTO incidents (service, metric, rule_id, opened_at, last_observed_at)
            VALUES (?, ?, ?, ?, ?)
        """, (*fingerprint, observed_at, observed_at))
        # 与故障单和检测进度一起提交，不能在这里提前 commit。
        db.execute("INSERT INTO tasks (incident_id) VALUES (?)", (cursor.lastrowid,))
    elif result.abnormal or result.transition == "confirmed_recovery":
        # 第一次低值仍处于异常中。只有检测器确认恢复才关闭事件。
        status = "open" if result.abnormal else "resolved"
        resolved_at = None if result.abnormal else observed_at
        if status == "resolved":
            # 取检测器实际使用的前一条时间，迟到补录不能改变这对依据。
            db.execute("""
                UPDATE effects SET first_low_at = ?, verified_at = ?
                WHERE verified_at IS NULL AND incident_id IN (
                    SELECT id FROM incidents
                    WHERE service = ? AND metric = ? AND rule_id = ? AND status = 'open'
                )
            """, (previous_at.isoformat(timespec="microseconds") if previous_at else None,
                  observed_at, *fingerprint))
        cursor = db.execute("""
            UPDATE incidents SET last_observed_at = ?, status = ?, resolved_at = ?
            WHERE service = ? AND metric = ? AND rule_id = ? AND status = 'open'
        """, (observed_at, status, resolved_at, *fingerprint))
        if cursor.rowcount != 1:
            raise RuntimeError("Active incident missing for abnormal detection state")
