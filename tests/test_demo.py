import os

import pytest

from app import demo, storage
from app.inference import ModelConfig
from app.main import app


def test_demo_runs_twice_offline_without_touching_the_original_database(monkeypatch, capsys):
    path = storage.DB_PATH
    path.write_bytes(b"original")
    state = app.state
    monkeypatch.setenv("AIOPS_LITE_REPORTS", "1")
    monkeypatch.setattr(ModelConfig, "from_env", lambda: pytest.fail("Model provider enabled"))

    for _ in range(2):
        demo.main()
        output = capsys.readouterr().out
        assert "未生成新模型报告" in output
        assert "related  latency_ms  420" in output
        assert "首次故障自然恢复 resolved" in output
        assert "related  latency_ms  查空" in output and "previous  error_rate  0.09" in output
        assert "同类历史 #1" in output and "[orders#error_rate]" in output
        assert "已拒绝，执行被拦截" in output and "同一模拟效果 #1" in output
        assert "错误率 2%  open" in output and "错误率 1%  resolved" in output
        assert "两条恢复依据" in output
        assert storage.DB_PATH == path and path.read_bytes() == b"original"
        assert app.state is state and os.environ["AIOPS_LITE_REPORTS"] == "1"


def test_demo_failure_preserves_configuration_and_removes_temporary_database(monkeypatch):
    original = storage.DB_PATH
    state = app.state
    paths = []

    def fail():
        paths.append(storage.DB_PATH)
        return "failed"

    monkeypatch.setattr(demo.worker, "run_once", fail)
    with pytest.raises(RuntimeError, match="Worker failed"):
        demo.main()
    assert storage.DB_PATH == original and not original.exists()
    assert paths[0] != original and not paths[0].parent.exists()
    assert app.state is state and "AIOPS_LITE_REPORTS" not in os.environ
