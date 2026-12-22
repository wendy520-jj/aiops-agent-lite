"""SQLite 调查队列。每次领取都会生成新的尝试编号。"""

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from time import time
from typing import Literal

from pydantic import BaseModel

from app import storage
from app.schemas import Investigation, MetricSample

LEASE_SECONDS = 30
MAX_ATTEMPTS = 3


class Task(BaseModel):
    incident_id: int
    status: Literal["queued", "running", "succeeded", "failed", "cancelled"]
    attempts: int
    lease_until: datetime | None
    evidence: MetricSample | None
    investigation: Investigation | None
    error: str | None


@dataclass(frozen=True)
class Claim:
    incident_id: int
    attempt: int


def get_task(incident_id: int) -> Task | None:
    with closing(sqlite3.connect(storage.DB_PATH)) as db:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT * FROM tasks WHERE incident_id = ?", (incident_id,)).fetchone()
    if row is None:
        return None
    data = dict(row)
    for field in ("evidence", "investigation"):
        if data[field] is not None:
            data[field] = json.loads(data[field])
    return Task.model_validate(data)


def claim_next() -> Claim | None:
    """先取得写锁，再按事件 ID 领取一条排队或租约过期的任务。"""
    with closing(sqlite3.connect(storage.DB_PATH)) as db:
        db.execute("BEGIN IMMEDIATE")
        now = time()
        db.execute("""
            UPDATE tasks SET status = 'failed', lease_until = NULL, error = 'lease_expired'
            WHERE status = 'running' AND lease_until <= ? AND attempts >= ?
        """, (now, MAX_ATTEMPTS))
        row = db.execute("""
            SELECT incident_id, attempts FROM tasks
            WHERE status = 'queued' OR (status = 'running' AND lease_until <= ?)
            ORDER BY incident_id LIMIT 1
        """, (now,)).fetchone()
        if row is None:
            db.commit()
            return None

        incident_id, attempts = row
        db.execute("""
            UPDATE tasks SET status = 'running', attempts = attempts + 1, lease_until = ?
            WHERE incident_id = ?
        """, (now + LEASE_SECONDS, incident_id))
        db.commit()
        return Claim(incident_id, attempts + 1)


def finish(
    claim: Claim, *, evidence: MetricSample | None = None,
    investigation: Investigation | None = None, error: str | None = None,
) -> bool:
    """只接受当前且未过期的领取者提交的成功或失败结果。"""
    if (evidence is None) == (error is None):
        raise ValueError("Supply either evidence or an error")
    if investigation is not None and evidence is None:
        raise ValueError("Investigation requires confirmation evidence")
    status = "failed" if error is not None else "succeeded"
    payload = evidence.model_dump_json() if evidence is not None else None
    trace = investigation.model_dump_json() if investigation is not None else None
    with closing(sqlite3.connect(storage.DB_PATH)) as db:
        db.execute("BEGIN IMMEDIATE")
        cursor = db.execute("""
            UPDATE tasks SET status = ?, lease_until = NULL, evidence = ?, investigation = ?, error = ?
            WHERE incident_id = ? AND status = 'running' AND attempts = ? AND lease_until > ?
        """, (status, payload, trace, error, claim.incident_id, claim.attempt, time()))
        db.commit()
        return cursor.rowcount == 1


def cancel(incident_id: int) -> bool:
    with closing(sqlite3.connect(storage.DB_PATH)) as db:
        cursor = db.execute("""
            UPDATE tasks SET status = 'cancelled', lease_until = NULL
            WHERE incident_id = ? AND status IN ('queued', 'running')
        """, (incident_id,))
        db.commit()
        return cursor.rowcount == 1
