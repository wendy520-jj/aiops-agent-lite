"""在与 API 相同的工作目录运行 python -m app.worker [--once]。"""

import argparse
import sqlite3
from contextlib import closing
from time import sleep

from app import storage, tasks
from app.investigation import investigate
from app.schemas import MetricSample


def collect_evidence(incident_id: int) -> MetricSample:
    """只取确认故障时的原始样本，不能用后来的值替代。"""
    with closing(sqlite3.connect(storage.DB_PATH)) as db:
        db.row_factory = sqlite3.Row
        row = db.execute("""
            SELECT m.service, m.metric, m.observed_at, m.value
            FROM incidents AS i JOIN metric_samples AS m
              ON m.service = i.service AND m.metric = i.metric AND m.observed_at = i.opened_at
            WHERE i.id = ?
        """, (incident_id,)).fetchone()
    if row is None:
        raise LookupError("Missing confirmation sample")
    return MetricSample.model_validate(dict(row))


def run_once() -> str:
    claim = tasks.claim_next()
    if claim is None:
        return "idle"

    # 领取已提交。调查期间不持有 SQLite 写锁。
    try:
        evidence = collect_evidence(claim.incident_id)
        investigation = investigate(evidence)
        investigation.history = storage.recall_history(claim.incident_id)
    except Exception as exc:
        saved = tasks.finish(claim, error=type(exc).__name__)
        return "failed" if saved else "discarded"

    saved = tasks.finish(claim, evidence=evidence, investigation=investigation)
    return "succeeded" if saved else "discarded"


def main() -> None:
    parser = argparse.ArgumentParser(description="Collect incident confirmation samples")
    parser.add_argument("--once", action="store_true", help="poll once and exit")
    args = parser.parse_args()
    storage.init_db()
    while True:
        outcome = run_once()
        if args.once or outcome != "idle":
            print(outcome, flush=True)
        if args.once:
            if outcome in ("failed", "discarded"):
                raise SystemExit(1)
            return
        if outcome == "idle":
            sleep(1)


if __name__ == "__main__":
    main()
