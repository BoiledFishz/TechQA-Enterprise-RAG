"""The fault drill itself, plus the paths it does not reach."""

from __future__ import annotations

import asyncio
import json
import math
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from agents.chap12.db_worker import DatabaseQueryWorker
from agents.chap12.metered import CountingReranker
from agents.chap12.product_pick import ProductPicker
from evaluation.chap12_fault_drill import FAULTS, RESULTS, drill, judge_burst, violations
from models.errors import DependencyUnavailable
from tests.chap12.conftest import context


def stored(name: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = json.loads((RESULTS / f"{name}.json").read_text("utf-8"))
    return rows


def failing(rows: list[dict[str, Any]]) -> dict[str, list[str]]:
    return {r["fault"]: r["violations"] for r in rows if r["violations"]}


def test_every_fault_meets_every_criterion(tmp_path: Path) -> None:
    rows = asyncio.run(drill(tmp_path))
    assert failing(rows) == {} and failing(stored("fault_drill")) == {}
    assert [r["fault"] for r in stored("fault_drill")] == [r["fault"] for r in rows]
    assert sum(not r["added"] for r in rows) == 29 and sum(r["added"] for r in rows) == 4
    # The drill is able to find faults: it did, before each round of fixes.
    assert len(failing(stored("fault_drill_before"))) == 10
    assert set(failing(stored("fault_drill_e2f3b9a"))) == {
        "embed_length", "pick_bad_schema", "pick_bad_schema_both"}


def test_an_unknown_fault_name_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unknown fault"):
        asyncio.run(drill(tmp_path, "burst_while_down"))


def response(rag: tuple[str, str | None] = ("completed", None), **update: Any) -> dict[str, Any]:
    status, category = rag
    error = category and {"category": category, "message": "down"}
    return {"status": "completed" if status == "completed" else "partial", "answer": "a",
            "citations": [], "data_result": None, "limitations": [], "clarification": None,
            "usage": {"elapsed_ms": 10.0}, "worker_results": [
                {"worker": "rag", "status": status, "error": error,
                 "payload": {"failed_branches": update.pop("branches", [])}},
                {"worker": "database", "status": update.pop("database", "completed"),
                 "error": update.pop("database_error", None), "payload": None}]} | update


FOLDER = r"C:\Users\zacha\drill"
BY_NAME = {f.name: f for f in FAULTS}
RERANKED = {"branches": ["rerank"], "limitations": ["候选文档的重排本次失败"]}


def judged(name: str, body: dict[str, Any], seconds: float = 0.1) -> list[str]:
    import pathlib
    from types import SimpleNamespace

    index = pathlib.PureWindowsPath(FOLDER) / "sample.sqlite"
    return violations(BY_NAME[name], SimpleNamespace(index=index), response(), 200, body,  # type: ignore[arg-type]
                      seconds)


@pytest.mark.parametrize(("name", "good", "bad"), [
    ("judge_hang", response(("timeout", "timeout")), [
        response(("failed", "dependency_unavailable")), response(("timeout", "internal")),
        response(("no_data", None)), response(),
        response(("timeout", "timeout"), database="failed",
                 database_error={"category": "internal", "message": "KeyError"})]),
    ("embed_fails", response(**RERANKED), [
        response(), response(**RERANKED | {"branches": []}),
        response(**RERANKED | {"limitations": []}), response(("failed", "internal"), **RERANKED),
        response(**RERANKED | {"branches": ["rerank", "dense"]}),
        response(**RERANKED | {"clarification": "which product?"}),
        response(**RERANKED | {"limitations": RERANKED["limitations"] + [f"see {FOLDER}"]}),
        response(**RERANKED | {"limitations": RERANKED["limitations"] + [
            "see " + FOLDER.replace("\\", "/")]}),
        response(**RERANKED | {"answer": "Traceback (most recent call last)"}),
        response(**RERANKED | {"answer": "ConnectError('x')"}),
        response(**RERANKED | {"answer": "model 'qwen2.5:14b' not found"}),
        response(**RERANKED | {"answer": "All connection attempts failed"}),
        response(**RERANKED | {"limitations": ["重排正常，无需降级"]}),
        response(**RERANKED | {"answer": "http://127.0.0.1:5000/api/chat"})]),
    ("db_lock_short", response(), [response(("failed", "dependency_unavailable")),
                                   response(limitations=["slow"]), response(branches=["dense"])]),
])
def test_the_judge_accepts_the_right_response_only(name: str, good: dict[str, Any],
                                                   bad: list[dict[str, Any]]) -> None:
    assert judged(name, good) == []
    assert judged(name, good, seconds=60) != []
    for body in bad:
        assert judged(name, body) != [], body


@pytest.mark.parametrize("text", [
    "Traceback", "needs more system memory", "proxy error", "malformed", "disk image",
    "file is not a database", "ConnectError('x')", "model 'qwen2.5:14b' not found",
    "All connection attempts failed", "Connection refused", "Server disconnected", "http://127.9",
    "127.0.0.1", "localhost:11434"])
def test_each_leak_pattern_works_on_its_own(text: str) -> None:
    from evaluation.chap12_fault_drill import LEAKS

    assert LEAKS.search(text)
    assert not LEAKS.search("Ollama structured generation failed")  # the public wording


def test_the_judge_checks_the_overall_status_and_double_results() -> None:
    one = response(("failed", "dependency_unavailable"))
    one["worker_results"].insert(0, one["worker_results"][0] | {
        "error": {"category": "internal", "message": "x"}})
    assert judged("model_oom", one) != []
    both = response(("failed", "dependency_unavailable"), database="failed",
                    database_error={"category": "dependency_unavailable", "message": "x"})
    assert judged("db_corrupt", both | {"status": "failed"}) == []
    assert judged("db_corrupt", both | {"status": "timeout"}) != []


def test_the_judge_looks_at_every_reply_of_a_burst() -> None:
    from types import SimpleNamespace

    d: Any = SimpleNamespace(index=Path("/nowhere/sample.sqlite"))
    ok = response(("failed", "dependency_unavailable"))
    turned = (503, {"reason": "queue_full"}, 0.0)
    fine = [*((200, ok, float(n)) for n in range(1, 6)), turned, turned]

    def verdict(replies: list[Any]) -> list[str]:
        return judge_burst(BY_NAME["model_down"], d, response(), replies)

    assert verdict(fine) == []
    internal = response(("failed", "internal"))
    leaking = response(("failed", "dependency_unavailable"), answer="Traceback")
    late = ok | {"usage": {"elapsed_ms": 8000.0}}
    for one in ((200, internal, 1.0), (200, leaking, 1.0), (200, late, 1.0), (200, ok, 99.0),
                (200, response(), 1.0), (503, {"reason": "queue_full"}, 0.0)):
        assert verdict([one, *fine[1:]]) != [], one
    for one in ((500, {}, 0.0), (503, {"reason": "other"}, 0.0),
                (503, {"reason": "queue_full"}, 8.0)):
        assert verdict([*fine[:6], one]) != [], one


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


GOOD = [1.0, 2.0]


def reranker(tmp_path: Path, reply: Any, dimension: int | None = 2) -> tuple[Any, list[int]]:
    made = CountingReranker(True)
    made.cache, made.dimension = tmp_path / "cache.sqlite", dimension
    sizes: list[int] = []

    class Service:
        model = "nomic-embed-text"

        async def embed_documents(self, texts: list[str]) -> list[Any]:
            sizes.append(len(texts))
            return [reply() for _ in texts]

    made.embedder = Service()
    return made, sizes


@pytest.mark.parametrize("bad", [[math.nan, 1.0], [math.inf, 1.0], [], [1.0], [1.0, 2.0, 3.0],
                                 [0.0, 0.0], ["a", "b"], None, [10 ** 400, 1]])
def test_damaged_vectors_never_stay_in_the_cache(tmp_path: Path, bad: Any) -> None:
    answers = [GOOD]
    made, sizes = reranker(tmp_path, lambda: answers[-1])
    assert asyncio.run(made.embeddings(["a", "b"])) == [GOOD, GOOD]
    answers.append(bad)
    with pytest.raises(ValueError, match="unusable"):  # one new text beside two cached ones
        asyncio.run(made.embeddings(["a", "b", "c"]))
    answers.append(GOOD)
    assert asyncio.run(made.embeddings(["a", "b", "c"])) == [GOOD] * 3
    assert sizes == [2, 1, 1]
    # A cache that was damaged earlier is repaired: only the damaged entry is fetched again.
    with closing(sqlite3.connect(made.cache)) as db, db:
        db.execute("UPDATE embeddings SET vector=? WHERE rowid=1", (json.dumps(bad),))
        db.execute("UPDATE embeddings SET vector='[1.0,' WHERE rowid=2")
        db.execute("UPDATE embeddings SET vector=NULL WHERE rowid=3")
    assert asyncio.run(made.embeddings(["a", "b", "c"])) == [GOOD] * 3
    assert asyncio.run(made.embeddings(["a", "b", "c"])) == [GOOD] * 3
    assert sizes == [2, 1, 1, 3]


def test_the_adopted_embedding_model_has_a_known_length() -> None:
    assert CountingReranker(True).dimension == 768


def test_an_unknown_model_must_at_least_agree_with_itself(tmp_path: Path) -> None:
    replies = iter([[1.0], [1.0, 2.0]])
    made, _ = reranker(tmp_path, lambda: next(replies), dimension=None)
    with pytest.raises(ValueError, match="unusable"):
        asyncio.run(made.embeddings(["a", "b"]))
