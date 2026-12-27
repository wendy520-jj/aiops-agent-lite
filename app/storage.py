"""SQLite 持久化。每次操作只在当前线程打开一个短连接。"""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from app import sandbox
from app.incidents import Incident, IncidentQuery, init_incidents, record_detection
from app.monitor import RULES, Detection, DetectionQuery, evaluate
from app.schemas import MetricName, MetricQuery, MetricSample, PastIncident

DB_PATH = Path("aiops-lite.db")


def init_db() -> None:
    with closing(sqlite3.connect(DB_PATH)) as db:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("BEGIN IMMEDIATE")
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
        init_incidents(db)
        init_tasks(db)
        init_remediation(db)
        db.commit()


def init_tasks(db: sqlite3.Connection) -> None:
    """一张故障单对应一个调查任务。旧库只补有确认时间的活动事件。"""
    db.execute("""
        CREATE TABLE IF NOT EXISTS tasks (
            incident_id  INTEGER PRIMARY KEY REFERENCES incidents(id),
            status       TEXT NOT NULL DEFAULT 'queued'
                         CHECK (status IN ('queued','running','succeeded','failed','cancelled')),
            attempts     INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
            lease_until  REAL,
            evidence     TEXT,
            investigation TEXT,
            error        TEXT,
            CHECK ((status = 'running') = (lease_until IS NOT NULL)),
            CHECK ((status = 'succeeded') = (evidence IS NOT NULL)),
            CHECK ((status = 'failed') = (error IS NOT NULL))
        )
    """)
    # v0.7 的已完成任务保留确认样本，不补造调查记录。
    columns = {row[1] for row in db.execute("PRAGMA table_info(tasks)")}
    if "investigation" not in columns:
        db.execute("ALTER TABLE tasks ADD COLUMN investigation TEXT")
    db.execute("""
        INSERT INTO tasks (incident_id)
        SELECT id FROM incidents WHERE status = 'open' AND opened_at IS NOT NULL
        ON CONFLICT (incident_id) DO NOTHING
    """)


def init_remediation(db: sqlite3.Connection) -> None:
    """只能模拟一种动作。一个故障可有多张审批单，但只允许一次效果。"""
    db.execute("""
        CREATE TABLE IF NOT EXISTS approvals (
            id INTEGER PRIMARY KEY,
            incident_id INTEGER NOT NULL REFERENCES tasks(incident_id),
            action TEXT NOT NULL DEFAULT 'simulate_restart' CHECK (action = 'simulate_restart'),
            context_hash TEXT NOT NULL,
            requested_at TEXT NOT NULL,
            expires_at TEXT NOT NULL CHECK (expires_at > requested_at),
            decision TEXT NOT NULL DEFAULT 'pending'
                CHECK (decision IN ('pending','approved','rejected','revoked')),
            decided_at TEXT,
            revoked_at TEXT,
            CHECK ((decision = 'pending') = (decided_at IS NULL)),
            CHECK ((decision = 'revoked') = (revoked_at IS NOT NULL)),
            UNIQUE (incident_id, id)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS effects (
            id INTEGER PRIMARY KEY,
            incident_id INTEGER NOT NULL UNIQUE,
            approval_id INTEGER NOT NULL,
            performed_at TEXT NOT NULL,
            first_low_at TEXT,
            verified_at TEXT,
            FOREIGN KEY (incident_id, approval_id) REFERENCES approvals(incident_id, id),
            CHECK ((first_low_at IS NULL AND verified_at IS NULL) OR
                   (first_low_at IS NOT NULL AND verified_at IS NOT NULL
                    AND performed_at < first_low_at AND first_low_at < verified_at))
        )
    """)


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


def lookup_sample(
    anchor: MetricSample, metric: MetricName, *, previous: bool
) -> MetricSample | None:
    """限定在告警服务。只取确认时刻的观测，或严格早于它的最近一条。"""
    row = sandbox.lookup(
        DB_PATH, anchor.service, metric, _timestamp(anchor.observed_at), previous=previous
    )
    return MetricSample.model_validate(row) if row is not None else None


