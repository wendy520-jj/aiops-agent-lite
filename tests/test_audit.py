import json
import shutil

import pytest

from evaluation.audit import ARCHIVE, read_audit, summarize_reviews


def test_frozen_review_preserves_both_successes_and_failures():
    scores = summarize_reviews(list(read_audit()))
    for group in scores.values():
        assert group["accepted"] + len(group["failed"]) == group["reports"] == 20
        assert 0 < group["accepted"] < group["formatted_and_quoted"]
        assert group["input"] > 0 and group["output"] > 0
        assert group["peak_cny"] > 0
    assert "E01" in scores["dynamic"]["failed"]
    assert "M03" in scores["fixed"]["failed"]


def test_changed_model_output_invalidates_old_review(tmp_path):
    for name in ("tasks.jsonl", "reports.jsonl", "review.csv"):
        shutil.copyfile(ARCHIVE / name, tmp_path / name)
    path = tmp_path / "reports.jsonl"
    lines = path.read_text("utf-8").splitlines()
    row = json.loads(lines[0])
    row["response"]["choices"][0]["message"]["content"] = "{}"
    lines[0] = json.dumps(row, ensure_ascii=False)
    path.write_text("\n".join(lines), "utf-8")
    with pytest.raises(ValueError, match="binding changed"):
        list(read_audit(tmp_path))
