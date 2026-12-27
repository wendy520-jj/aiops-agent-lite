import json
import logging
import os
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from app import runbook, tasks, worker
from app.main import app

URL = "/incidents/1/report"
DRAFT = {
    "hypothesis": "根因待确认。当前没有延迟观测，无法确认下游超时。",
    "next_step": "请订单服务值班工程师按请求编号核对失败环节。",
    "source_id": "orders#error_rate",
    "quote": "按请求编号追踪失败环节",
}
USAGE = {"prompt_tokens": 100, "completion_tokens": 20, "prompt_cache_hit_tokens": 40}


def completion(content=None, finish="stop", usage=USAGE):
    if content is None:
        content = json.dumps(DRAFT, ensure_ascii=False)
    return httpx.Response(200, json={
        "choices": [{"finish_reason": finish, "message": {"content": content}}],
        "usage": usage,
    })


def queue(client, service="orders"):
    for minute, value in enumerate([0.06, 0.07]):
        data = {"metric": "error_rate", "service": service, "value": value,
                "observed_at": f"2020-01-01T10:0{minute}:00Z"}
        assert client.post("/metrics", json=data).status_code == 201
    assert client.post("/detections/run", params={"service": service}).status_code == 200
    assert tasks.get_task(1).status == "queued"


@pytest.fixture
def provider(monkeypatch):
    # 拦截外部 HTTP 传输，保留真实路由、LangGraph、手册、请求构造与响应校验。
    for key in list(os.environ):
        if key.startswith("AIOPS_LLM_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AIOPS_LITE_REPORTS", "1")
    for name, value in {
        "ENDPOINT": "https://api.deepseek.com/chat/completions", "MODEL": "offline",
        "API_KEY": "fixture-only", "INPUT_PRICE": "2", "CACHED_PRICE": "0.04", "OUTPUT_PRICE": "8",
    }.items():
        monkeypatch.setenv(f"AIOPS_LLM_{name}", value)
    service = Mock(return_value=completion())
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(service), **kw))
    return service


def test_disabled_by_default_even_if_credentials_exist(monkeypatch):
    monkeypatch.setenv("AIOPS_LLM_API_KEY", "fixture-only")
    with TestClient(app) as client:
        assert client.post(URL).status_code == 503
        assert app.state.inference is None


def test_full_investigation_then_report_uses_only_saved_observations_and_scoped_passages(provider, caplog):
    caplog.set_level(logging.INFO)
    with TestClient(app) as client:
        queue(client)
        assert worker.run_once() == "succeeded"
        before = client.get("/incidents/1/task").json()
        assert before["lease_until"] is None
        provider.assert_not_called()
        assert client.get(URL).status_code == 405
        response = client.post(URL)
        assert response.status_code == 200
        assert client.get("/incidents/1/task").json() == before
        assert client.get("/incidents/1").json()["status"] == "open"
        manager = app.state.inference
    assert manager.client.is_closed and app.state.inference is None
    provider.assert_called_once()
    request, = provider.call_args.args
    assert request.method == "POST" and str(request.url) == "https://api.deepseek.com/chat/completions"
    assert request.headers["authorization"] == "Bearer fixture-only"
    payload = json.loads(request.content)
    assert payload["model"] == "offline" and payload["max_tokens"] == 512
    assert payload["thinking"] == {"type": "disabled"} and not payload["stream"]
    assert payload["response_format"] == {"type": "json_object"}
    context = json.loads(payload["messages"][1]["content"])
    assert context["alert"] == before["evidence"] and context["alert"]["value"] == 0.07
    assert context["steps"] == before["investigation"]["steps"]
    assert [p["source_id"] for p in context["runbook"]] == ["orders#error_rate"]
    result = response.json()
    assert result["status"] == "needs_review" and result["draft"] == DRAFT
    attempt, = result["trace"]["attempts"]
    assert attempt["estimated_cny"] == pytest.approx(0.0002816)
    assert attempt["usage"]["completion_tokens"] == 20
    assert "needs_review" in caplog.text and "fixture-only" not in caplog.text + response.text
    assert DRAFT["quote"] not in caplog.text


