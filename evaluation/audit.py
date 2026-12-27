"""只读核算首批归档成绩。人工式逐条语义判读来自 review.csv，不能由哈希代替。"""

import csv
import json
from hashlib import sha256
from pathlib import Path
from statistics import mean

from app import runbook
from app.reports import Draft
from evaluation.batch import read_rows, select_jobs
from evaluation.cases import CASES
from evaluation.runner import grade

ARCHIVE = Path(__file__).resolve().parents[1] / "versions" / "018-release"
DIMENSIONS = ("facts", "boundary", "citation", "handoff")


def read_audit(folder=ARCHIVE):
    rows = read_rows(folder / "tasks.jsonl")
    cases = {case.name: case for case in CASES}
    for row in rows:
        if grade(cases[row["case"]], row) != row["score"]:
            raise ValueError("Investigation result no longer matches its score")
    records = read_rows(folder / "reports.jsonl")
    with (folder / "review.csv").open(encoding="utf-8", newline="") as f:
        reviews = list(csv.DictReader(f))
    for row, record, review in zip(select_jobs(rows), records, reviews, strict=True):
        if any(row[k] != record[k] or row[k] != review[k] for k in ("case", "policy")):
            raise ValueError("Unpaired result")
        digest = sha256(json.dumps(record, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if digest != review["sha256"] or any(review[k] not in ("0", "1") for k in DIMENSIONS):
            raise ValueError("Original response or review binding changed")
        body = record["body"]
        raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
        if sha256(raw).hexdigest() != record["sha256"]:
            raise ValueError("Request differs from saved digest")
        context = json.loads(body["messages"][1]["content"])
        trace = row["task"]["investigation"]
        if (context["alert"] != row["task"]["evidence"] or context["steps"] != trace["steps"]
                or context.get("history", []) != trace["history"] or context["runbook"] != row["hits"]):
            raise ValueError("Model evidence differs from the saved investigation")
        attempt, = record["trace"]["attempts"]
        if record["status"] == "needs_review":
            draft = Draft.model_validate_json(record["response"]["choices"][0]["message"]["content"])
            hits = [runbook.Passage.model_validate(p) for p in row["hits"]]
            if not runbook.check_citation(hits, draft.source_id, draft.quote):
                raise ValueError("Quotation not found")
        yield record, attempt, review


def summarize_reviews(audit):
    results = {}
    for policy in ("fixed", "dynamic"):
        group = [(r, a, v) for r, a, v in audit if r["policy"] == policy]
        accepted = [r["status"] == "needs_review" and all(v[k] == "1" for k in DIMENSIONS)
                    for r, _, v in group]
        fees = [a["estimated_cny"] for _, a, _ in group]
        results[policy] = {
            "reports": len(group),
            "formatted_and_quoted": sum(r["status"] == "needs_review" for r, _, _ in group),
            **{k: sum(int(v[k]) for _, _, v in group) for k in DIMENSIONS},
            "accepted": sum(accepted),
            "failed": [r["case"] for (r, _, _), passed in zip(group, accepted) if not passed],
            "mean_model_ms": round(mean(r["trace"]["elapsed_ms"] for r, _, _ in group), 3),
            "input": sum(a["usage"]["prompt_tokens"] for _, a, _ in group),
            "output": sum(a["usage"]["completion_tokens"] for _, a, _ in group),
            "peak_cny": None if None in fees else round(sum(fees), 10),
        }
    return results


if __name__ == "__main__":
    print(json.dumps(summarize_reviews(list(read_audit())), ensure_ascii=False, indent=2))
