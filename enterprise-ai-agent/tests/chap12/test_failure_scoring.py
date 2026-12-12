"""Experiment A: a failed run must stay in the denominator as a wrong answer."""

from pathlib import Path
from typing import Any

import pytest

from evaluation.chap12_eval import Scorer, metric


@pytest.mark.parametrize("kind", ["explain", "explain_and_data"])
@pytest.mark.parametrize(("status", "cap", "published", "expected"), [
    ("timeout", False, False, False),
    ("failed", False, False, False),
    ("failed", True, False, False),
    ("no_data", True, False, False),
    ("no_data", False, False, True),
    ("completed", False, True, False),
    ("completed", False, False, True),
])
def test_unanswerable(sample_index: Path, kind: str, status: str, cap: bool,
                      published: bool, expected: bool) -> None:
    scorer = Scorer(sample_index, {"n": {"answerable": "N"}})
    task = {"task_id": "n", "type": kind}
    record: dict[str, Any] = {"status": status, "published": published, "hit_cap": cap}
    if kind == "explain_and_data":
        # A valid data result must not turn a failed explanation into a success.
        record["data"] = {"operation": "count_documents", "product_id": "absent", "count": 0}
    score = scorer.score(task, record)
    assert score["n_refuse"] is expected
    assert score["rag_correct"] is expected
    assert score["correct"] is expected


def test_timeout_stays_in_denominator(sample_index: Path) -> None:
    scorer = Scorer(sample_index, {key: {"answerable": "N"} for key in ("a", "b")})
    rows = []
    for key, status in (("a", "no_data"), ("b", "timeout")):
        task = {"task_id": key, "type": "explain"}
        score = scorer.score(task, {"status": status, "published": False})
        rows.append({"task_id": key, "score": score})
    for name in ("n_refuse", "correct"):
        assert metric(rows, name)["mean"] == 0.5
