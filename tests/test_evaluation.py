import asyncio
import io
import json
from hashlib import sha256

import httpx
import pytest

from app import storage
from app.monitor import evaluate
from evaluation import batch, runner
from evaluation.__main__ import summarize
from evaluation.cases import CASES


def test_cases_are_distinct_and_each_is_confirmable():
    assert len({c.name for c in CASES}) == len(CASES) == 24
    for case in CASES:
        readings = [p for p in case.observations() if p.metric == case.metric and p.service == case.service]
        prior, current, later = readings[-3:]
        first = evaluate(prior, False, 0)
        assert evaluate(current, first.abnormal, first.streak, prior.observed_at).transition == "confirmed_abnormal"
        assert later.observed_at > current.observed_at
    assert len([c for c in CASES if not c.block]) == 20


def test_two_graphs_trade_observation_coverage_for_queries():
    original = storage.DB_PATH
    case = CASES[0]
    rows = []
    for policy in ("fixed", "dynamic"):
        row = runner.investigate(case, policy)
        row["score"] = runner.grade(case, row)
        rows.append(row)
    fixed, dynamic = rows
    assert original == storage.DB_PATH and not original.exists()
    assert fixed["task"]["evidence"] == dynamic["task"]["evidence"]
    assert fixed["task"]["evidence"]["value"] == .17
    scores = summarize(rows)
    assert scores["fixed"]["returned"] == scores["fixed"]["available"] == 2
    assert scores["dynamic"]["returned"] == scores["dynamic"]["minimal_path"] == 1
    fixed["task"]["investigation"]["steps"][0]["sample"]["value"] = 100
    assert not runner.grade(case, fixed)["gate"]


@pytest.mark.parametrize("case", CASES[-4:], ids=lambda c: c.name)
def test_controls_require_the_intended_failure(case):
    row = runner.investigate(case, "dynamic")
    assert runner.grade(case, row)["gate"]
    row["hits"] = [{"source_id": "wrong"}]
    assert not runner.grade(case, row)["gate"]


def test_preflight_is_offline_and_does_not_leak_labels(monkeypatch, tmp_path):
    case = CASES[1]
    row = runner.investigate(case, "dynamic")
    monkeypatch.setattr(batch, "select_jobs", lambda rows: rows)
    monkeypatch.setattr(batch.ModelConfig, "from_env", lambda: pytest.fail("Read credentials"))
    log = io.StringIO()
    item, = asyncio.run(batch.run_reports([row], "prepare", log))
    assert item["status"] == "prepared"
    body = item["body"]
    content = json.loads(body["messages"][1]["content"])
    assert set(content) == {"alert", "steps", "runbook", "history"}
    assert content["history"][0]["id"] == 1
    assert json.loads(log.getvalue())["case"] == case.name
    assert case.name not in json.dumps(body) and "dynamic" not in json.dumps(body)
    assert "Authorization" not in log.getvalue()
    assert sha256(httpx.Request("POST", batch.ENDPOINT, json=body).content).hexdigest() == item["sha256"]

    saved = tmp_path / "fixture.jsonl"
    item.update(http=200, status="invalid_draft", response={
        "choices": [{"finish_reason": "stop", "message": {"content": "{}"}}],
    })
    saved.write_text(json.dumps(item), "utf-8")
    replay, = asyncio.run(batch.run_reports([row], "replay", frozen=saved))
    assert replay["status"] == "invalid_draft"
    row["task"]["evidence"]["value"] = .12
    with pytest.raises(RuntimeError, match="frozen input"):
        asyncio.run(batch.run_reports([row], "replay", frozen=saved))


def test_no_paid_batch_with_missing_pairs_or_over_budget(monkeypatch):
    with pytest.raises(ValueError, match="Incomplete"):
        batch.select_jobs([])
    request = httpx.Request("POST", batch.ENDPOINT, json={
        "model": batch.MODEL, "max_tokens": 512, "stream": False, "thinking": {"type": "disabled"},
    })
    assert batch.guard(request, None, 40)
    with pytest.raises(ValueError, match="budget"):
        batch.guard(request, None, 41)
    with pytest.raises(ValueError, match="size"):
        batch.guard(httpx.Request("POST", batch.ENDPOINT, content=b"x" * 4097), None, 1)
    monkeypatch.setattr(batch, "CAP", batch.RESERVE - 1)
    with pytest.raises(ValueError, match="budget"):
        batch.guard(request, None, 1)
