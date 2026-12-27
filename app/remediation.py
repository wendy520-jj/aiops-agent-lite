"""本机人工操作。唯一效果是一条 SQLite 记录，没有真实重启或脚本执行入口。"""

import argparse
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from pydantic import ValidationError

from app import storage
from app.monitor import RULES
from app.schemas import Investigation, MetricSample

TTL = timedelta(minutes=15)
COMMANDS = ("request", "approve", "reject", "revoke", "execute")


class Refused(ValueError):
    """审批或执行的前置条件未满足。"""


def now_utc() -> datetime:
    return datetime.now(UTC)


def _context(db: sqlite3.Connection, incident_id: int) -> tuple[sqlite3.Row, str]:
    row = db.execute("""
        SELECT i.service, i.metric, i.rule_id, i.opened_at, i.last_observed_at,
               t.attempts, t.evidence, t.investigation, m.value
        FROM incidents i JOIN tasks t ON t.incident_id = i.id
        JOIN metric_samples m ON m.service = i.service AND m.metric = i.metric
                             AND m.observed_at = i.opened_at
        WHERE i.id = ? AND i.status = 'open' AND t.status = 'succeeded'
          AND t.investigation IS NOT NULL
    """, (incident_id,)).fetchone()
    if not row:
        raise Refused("Open incident and completed investigation required")
    try:
        sample = MetricSample.model_validate_json(row["evidence"])
        Investigation.model_validate_json(row["investigation"])
    except ValidationError:
        raise Refused("Invalid investigation record") from None
    if (sample.service != row["service"] or sample.metric != row["metric"]
            or storage._timestamp(sample.observed_at) != row["opened_at"]
            or sample.value != row["value"] or RULES[sample.metric].rule_id != row["rule_id"]):
        raise Refused("Confirmation sample or rule changed")
    # 持续异常会推进 last_observed_at，原始调查未改变时审批依然适用。
    snapshot = [incident_id, row["rule_id"], row["attempts"], row["evidence"], row["investigation"]]
    return row, sha256(json.dumps(snapshot).encode()).hexdigest()


def _request(db: sqlite3.Connection, incident_id: int, now: datetime) -> dict:
    row, digest = _context(db, incident_id)
    if db.execute("SELECT 1 FROM effects WHERE incident_id = ?", (incident_id,)).fetchone():
        raise Refused("Simulation already recorded")
    expires = storage._timestamp(now + TTL)
    cursor = db.execute("""
        INSERT INTO approvals (incident_id, context_hash, requested_at, expires_at)
        VALUES (?, ?, ?, ?)
    """, (incident_id, digest, storage._timestamp(now), expires))
    return {"approval_id": cursor.lastrowid, "incident_id": incident_id, "decision": "pending",
            "service": row["service"], "metric": row["metric"], "action": "simulate_restart",
            "expires_at": expires}


def _execute(db: sqlite3.Connection, ticket: sqlite3.Row, incident: sqlite3.Row, now: str) -> dict:
    # 包括预先提交的未来样本。防止它们在执行之后被误记为恢复证据。
    pending = db.execute("""
        SELECT 1 FROM metric_samples WHERE service = ? AND metric = ? AND observed_at > ? LIMIT 1
    """, (incident["service"], incident["metric"], incident["last_observed_at"])).fetchone()
    if pending or incident["last_observed_at"] > now:
        raise Refused("Process pending observations before execution")
    cursor = db.execute("""
        INSERT INTO effects (incident_id, approval_id, performed_at) VALUES (?, ?, ?)
    """, (ticket["incident_id"], ticket["id"], now))
    return {"effect_id": cursor.lastrowid, "approval_id": ticket["id"],
            "incident_id": ticket["incident_id"], "performed_at": now, "replayed": False}


def _apply(db: sqlite3.Connection, command: str, approval_id: int, now: str) -> dict:
    ticket = db.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
    if not ticket:
        raise Refused("Unknown approval")
    required = "approved" if command in ("execute", "revoke") else "pending"
    if ticket["decision"] != required:
        raise Refused(f"Cannot {command}: expected {required}, found {ticket['decision']}")
    incident_id = ticket["incident_id"]
    effect = db.execute("""
        SELECT id AS effect_id, approval_id, incident_id, performed_at
        FROM effects WHERE incident_id = ?
    """, (incident_id,)).fetchone()
    if effect:
        if command == "execute" and effect["approval_id"] == approval_id:
            return {**dict(effect), "replayed": True}
        raise Refused("Simulation already recorded for this incident")

    if command in ("approve", "execute"):
        if not (ticket["decided_at"] or ticket["requested_at"]) <= now < ticket["expires_at"]:
            raise Refused("Approval outside validity window")
        incident, digest = _context(db, incident_id)
        if digest != ticket["context_hash"]:
            raise Refused("Investigation has changed")
        if command == "execute":
            return _execute(db, ticket, incident, now)

    decision = {"approve": "approved", "reject": "rejected", "revoke": "revoked"}[command]
    if decision == "revoked":
        db.execute("UPDATE approvals SET decision = 'revoked', revoked_at = ? WHERE id = ?",
                   (now, approval_id))
    else:
        db.execute("UPDATE approvals SET decision = ?, decided_at = ? WHERE id = ?",
                   (decision, now, approval_id))
    return {"approval_id": approval_id, "incident_id": incident_id, "decision": decision}


def perform(command: str, target_id: int) -> dict:
    """申请使用故障 ID，其他命令使用审批 ID。取得写锁后才核对时间和状态。"""
    if command not in COMMANDS or not 1 <= target_id <= 2**63 - 1:
        raise Refused("Invalid command or ID")
    with closing(sqlite3.connect(storage.DB_PATH)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("BEGIN IMMEDIATE")
        now = now_utc()
        if command == "request":
            result = _request(db, target_id, now)
        else:
            result = _apply(db, command, target_id, storage._timestamp(now))
        db.commit()
        return result


def history(incident_id: int) -> dict:
    """同一读事务取审批、首次模拟效果及验证所用的两条原始观测。"""
    with closing(sqlite3.connect(storage.DB_PATH)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        approvals = db.execute("""
            SELECT id AS approval_id, action, requested_at, expires_at, decision, decided_at, revoked_at
            FROM approvals WHERE incident_id = ? ORDER BY id
        """, (incident_id,)).fetchall()
        row = db.execute("""
            SELECT id AS effect_id, approval_id, performed_at, first_low_at, verified_at
            FROM effects WHERE incident_id = ?
        """, (incident_id,)).fetchone()
        effect = dict(row) if row else None
        if effect:
            samples = db.execute("""
                SELECT m.service, m.metric, m.observed_at, m.value
                FROM incidents i JOIN metric_samples m ON i.service = m.service AND i.metric = m.metric
                WHERE i.id = ? AND m.observed_at IN (?, ?) ORDER BY m.observed_at
            """, (incident_id, row["first_low_at"], row["verified_at"]))
            effect["samples"] = [dict(sample) for sample in samples]
        return {"incident_id": incident_id, "approvals": [dict(a) for a in approvals], "effect": effect}


def main() -> None:
    parser = argparse.ArgumentParser(description="Review and simulate a local incident restart")
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument("id", type=int, help="request: incident ID. Other commands: approval ID")
    args = parser.parse_args()
    try:
        storage.init_db()
        result = perform(args.command, args.id)
    except (Refused, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
