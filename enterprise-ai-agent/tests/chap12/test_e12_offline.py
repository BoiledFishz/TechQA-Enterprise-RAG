"""E12 offline analysis: `m` counts evidence passages, not distinct documents."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from evaluation import chap12_e12_offline as e12


def test_position_counts_passages_of_the_same_document(tmp_path: Path,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    evidence = [{"source_id": f"S{i}", "doc": d, "tokens": 1, "relevance": 0.9}
                for i, d in enumerate(["a", "a", "G"], 1)]  # G: third passage, second document
    run: dict[str, Any] = {"task_id": "T", "type": "explain", "error": None,
                           "score": {"correct": False, "gold_cited": False}}
    trace = {"task_id": "T", "layers": {"retrieval": {"query": "q"}, "selector": {"selected": []},
                                        "rag": {"evidence": evidence}}}
    (tmp_path / "r").mkdir()
    (tmp_path / "r/runs.jsonl").write_text(json.dumps(run), "utf-8")
    (tmp_path / "r/traces.jsonl").write_text(json.dumps(trace), "utf-8")
    monkeypatch.setattr(e12, "RESULTS", tmp_path)
    gold = {"T": {"answerable": "Y", "document": "G"}}
    result = e12.analyse("r", gold)
    assert result["ceiling_by_m"] == {1: 0, 2: 0, 3: 1, 8: 1}
    assert e12.bounds_c("r", gold)["m=2"]["best_case_correct"] == 0
