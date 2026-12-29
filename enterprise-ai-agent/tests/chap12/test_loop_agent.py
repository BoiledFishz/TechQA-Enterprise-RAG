"""Model-driven orchestrator: it may route, it may not publish, loop or overspend."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from agents.chap12 import factory
from agents.chap12.budget import BudgetLimits
from agents.chap12.contracts import AnalysisRequest, FinalResponse
from agents.chap12.loop_agent import LoopAgent, estimate_tokens
from agents.chap12.single_agent import ChatTurn
from models.errors import DependencyUnavailable
from models.settings import Settings
from tests.chap12.conftest import context
from tests.chap12.test_single_agent import Scripted, call
from tests.chap12.test_supervisor import FakeWorker


def loop(turns: list[Any], rag: Any = None, db: Any = None, **kw: Any) -> LoopAgent:
    return LoopAgent({"rag": rag or FakeWorker("rag"), "database": db or FakeWorker("database")},
                     Scripted(turns), kw.pop("limits", None), **kw)


def go(agent: LoopAgent, goal: str = "explain", ctx: Any = None, **kw: Any) -> FinalResponse:
    return asyncio.run(agent.run(AnalysisRequest(query="IBM Streams env var", goal=goal),
                                 ctx or context(), **kw))  # type: ignore[arg-type]


def test_published_text_comes_from_the_worker_not_the_controller() -> None:
    turn = ChatTurn("MODEL TEXT", call("rag_answer", query="streams env").tool_calls, 1, 1)
    response = go(loop([turn]))
    assert response.status == "completed" and response.citations
    assert "MODEL TEXT" not in response.model_dump_json()
    # Ends by itself once the request is answered; routing is counted apart from the Workers' calls.
    assert response.usage.controller_calls == 1 and response.usage.llm_calls == 0
    assert response.usage.prompt_tokens == 1


def test_the_wording_chosen_by_the_model_is_not_shown_to_the_client() -> None:
    from agents.chap12 import tracing

    streamed: list[Any] = []
    with tracing.recording() as record:
        response = go(loop([call("rag_answer", query="MODEL WORDING")]),
                      on_event=streamed.append)
    assert streamed and any(e.event == "dispatched" for e in response.trace)
    shown = response.model_dump_json() + "".join(e.model_dump_json() for e in streamed)
    assert "MODEL WORDING" not in shown
    assert record["controller_calls"][0]["query"] == "MODEL WORDING"  # kept for evaluation


def test_the_configured_model_call_limit_is_not_raised(sample_index: Path) -> None:
    offline = Settings(profile="offline")
    supervisor = factory.build_supervisor(offline, sample_index)
    agent = factory.build_loop_agent(supervisor, offline, Scripted([]))
    assert agent.limits.max_llm_calls == supervisor.limits.max_llm_calls
    response = go(loop([call("rag_answer", query="x")], limits=BudgetLimits(max_llm_calls=0)))
    assert response.usage.controller_calls == 0 and response.status == "failed"
    assert loop([], limits=BudgetLimits(max_llm_calls=8)).limits.max_llm_calls == 8


def test_the_same_call_is_not_run_twice_and_repeating_it_stops_the_run() -> None:
    rag = FakeWorker("rag", status="no_data")
    response = go(loop([call("rag_answer", query=" Streams  ENV "),
                        call("rag_answer", query="streams env"),
                        call("rag_answer", query="streams env")], rag=rag))
    assert len(rag.inputs) == 1
    assert response.status == "no_data"
    assert any("loop_detected" in x for x in response.limitations)


def test_missing_part_of_the_request_is_never_reported_as_complete() -> None:
    response = go(loop([call("rag_answer", query="streams env"), call("finish")]),
                  goal="explain_and_data")
    assert response.status == "partial"
    assert any("数据查询" in x for x in response.limitations)


@pytest.mark.parametrize("later", ["no_data", "completed"])
def test_the_first_verified_answer_is_the_one_published(later: str) -> None:
    class Second(FakeWorker):
        async def run(self, run_id: str, task_id: str, *args: Any) -> Any:
            result = await super().run(run_id, task_id, *args)
            if len(self.inputs) == 1:
                return result
            if later == "no_data":
                return result.model_copy(update={"status": "no_data", "payload": None})
            return result.model_copy(update={"payload": result.payload.model_copy(
                update={"answer": "SECOND ANSWER"})})

    rag = Second("rag")
    response = go(loop([call("rag_answer", query="one"), call("rag_answer", query="two"),
                        call("db_query", operation="count_documents")], rag=rag),
                  goal="explain_and_data")
    assert len(rag.inputs) == 2 and response.status == "completed" and response.citations
    assert "SECOND ANSWER" not in response.model_dump_json()


def test_question_to_the_user_comes_after_a_search_or_one_reminder() -> None:
    ask = call("ask_user", question="Which product?")
    rag = FakeWorker("rag", status="no_data")
    response = go(loop([ask, call("rag_answer", query="x"), ask], rag=rag))
    assert len(rag.inputs) == 1
    assert response.clarification == "Which product?" and response.status == "no_data"
    insisted = go(loop([ask, ask]))
    assert insisted.clarification == "Which product?" and insisted.usage.tool_calls == 0


@pytest.mark.parametrize(("turns", "kw", "reason", "status"), [
    ([call("rag_answer", query=str(i)) for i in range(9)],
     {"max_turns": 3, "rag": FakeWorker("rag", status="no_data")}, "turn_cap", "no_data"),
    ([ChatTurn("hm", []), ChatTurn("hm", [])], {}, "no_action", "failed"),
    ([DependencyUnavailable("down")], {}, "controller_failed", "failed"),
    ([call("rag_answer", query="x")], {"limits": BudgetLimits(max_llm_calls=0)}, "budget",
     "failed"),
    ([call("finish")], {"context_tokens": 100}, "context_full", "failed"),
])
def test_every_stop_is_named_and_never_complete(turns: list[Any], kw: dict[str, Any],
                                                reason: str, status: str) -> None:
    response = go(loop(turns, **kw))
    assert response.status == status
    assert any(reason in x for x in response.limitations)


def test_controller_time_counts_against_the_deadline() -> None:
    agent = LoopAgent({"rag": FakeWorker("rag"), "database": FakeWorker("database")},
                      Scripted([call("finish")], delay=5), BudgetLimits(deadline_seconds=0.1))
    response = go(agent)
    assert response.status == "timeout" and response.usage.elapsed_ms < 2000


def test_old_results_are_shortened_before_the_conversation_is_too_long() -> None:
    def talk() -> list[dict[str, Any]]:
        return [{"role": "system", "content": "rules"}, {"role": "user", "content": "question"},
                *({"role": "tool", "content": json.dumps({"status": "completed",
                                                          "answer": c * 900})} for c in "abc")]

    whole = estimate_tokens(talk()) + estimate_tokens([])
    messages = talk()
    assert loop([], context_tokens=whole)._fit(messages, []) and messages == talk()
    assert loop([], context_tokens=whole - 100)._fit(messages, [])
    assert "shortened" in messages[2]["content"]  # oldest first
    assert messages[3:] == talk()[3:]
    assert not loop([], context_tokens=300)._fit(talk(), [])  # the newest is never shortened


def test_no_rights_no_model_call_and_no_foreign_tool() -> None:
    agent = loop([call("rag_answer", query="x")])
    response = go(agent, ctx=context(workers=set()))
    assert response.status == "permission_denied" and response.usage.llm_calls == 0
    db = FakeWorker("database")
    response = go(loop([call("db_query", operation="count_documents"), call("finish")], db=db),
                  ctx=context(workers={"rag"}))
    assert db.inputs == []


def test_cancelling_the_request_stops_the_worker() -> None:
    rag = FakeWorker("rag", delay=30)

    async def scenario() -> set[Any]:
        agent = loop([call("rag_answer", query="x")], rag=rag)
        job = asyncio.create_task(agent.run(AnalysisRequest(query="q", goal="explain"), context()))
        await asyncio.sleep(0.05)
        job.cancel()
        await asyncio.gather(job, return_exceptions=True)
        return asyncio.all_tasks() - {asyncio.current_task()}

    assert asyncio.run(scenario()) == set()


def test_service_switch(sample_index: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    offline = Settings(profile="offline")
    default = factory.build_service(offline, sample_index, Scripted([])).config
    monkeypatch.setenv("CHAP12_ORCHESTRATOR", "loop")
    chosen = factory.build_service(offline, sample_index, Scripted([])).config
    assert default["settings"]["orchestrator"] == "supervisor"
    assert chosen["settings"]["orchestrator"] == "loop"
    assert default["fingerprint"] != chosen["fingerprint"]
    with pytest.raises(RuntimeError, match="needs a model"):
        factory.build_service(offline, sample_index)
    monkeypatch.setenv("CHAP12_ORCHESTRATOR", "swarm")
    with pytest.raises(ValueError, match="CHAP12_ORCHESTRATOR has an unknown value"):
        factory.build_service(offline, sample_index)
