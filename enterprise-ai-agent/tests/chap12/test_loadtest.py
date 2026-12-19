"""Work B: the load-test harness runs end to end against the real app (tiny, fast)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from api.chap12_admission import AdmissionLimits
from evaluation.chap12_loadtest import markdown, run_sim


def test_sim_sweep_produces_consistent_rows() -> None:
    configs = {"unlimited": AdmissionLimits(max_inflight=100, max_queue=0, per_subject=100),
               "tight": AdmissionLimits(max_inflight=1, max_queue=0, queue_timeout=1,
                                        per_subject=100)}
    rows = asyncio.run(run_sim(configs, [3], duration=200, scale=0.002, seed=1))
    by = {r["config"]: r for r in rows}
    for r in rows:
        assert r["sent"] == (r["completed"] + r["degraded_deadline"] + r["rejected_429"]
                             + r["queue_timeout_503"] + r["other"])
        assert r["other"] == 0 and r["completed"] > 0
    assert by["unlimited"]["rejected_429"] == by["unlimited"]["queue_timeout_503"] == 0
    assert by["tight"]["queue_timeout_503"] > 0  # three clients, one slot, no queue: 503
    assert set(by["tight"]["reject_reasons"]) == {"queue_full"}
    assert sum(by["tight"]["reject_reasons"].values()) == by["tight"]["queue_timeout_503"]
    assert "| tight | 3 |" in markdown(rows, {"mode": "sim"})


def test_target_mode_preflight_and_task_cycling(tmp_path: Path) -> None:
    """Target mode against a real uvicorn server: the preflight refuses a service that never
    calls a model, accepts one that does, and the run cycles the task file's bodies."""
    import json as _json

    import uvicorn

    from agents.chap12.budget import BudgetLimits
    from agents.chap12.supervisor import Supervisor
    from api.chap12_main import create_app
    from evaluation.chap12_loadtest import Cell, drive, free_port, load_bodies, preflight
    from tests.chap12.test_api_stream import CREDENTIALS, TOKENS
    from tests.chap12.test_supervisor import CATALOG, FakeWorker

    class Charging(FakeWorker):
        async def run(self, run_id: str, task_id: str, request: Any, ctx: Any,
                      budget: Any) -> Any:
            budget.reserve("llm", self.name)
            return await super().run(run_id, task_id, request, ctx, budget)

    tasks = tmp_path / "tasks.jsonl"
    tasks.write_text("\n".join(_json.dumps(t) for t in [
        {"task_id": "a", "type": "explain", "goal": "explain", "query": "q1"},
        {"task_id": "b", "type": "explain", "goal": "explain", "query": "q2"},
        {"task_id": "c", "type": "data", "goal": "data", "query": "q3",
         "data_request": {"operation": "count_documents", "product": "SSCRJU"}}]), "utf-8")
    bodies = load_bodies(tasks, limit_per_type=5)
    assert [b["goal"] for b in bodies] == ["explain", "data", "explain"]  # interleaved

    async def go(worker: type) -> tuple[dict[str, Any], Cell]:
        supervisor = Supervisor({"rag": worker("rag"), "database": worker("database")},
                                CATALOG, BudgetLimits(deadline_seconds=30))
        app = create_app(lambda: supervisor, CREDENTIALS, AdmissionLimits(max_inflight=1),
                         monitors={("t", "alice")})
        port = free_port()
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                               log_level="warning", lifespan="off"))
        task = asyncio.create_task(server.serve())
        while not server.started:  # noqa: ASYNC110
            await asyncio.sleep(0.01)
        base, headers = f"http://127.0.0.1:{port}", {"Authorization": f"Bearer {TOKENS['alice']}"}
        try:
            check = await preflight(base, headers, bodies, warmup=2)
            cell = Cell("t", 1)
            await drive(base, headers, 1, 0.3, 1.0, cell, bodies=bodies, backoff=1)
            return check, cell
        finally:
            server.should_exit = True
            await task

    offline, _ = asyncio.run(go(FakeWorker))
    assert any("no model call" in p for p in offline["problems"])
    real, cell = asyncio.run(go(Charging))
    assert real["problems"] == [] and real["stats"]["limits"]["max_inflight"] == 1
    assert cell.ok > 0 and set(cell.by_goal) <= {"explain", "data"}


def test_preflight_rejects_each_bad_warmup_and_wrong_limits() -> None:
    from evaluation.chap12_loadtest import parse_expect, preflight_problems

    good = [{"goal": "explain", "http": 200, "status": "completed", "llm_calls": 3},
            {"goal": "explain_and_data", "http": 200, "status": "partial", "llm_calls": 2},
            {"goal": "data", "http": 200, "status": "completed", "llm_calls": 0}]
    expect = parse_expect("max_inflight=1,max_queue=4,per_subject=5,queue_timeout_seconds=30")
    limits = {"max_inflight": 1, "max_queue": 4, "per_subject": 5, "queue_timeout_seconds": 30.0}
    assert preflight_problems(200, 200, limits, good, expect) == []
    # Codex's counter-example: wrong limits, all three failed, one model call among them.
    bad = [dict(r, status="failed", llm_calls=1 if i == 0 else 0) for i, r in enumerate(good)]
    wrong = {"max_inflight": 2, "max_queue": 0, "per_subject": 1, "queue_timeout_seconds": 999}
    problems = preflight_problems(200, 200, wrong, bad, expect)
    assert sum("limit" in p for p in problems) == 4
    assert sum("status failed" in p for p in problems) == 3
    assert any("explain_and_data: no model call" in p for p in problems)
    # a RAG warm-up without model calls fails even if the others are fine
    offline = [dict(good[0], llm_calls=0)] + good[1:]
    assert preflight_problems(200, 200, limits, offline, expect) == [
        "warm-up explain: no model call (offline profile or wrong service?)"]
