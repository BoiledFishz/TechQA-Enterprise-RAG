"""The fault drill itself, plus the paths it does not reach."""

from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path
from typing import Any

import pytest

from agents.chap12.budget import BudgetedEmbedder
from agents.chap12.db_worker import DatabaseQueryWorker
from agents.chap12.product_pick import ProductPicker
from evaluation.chap12_fault_drill import FAULTS, RESULTS, drill
from models.errors import DependencyUnavailable
from tests.chap12.conftest import context


def test_every_fault_meets_every_criterion(tmp_path: Path) -> None:
    rows = asyncio.run(drill(tmp_path))
    assert {r["fault"]: r["violations"] for r in rows if r["violations"]} == {}
    assert len(rows) == len(FAULTS) + 2 + 5
    stored = json.loads((RESULTS / "fault_drill.json").read_text("utf-8"))
    assert [r["fault"] for r in stored] == [r["fault"] for r in rows]
    assert not any(r["violations"] for r in stored)
    # The same drill found faults before the fixes, so it is able to.
    before = json.loads((RESULTS / "fault_drill_before.json").read_text("utf-8"))
    assert sum(bool(r["violations"]) for r in before) == 10


class Down:
    async def generate(self, *_: Any) -> str:
        raise DependencyUnavailable("down")


@pytest.mark.parametrize(("inferred", "raises"), [(True, False), (False, True)])
def test_a_failed_pick_matters_only_if_nothing_else_finds_the_product(
        sample_index: Path, monkeypatch: pytest.MonkeyPatch, inferred: bool, raises: bool
) -> None:
    worker = DatabaseQueryWorker(sample_index, picker=ProductPicker(Down()), pick_mode="first")
    known = next(iter(worker.catalog.by_id))
    monkeypatch.setattr(worker, "_candidates", lambda *_: ([known], ["d"]))
    monkeypatch.setattr(worker, "_infer", lambda *_: (known, ["d"]) if inferred else (None, []))
    if raises:
        with pytest.raises(DependencyUnavailable):
            asyncio.run(worker._resolve("q", context()))
    else:
        assert asyncio.run(worker._resolve("q", context())) == (known, ["d"], "inferred")


@pytest.mark.parametrize("vectors", [[[1.0], [math.nan]], [[1.0], [math.inf]], [[1.0], []],
                                     [[1.0], [1.0, 2.0]]])
def test_unusable_vectors_are_refused_before_they_are_cached(vectors: list[list[float]]) -> None:
    class Inner:
        async def embed_documents(self, _: list[str]) -> list[list[float]]:
            return vectors

    with pytest.raises(ValueError, match="unusable"):
        asyncio.run(BudgetedEmbedder(Inner()).embed_documents(["a", "b"]))