def test_no_call_without_complete_task_or_manual(provider, monkeypatch):
    with TestClient(app) as client:
        assert client.post(URL).status_code == 404
        queue(client)
        assert client.post(URL).status_code == 409
        assert worker.run_once() == "succeeded"
        monkeypatch.setattr(runbook, "search", Mock(return_value=[]))
        assert client.post(URL).status_code == 409
        monkeypatch.setattr(runbook, "search", Mock(side_effect=runbook.RunbookUnavailable()))
        assert client.post(URL).status_code == 503
        provider.assert_not_called()


def test_legacy_evidence_without_steps_cannot_fabricate_a_report(provider):
    with TestClient(app) as client:
        queue(client)
        claim = tasks.claim_next()
        assert tasks.finish(claim, evidence=worker.collect_evidence(1))
        assert client.post(URL).status_code == 409
        provider.assert_not_called()


@pytest.mark.parametrize(("response", "code"), [
    (completion(" "), "invalid_response"),
    (completion(finish="length"), "invalid_response"),
    (completion("not JSON"), "invalid_draft"),
    (completion("{}"), "invalid_draft"),
    (completion(json.dumps(dict(DRAFT, action="repair"))), "invalid_draft"),
    (completion(json.dumps(dict(DRAFT, source_id="billing#error_rate"))), "invalid_citation"),
    (completion(json.dumps(dict(DRAFT, quote="已确认下游超时"))), "invalid_citation"),
    (httpx.Response(429, json={"usage": USAGE, "message": "private-error"}), "http_error"),
])
def test_invalid_output_is_not_returned_or_retried(provider, response, code, caplog):
    provider.return_value = response
    with TestClient(app) as client:
        queue(client)
        assert worker.run_once() == "succeeded"
        before = tasks.get_task(1)
        result = client.post(URL)
        assert result.status_code == 502
        detail = result.json()["detail"]
        assert detail["code"] == code and "draft" not in detail
        assert detail["trace"]["attempts"][0]["usage"]["prompt_tokens"] == 100
        assert "private-error" not in result.text + caplog.text
        assert "fixture-only" not in result.text + caplog.text
        assert tasks.get_task(1) == before
        provider.assert_called_once()


def test_timeout_returns_504_and_missing_usage_is_not_zero(provider):
    provider.side_effect = [httpx.ReadTimeout("private-error"), completion(usage=None)]
    with TestClient(app) as client:
        queue(client)
        assert worker.run_once() == "succeeded"
        response = client.post(URL)
        assert response.status_code == 504
        assert "private-error" not in response.text
        assert provider.call_count == 1
        response = client.post(URL)
        assert response.status_code == 200
        attempt, = response.json()["trace"]["attempts"]
        assert attempt["usage"] is None and attempt["estimated_cny"] is None


def test_recurrence_sends_only_history_ids_and_times_separately_from_evidence(provider):
    with TestClient(app) as client:
        queue(client)
        for minute, value in enumerate([0.01, 0.02, 0.09, 0.11], start=2):
            response = client.post("/metrics", json={
                "service": "orders", "metric": "error_rate", "value": value,
                "observed_at": f"2020-01-01T10:0{minute}:00Z",
            })
            assert response.status_code == 201
        assert client.post("/detections/run", params={"service": "orders"}).status_code == 200
        assert worker.run_once() == worker.run_once() == "succeeded"
        saved = client.get("/incidents/2/task").json()["investigation"]["history"]
        assert saved == [{"id": 1, "opened_at": "2020-01-01T10:01:00Z", "resolved_at": "2020-01-01T10:03:00Z"}]
        assert client.post("/incidents/2/report").status_code == 200

    messages = json.loads(provider.call_args.args[0].content)["messages"]
    context = json.loads(messages[1]["content"])
    assert context["alert"]["value"] == 0.11
    assert context["history"] == saved and "history" in messages[0]["content"]
