"""在仓库根目录运行 python -m evaluation。默认只评测本地调查。"""

import argparse
import asyncio
from pathlib import Path
from statistics import mean

from evaluation.batch import run_reports, write_line
from evaluation.runner import run_cases


def summarize(rows):
    summary = {}
    for policy in dict.fromkeys(r["policy"] for r in rows):
        group = [r for r in rows if r["policy"] == policy]
        main = [r for r in group if not r["score"]["control"]]
        controls = [r for r in group if r["score"]["control"]]
        summary[policy] = {
            "tasks": len(group),
            "worker_succeeded": sum(r["outcome"] == "succeeded" for r in group),
            "controls_ok": sum(r["score"]["gate"] for r in controls),
            "ordinary": len(main),
            "ready": sum(r["score"]["gate"] for r in main),
            "tool_calls": sum(len(r["calls"]) for r in main),
            "minimal_path": sum(r["score"]["minimal_path"] for r in main),
            "returned": sum(r["score"]["returned"] for r in main),
            "available": sum(r["score"]["available"] for r in main),
            "retrieval_hit": sum(r["score"]["retrieval_hit"] for r in main),
            "mean_worker_ms": round(mean(r["worker_ms"] for r in main), 3),
        }
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--prepare", action="store_true", help="freeze requests without network access")
    modes.add_argument("--replay", type=Path, help="revalidate recorded responses offline")
    modes.add_argument("--live", type=Path, help="paid run with frozen request file")
    parser.add_argument("--output", type=Path, help="new directory, never overwritten")
    args = parser.parse_args()
    if (args.prepare or args.live) and not args.output:
        parser.error("--output required")
    if args.output:
        args.output.mkdir(parents=True, exist_ok=False)

    rows = list(run_cases())
    if args.output:
        with (args.output / "tasks.jsonl").open("x", encoding="utf-8") as log:
            for row in rows:
                write_line(log, row)
    for policy, result in summarize(rows).items():
        print(policy, result, flush=True)
    if not all(r["score"]["gate"] for r in rows):
        raise SystemExit("Unexpected investigation results")
    if args.prepare or args.live:
        mode = "prepare" if args.prepare else "live"
        name = "requests.jsonl" if args.prepare else "reports.jsonl"
        with (args.output / name).open("x", encoding="utf-8") as log:
            records = asyncio.run(run_reports(rows, mode, log, args.live))
        print(mode, len(records))
    elif args.replay:
        records = asyncio.run(run_reports(rows, "replay", frozen=args.replay))
        print("offline replay matched", len(records))


if __name__ == "__main__":
    main()
