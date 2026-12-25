import pytest

from app import storage


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    """旧接口的 TestClient 也会执行建表，所有测试都使用独立的临时库。"""
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.db")
    monkeypatch.delenv("AIOPS_LITE_REPORTS", raising=False)
