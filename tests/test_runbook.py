import pytest
from fastapi.testclient import TestClient

from app import runbook, worker
from app.main import app


@pytest.fixture
def client():
    with TestClient(app) as api:
        for second, value in enumerate([0.06, 0.07]):
            sample = {
                "service": "orders", "metric": "error_rate", "value": value,
                "observed_at": f"2020-01-01T10:0{second}:00Z",
            }
            assert api.post("/metrics", json=sample).status_code == 201
        assert api.post("/detections/run").json()[-1]["transition"] == "confirmed_abnormal"
        yield api


def test_default_query_uses_incident_and_does_not_change_task(client):
    before = client.get("/incidents/1/task").json()
    response = client.get("/incidents/1/runbook")
    assert response.status_code == 200
    hit, = response.json()
    assert hit["source_id"] == "orders#error_rate"
    assert hit["title"] == "订单错误率"
    assert hit["text"].startswith("按接口核对失败请求数")
    assert hit["text"] in runbook.BOOK.read_text(encoding="utf-8")
    assert client.get("/incidents/1/task").json() == before
    assert client.get("/incidents/1").json()["status"] == "open"
    assert worker.run_once() == "succeeded"
    finished = client.get("/incidents/1/task").json()
    assert [s["remaining"] for s in finished["investigation"]["steps"]] == [1, 0]
    assert client.get("/incidents/1/runbook", params={"q": "下游超时"}).status_code == 200
    assert client.get("/incidents/1/task").json() == finished


@pytest.mark.parametrize(("q", "first"), [
    ("错误率", "error_rate"), ("下游超时", "latency_ms"),
    ("CPU", "cpu_percent"), ("内存使用率", "memory_percent"),
    ("连接池", "db_connections"), ("LATENCY_MS", "latency_ms"),
    ("error_rate", "error_rate"), ("cpu_percent", "cpu_percent"),
    ("memory_percent", "memory_percent"), ("db_connections", "db_connections"),
])
def test_runbook_ranks_relevant_section_first(q, first):
    hits = runbook.search("orders", q)
    assert hits[0].source_id == f"orders#{first}"


def test_service_scope_and_missing_evidence(client):
    assert runbook.search("billing", "对账任务")[0].source_id == "billing#error_rate"
    assert runbook.search("unknown", "错误率") == []
    assert runbook.search("orders", "error") == []
    response = client.get("/incidents/1/runbook", params={"q": "对账任务"})
    assert response.status_code == 200 and response.json() == []
    assert client.get("/incidents/1/runbook?service=billing").status_code == 422
    assert client.get("/incidents/2/runbook").status_code == 404


def test_query_is_bounded_and_fts_operators_are_not_commands(client):
    url = "/incidents/1/runbook"
    for q in ["  ", "x" * 81]:
        assert client.get(url, params={"q": q}).status_code == 422
    response = client.get(url, params={"q": '" OR NOT (*)'})
    assert response.status_code == 200 and response.json() == []
    response = client.get(url, params={"q": "错误率 延迟 CPU 内存 连接池"})
    assert len(response.json()) == 3
    assert all(hit["source_id"].startswith("orders#") for hit in response.json())


def test_citation_requires_both_retrieved_source_and_original_words():
    hits = runbook.search("orders", "下游超时")
    quote = "按请求编号核对依赖耗时和超时记录"
    assert runbook.check_citation(hits, "orders#latency_ms", quote)
    assert not runbook.check_citation(hits, "orders#error_rate", quote)
    assert not runbook.check_citation(hits, "orders#latency_ms", "已确认下游超时")
    assert not runbook.check_citation(hits, "orders#latency_ms", " ")
    assert not runbook.check_citation([], "orders#latency_ms", quote)


def test_ties_use_source_id_and_other_services_do_not_affect_ranking(tmp_path, monkeypatch):
    book = tmp_path / "book.md"
    book.write_text(
        "## orders z 排查\n错误记录\n## billing a 排查\n错误记录\n## orders a 排查\n错误记录",
        encoding="utf-8",
    )
    monkeypatch.setattr(runbook, "BOOK", book)
    assert [p.source_id for p in runbook.search("orders", "错误")] == ["orders#a", "orders#z"]


@pytest.mark.parametrize("content", [
    None, "", "## orders a 标题\n", "## orders a 一\n内容\n## orders a 二\n内容",
])
def test_missing_or_invalid_book_is_not_a_search_miss(client, tmp_path, monkeypatch, content):
    book = tmp_path / "book.md"
    if content is not None:
        book.write_text(content, encoding="utf-8")
    monkeypatch.setattr(runbook, "BOOK", book)
    response = client.get("/incidents/1/runbook")
    assert response.status_code == 503
    assert response.json() == {"detail": "Runbook unavailable"}
