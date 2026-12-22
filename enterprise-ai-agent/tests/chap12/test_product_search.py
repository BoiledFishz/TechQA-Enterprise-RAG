"""search_product_documents filters by product inside the BM25 search, not after a global cut."""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from agents.chap12.budget import Budget, BudgetLimits
from agents.chap12.contracts import DbInput, DbPayload, WorkerResult
from agents.chap12.db_worker import DatabaseQueryWorker
from agents.chap12.metered import MeteredIndex
from agents.chap12.sample import write_index
from tests.chap12.conftest import context, fixture_docs


def search(worker: DatabaseQueryWorker, product: str, query: str, **extra: Any) -> WorkerResult:
    return asyncio.run(worker.run("r", "t", DbInput(
        operation="search_product_documents", product=product, query=query, **extra),
        context(), Budget(BudgetLimits())))


def keys(result: WorkerResult) -> list[str]:
    assert isinstance(result.payload, DbPayload)
    return [r.key for r in result.payload.rows]


@pytest.fixture(scope="module")
def crowded(tmp_path_factory: pytest.TempPathFactory) -> DatabaseQueryWorker:
    """300 better-matching documents of one product and 3 of another (synthetic text)."""
    def doc(number: int, product: str, text: str, day: str) -> dict[str, Any]:
        return {"id": f"swg2{number:07d}", "title": f"{product} note", "text": text,
                "metadata": {"productId": product, "productName": f"{product} Server",
                             "date": day}}

    docs = [doc(i, "BIG", "upgrade failure upgrade failure", "2017-01-01") for i in range(300)]
    docs += [doc(1000 + i, "SMALL", "upgrade failure " + "unrelated filler words " * 40,
                 f"201{i}-01-01") for i in range(3)]
    path = tmp_path_factory.mktemp("crowded") / "sample.sqlite"
    write_index(path, docs, {"seed": "test", "questions": "synthetic"})
    return DatabaseQueryWorker(path)


def test_small_product_is_not_crowded_out(crowded: DatabaseQueryWorker) -> None:
    result = search(crowded, "SMALL", "upgrade failure")
    assert result.status == "completed" and len(keys(result)) == 3


def test_filters_and_limit_still_apply(crowded: DatabaseQueryWorker) -> None:
    assert keys(search(crowded, "SMALL", "upgrade failure", date_from=date(2012, 1, 1))) == [
        "swg20001002"]
    limited = search(crowded, "BIG", "upgrade failure", limit=2)
    assert len(keys(limited)) == 2 and limited.payload.truncated  # type: ignore[union-attr]


def test_ties_at_the_cut_return_distinct_equivalent_documents(
        crowded: DatabaseQueryWorker) -> None:
    found = keys(search(crowded, "BIG", "upgrade failure", limit=10))  # 300 equal scores
    assert len(set(found)) == 10 and all(int(i[4:]) < 300 for i in found)


def test_no_matching_document_is_still_no_data(crowded: DatabaseQueryWorker) -> None:
    assert search(crowded, "SMALL", "zebra").status == "no_data"
    assert search(crowded, "SMALL", "the of and").status == "no_data"  # stop words only


def test_query_text_cannot_inject_search_syntax(crowded: DatabaseQueryWorker) -> None:
    result = search(crowded, "SMALL", 'upgrade" OR title:* NEAR( failure; DROP TABLE docs')
    assert result.status == "completed"


def test_order_equals_the_project1_search_filtered_by_product(sample_index: Path) -> None:
    """Drift guard for MeteredIndex.match_expression: with no cut, both paths must agree."""
    worker = DatabaseQueryWorker(sample_index)
    docs = fixture_docs()
    tags = {str(d["id"]): {p.strip() for p in str(
        d["metadata"].get("productId") or "").split(",")} for d in docs}  # type: ignore[attr-defined]
    compared = 0
    for doc in docs[:15]:
        query = f"{doc['title']}\n" + " ".join(str(doc["text"]).split()[:60])
        scores = {d["id"]: d["bm25_score"] for d in MeteredIndex(sample_index).search(
            query, len(docs))}
        for product in worker.catalog.by_id:
            expected = [i for i in scores if product in tags[i]][:10]
            found = keys(search(worker, product, query, limit=10))
            assert len(found) == len(set(found))
            assert all(product in tags[i] for i in found)
            assert [scores[i] for i in found] == pytest.approx([scores[i] for i in expected])
            # Documents with equal scores are interchangeable (also at the cut); every other
            # position must hold exactly the same document.
            values = Counter(round(scores[i], 9) for i in scores if product in tags[i])
            for got, want in zip(found, expected, strict=True):
                assert got == want or values[round(scores[want], 9)] > 1
            compared += len(found) > 1
    assert compared > 0