def recall_history(incident_id: int) -> list[PastIncident]:
    """本次故障确认之前已恢复的同指纹事件，最近三次。"""
    with closing(sqlite3.connect(DB_PATH)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("""
            SELECT past.id, past.opened_at, past.resolved_at
            FROM incidents AS current JOIN incidents AS past
              ON past.service = current.service AND past.metric = current.metric
             AND past.rule_id = current.rule_id
            WHERE current.id = ? AND past.status = 'resolved'
              AND past.opened_at IS NOT NULL AND past.resolved_at < current.opened_at
            ORDER BY past.resolved_at DESC, past.id DESC LIMIT 3
        """, (incident_id,)).fetchall()
    return [PastIncident.model_validate(dict(row)) for row in rows]


def detect_pending(query: DetectionQuery) -> list[Detection]:
    """同一写事务读取上次进度、判断新样本、保存进度，防止并发重复计数。"""
    metrics = list(RULES) if query.metric == "all" else [query.metric]
    with closing(sqlite3.connect(DB_PATH)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("BEGIN IMMEDIATE")
        # 未来时间的样本先保留，避免提前推进检测进度。
        cutoff = _timestamp(datetime.now(UTC))
        states = {}
        rows = []
        for metric in metrics:
            key = (query.service, metric, RULES[metric].rule_id)
            state = db.execute(
                """
                SELECT last_observed_at, abnormal, streak FROM detection_state
                WHERE service = ? AND metric = ? AND rule_id = ?
                """,
                key,
            ).fetchone()
            # 首次检测从最早的样本开始。之后只处理严格晚于上次进度的采样。
            last_time, abnormal, streak = state or ("", False, 0)
            previous_at = datetime.fromisoformat(last_time) if last_time else None
            if abnormal:
                effect = db.execute("""
                    SELECT e.performed_at FROM incidents i JOIN effects e ON e.incident_id = i.id
                    WHERE i.service = ? AND i.metric = ? AND i.rule_id = ? AND i.status = 'open'
                """, key).fetchone()
                if effect and last_time <= effect[0]:
                    # 效果前的一次低值不能和效果后的样本凑成连续恢复。
                    last_time, streak, previous_at = effect[0], 0, None
            states[metric] = (bool(abnormal), streak, previous_at)
            rows.extend(db.execute(
                """
                SELECT service, metric, observed_at, value FROM metric_samples
                WHERE service = ? AND metric = ? AND observed_at > ? AND observed_at <= ?
                ORDER BY observed_at LIMIT ?
                """,
                (query.service, metric, last_time, cutoff, query.limit),
            ))

        # 每项最多读一页，再合并为一页。同一时刻按指标名排序，未返回的行不推进进度。
        rows.sort(key=lambda row: (row["observed_at"], row["metric"]))
        results = []
        latest = {}
        for row in rows[:query.limit]:
            sample = MetricSample.model_validate(dict(row))
            abnormal, streak, previous_at = states[sample.metric]
            result = evaluate(sample, abnormal, streak, previous_at)
            record_detection(db, result, previous_at)
            results.append(result)
            states[sample.metric] = (result.abnormal, result.streak, sample.observed_at)
            latest[sample.metric] = result

        for result in latest.values():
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
                (
                    result.service, result.metric, result.rule_id,
                    _timestamp(result.observed_at), result.abnormal, result.streak,
                ),
            )
        db.commit()
        return results


def list_incidents(query: IncidentQuery) -> list[Incident]:
    sql = """
        SELECT * FROM incidents
        WHERE (:service IS NULL OR service = :service)
          AND (:metric IS NULL OR metric = :metric)
          AND (:status IS NULL OR status = :status)
        ORDER BY last_observed_at DESC, id DESC LIMIT :limit
    """
    with closing(sqlite3.connect(DB_PATH)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(sql, query.model_dump()).fetchall()
    return [Incident.model_validate(dict(row)) for row in rows]


def get_incident(incident_id: int) -> Incident | None:
    with closing(sqlite3.connect(DB_PATH)) as db:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
    return Incident.model_validate(dict(row)) if row is not None else None
