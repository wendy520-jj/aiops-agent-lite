"""串行对照。只给混合组的第二步调用模型，不生成报告。"""

import argparse
import asyncio
import json
from functools import partial
from pathlib import Path

import httpx

from app.inference import InferenceError, InferenceManager
from app.investigation import build_graph
from app.planner import hybrid_plan
from evaluation import batch, runner
from evaluation.__main__ import summarize
from evaluation.cases import CASES

MAX_CALLS = 23  # 首次查询返回错误服务的 F01 在选择前就会失败
MAX_TOKENS = 64


async def request(messages, config, number, record, replay):
    async def before(req):
        if record or number > MAX_CALLS:
            raise RuntimeError("Planner call limit reached")
        digest = replay["sha256"] if replay is not None else None
        record["sha256"] = batch.guard(req, digest, number, max_tokens=MAX_TOKENS)
        record["body"] = json.loads(req.content)

    async def after(response):
        if response.is_success:
            await response.aread()
            data = response.json()
            record["response"] = {k: data[k] for k in ("model", "choices", "usage") if k in data}

    if replay is None:
        transport = httpx.AsyncHTTPTransport(retries=0, trust_env=False)
    else:
        transport = httpx.MockTransport(lambda req: httpx.Response(200, json=replay["response"]))
    async with httpx.AsyncClient(trust_env=False, transport=transport,
                                 event_hooks={"request": [before], "response": [after]}) as client:
        try:
            answer, trace = await InferenceManager(config, client).generate(messages, retry=False)
        except InferenceError as exc:
            record["trace"] = exc.trace.model_dump()
            raise
        record["trace"] = trace.model_dump()
        return answer


def compare(*, archive=None, output=None):
    if (archive is None) == (output is None):
        raise ValueError("Choose replay or a new live log")
    config = batch.config(archive is None).model_copy(update={"max_tokens": MAX_TOKENS})
    rows = list(runner.run_cases())
    if not all(r["score"]["gate"] for r in rows):
        raise RuntimeError("Baseline failed")
    if output:
        for row in rows:
            batch.write_line(output, row)
    calls = 0

    def ask(messages):
        nonlocal calls
        calls += 1
        return asyncio.run(request(messages, config, calls, record, replay))

    graph = build_graph(partial(hybrid_plan, ask=ask))
    for case in CASES:
        record = {}
        replay = None if archive is None else archive[case.name]
        if archive is not None and not isinstance(replay, dict):
            raise ValueError("Missing planner record")
        row = runner.investigate(case, "hybrid", graph=graph)
        row["score"] = runner.grade(case, row)
        row["planner"] = record
        rows.append(row)
        if output:
            batch.write_line(output, row)
        if replay is not None and any(record.get(k) != replay.get(k) for k in ("sha256", "body")):
            raise RuntimeError("Planner request changed")
        if row["task"]["error"] == "ToolResultError" and not record:
            continue
        if "trace" not in record:
            raise RuntimeError(f"No completed planner attempt at {case.name}")
        attempt, = record["trace"]["attempts"]
        usage = attempt["usage"]
        if (attempt["error"] or record.get("response", {}).get("model") != batch.MODEL
                or not usage or usage["prompt_tokens"] > 8192 or usage["completion_tokens"] > MAX_TOKENS
                or attempt["estimated_cny"] is None):
            raise RuntimeError(f"Stop at {case.name}: check model, usage or transport")
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--replay", type=Path, help="offline comparison using saved planner responses")
    mode.add_argument("--live", type=Path, help="paid comparison, write to a new JSONL file")
    args = parser.parse_args()
    if args.live:
        with args.live.open("x", encoding="utf-8") as log:
            rows = compare(output=log)
    else:
        saved = batch.read_rows(args.replay)
        rows = compare(archive={r["case"]: r["planner"] for r in saved if r["policy"] == "hybrid"})
        for old, new in zip(saved, rows, strict=True):
            if any(old[k] != new[k] for k in ("case", "policy", "calls", "task", "hits", "score", "outcome")):
                raise RuntimeError(f"Replay changed at {new['case']}")
    for policy, result in summarize(rows).items():
        print(policy, result)


if __name__ == "__main__":
    main()
