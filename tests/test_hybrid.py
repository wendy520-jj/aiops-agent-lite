import asyncio
import json
from functools import partial
from unittest.mock import Mock

import httpx
import pytest

from app.investigation import build_graph
from app.planner import hybrid_plan
from evaluation import batch, hybrid, runner
from evaluation.cases import CASES


@pytest.mark.parametrize(("index", "action", "count", "gate"), [
    (0, "finish", 1, True), (0, "previous", 2, True),
    (2, "finish", 1, False), (2, "previous", 2, True),
    (-2, "finish", 1, True), (-1, "finish", 1, False), (-1, "previous", 2, True),
])
def test_decision_uses_first_result_only(index, action, count, gate):
    case = CASES[index]
    ask = Mock(return_value=json.dumps({"action": action}))
    graph = build_graph(partial(hybrid_plan, ask=ask))
    row = runner.investigate(case, "hybrid", graph=graph)
    assert runner.grade(case, row)["gate"] is gate and len(row["calls"]) == count
    if case.block == "wrong_service":
        ask.assert_not_called()
        return
    ask.assert_called_once()
    messages, = ask.call_args.args
    context = json.loads(messages[1]["content"])
    assert set(context) == {"alert", "related"} and case.name not in str(messages)
    sample = context["related"]["sample"]
    assert (sample["value"] if sample else None) == case.concurrent
    assert context["alert"]["value"] == case.current and context["related"]["remaining"] == 1


@pytest.mark.parametrize("answer", ['{"action":"related"}', '{"action":"fix"}', '{}',
                                    '{"action":"previous","service":"other"}', 'bad json'])
def test_invalid_choice_fails_without_fallback(answer):
    graph = build_graph(partial(hybrid_plan, ask=lambda messages: answer))
    row = runner.investigate(CASES[0], "hybrid", graph=graph)
    assert row["outcome"] == "failed" and row["task"]["investigation"] is None
    assert len(row["calls"]) == 1 and not runner.grade(CASES[0], row)["gate"]


def test_request_limit_and_replay(monkeypatch):
    config = batch.config(False).model_copy(update={"max_tokens": hybrid.MAX_TOKENS})
    data = {"model": batch.MODEL, "choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]}
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=data))
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kwargs: transport)
    record = {}
    assert asyncio.run(hybrid.request([], config, 23, record, None)) == "{}"
    assert "Authorization" not in str(record) and len(record["trace"]["attempts"]) == 1
    assert asyncio.run(hybrid.request([], config, 23, {}, record)) == "{}"
    with pytest.raises(RuntimeError, match="limit"):
        asyncio.run(hybrid.request([], config, 24, {}, record))
