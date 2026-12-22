"""A broken dependency is reported as a failure and logged, never shown as a refusal."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from agents.chap12 import factory, tracing
from agents.chap12.budget import BudgetExhausted, BudgetLimits
from agents.chap12.contracts import AnalysisRequest, FinalResponse
from agents.chap12.db_worker import Catalog, Product
from agents.chap12.supervisor import Supervisor
from evaluation.chap12_eval import Scorer, run_multi, run_single, summarize
from models.schemas import SelectionDraft
from models.settings import Settings
from tests.chap12.conftest import context, fixture_docs


class Broken:
    async def retrieve(self, *args: Any, **kwargs: Any) -> list[Any]:
        raise sqlite3.OperationalError("disk I/O error")


class Empty:
    async def retrieve(self, *args: Any, **kwargs: Any) -> list[Any]:
        return []


class SelectsNothing:
    async def select(self, *args: Any, **kwargs: Any) -> SelectionDraft:
        return SelectionDraft()


def question() -> str:
    doc = next(d for d in fixture_docs() if d["id"] == "swg21996508")
    return f"{doc['title']} " + " ".join(str(doc["text"]).split()[:40])


def build(index: Path, *, dense: Any = None, sparse: Any = None,
          limits: BudgetLimits | None = None) -> Supervisor:
    supervisor = factory.build_supervisor(Settings(profile="offline"), index)
    if limits is not None:
        supervisor.limits = limits
    retriever = supervisor.workers["rag"].agent.retriever  # type: ignore[attr-defined]
    pipeline = retriever.pipeline
    # Replace what the scope wrapper calls, so the real wrapper is under test.
    if dense is not None:
        retriever.mode = "hybrid"  # the fixture index has no dense sidecar
        pipeline.dense.inner = dense
    if sparse is not None:
        pipeline.sparse.inner = sparse
    return supervisor


def ask(index: Path, **changes: Any) -> FinalResponse:
    supervisor = build(index, **changes)
    return asyncio.run(supervisor.run(AnalysisRequest(query=question(), goal="explain"),
                                      context()))


def test_healthy_retrieval_answers_without_failure_notes(sample_index: Path) -> None:
    result = ask(sample_index)
    assert result.status == "completed"
    assert not any("本次失败" in x for x in result.limitations)


def test_broken_retrieval_is_a_retryable_failure_not_a_refusal(sample_index: Path) -> None:
    result = ask(sample_index, dense=Broken(), sparse=Broken())
    error = result.worker_results[0].error
    assert result.status == "failed" and error is not None
    assert error.category == "dependency_unavailable" and error.retryable
    assert "disk I/O" not in result.model_dump_json()  # only the type name is public


def test_one_broken_branch_and_an_empty_other_is_a_failure(sample_index: Path) -> None:
    assert ask(sample_index, dense=Empty(), sparse=Broken()).status == "failed"


def test_one_broken_branch_still_answers_and_says_so(sample_index: Path) -> None:
    result = ask(sample_index, dense=Broken())
    assert result.status == "completed"
    assert any("语义检索本次失败" in x for x in result.limitations)
    assert result.worker_results[0].payload.failed_branches == ["dense"]  # type: ignore[union-attr]


def test_empty_retrieval_without_a_failure_stays_a_refusal(sample_index: Path) -> None:
    result = ask(sample_index, dense=Empty(), sparse=Empty())
    assert result.status == "no_data" and result.worker_results[0].error is None


def test_exhausted_sql_budget_is_reported(sample_index: Path) -> None:
    result = ask(sample_index, limits=BudgetLimits(max_sql_statements=0))
    error = result.worker_results[0].error
    assert result.status == "failed" and error is not None
    assert error.category == "budget_exhausted"


def test_failures_do_not_leak_into_the_next_or_a_concurrent_request(sample_index: Path) -> None:
    supervisor = factory.build_supervisor(Settings(profile="offline"), sample_index)
    pipeline = supervisor.workers["rag"].agent.retriever.pipeline  # type: ignore[attr-defined]
    healthy, calls = pipeline.sparse.inner, 0

    class FirstCallBreaks:
        async def retrieve(self, *args: Any, **kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise sqlite3.OperationalError("disk I/O error")
            return await healthy.retrieve(*args, **kwargs)

    pipeline.sparse.inner = FirstCallBreaks()

    async def go() -> list[FinalResponse]:
        request = AnalysisRequest(query=question(), goal="explain")
        pair = await asyncio.gather(*(supervisor.run(request, context()) for _ in range(2)))
        return [*pair, await supervisor.run(request, context())]

    results = asyncio.run(go())
    assert sorted(r.status for r in results) == ["completed", "completed", "failed"]
    assert results[2].status == "completed"


def test_worker_crash_is_logged_with_run_id_and_traceback(
        caplog: pytest.LogCaptureFixture) -> None:
    class Crashing:
        name = "rag"

        async def run(self, *args: Any) -> Any:
            raise ModuleNotFoundError("langchain_text_splitters")

    supervisor = Supervisor({"rag": Crashing()}, Catalog([Product("A", "IBM Streams")]))
    with caplog.at_level(logging.ERROR, logger="agents.chap12.supervisor"):
        result = asyncio.run(supervisor.run(AnalysisRequest(query="q", goal="explain"),
                                            context()))
    record = next(r for r in caplog.records if "Worker crashed" in r.message)
    assert result.run_id in record.message
    assert "langchain_text_splitters" in caplog.text and "Traceback" in caplog.text
    assert "langchain_text_splitters" not in result.model_dump_json()


@pytest.mark.parametrize(("error", "status", "category"), [
    (TimeoutError(), "timeout", "timeout"),
    (BudgetExhausted("deadline", "150s elapsed"), "timeout", "timeout"),
    (BudgetExhausted("sql", "call 401 > cap 400"), "failed", "budget_exhausted"),
    (sqlite3.OperationalError("locked"), "failed", "dependency_unavailable")])
def test_failure_category_follows_the_cause(sample_index: Path, error: Exception, status: str,
                                            category: str) -> None:
    class Raises:
        async def retrieve(self, *args: Any, **kwargs: Any) -> list[Any]:
            raise error

    result = ask(sample_index, dense=Empty(), sparse=Raises())
    assert result.status == status
    assert result.worker_results[0].error.category == category  # type: ignore[union-attr]


def test_failed_retrieval_keeps_its_layer_trace(sample_index: Path) -> None:
    with tracing.recording() as layers:
        assert ask(sample_index, dense=Empty(), sparse=Broken()).status == "failed"
    retrieval = layers["retrieval"]
    assert retrieval["branch_failures"] == [{"branch": "sparse", "error": "OperationalError"}]
    assert retrieval["returned"] == [] and retrieval["stages"]["sparse"] == []
    assert "disk I/O" not in str(layers)


@pytest.mark.parametrize("system", ["multi", "single"])
def test_degraded_refusal_is_recorded_and_reported_but_scored_as_before(
        sample_index: Path, system: str) -> None:
    """One branch breaks, the other's candidates are rejected: a refusal on partial evidence."""
    supervisor = build(sample_index, dense=Broken())
    agent = supervisor.workers["rag"].agent  # type: ignore[attr-defined]
    agent.selector = SelectsNothing()
    task = {"task_id": "n", "type": "explain", "goal": "explain", "query": question()}
    record = asyncio.run(run_multi(supervisor, task) if system == "multi"
                         else run_single(agent, task))
    assert record["status"] == "no_data" and record["error"] is None
    assert record["failed_branches"] == ["dense"]

    scorer = Scorer(sample_index, {"n": {"answerable": "N"}})
    row = {**task, **record, "system": system, "score": scorer.score(task, record)}
    block = summarize([row])[system]["explain"]
    assert block["n_refuse"]["mean"] == 1.0  # the main metric keeps its definition
    assert block["degraded_retrieval"]["counted_as_correct_refusal"] == 1
    assert block["degraded_retrieval"]["branches"] == {"dense": 1}
    assert block["degraded_retrieval"]["excluding_them"]["n_refuse"]["n_tasks"] == 0

    old = {k: v for k, v in row.items() if k != "failed_branches"}
    assert "degraded_retrieval" not in summarize([old])[system]["explain"]
