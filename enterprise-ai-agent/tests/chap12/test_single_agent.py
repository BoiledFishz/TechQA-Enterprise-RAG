"""Experiment A: single tool-calling agent over the same Workers (offline, scripted model)."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from agents.chap12.budget import BudgetLimits
from agents.chap12.contracts import AnalysisRequest, DbInput, RagInput
from agents.chap12.db_worker import DatabaseQueryWorker
from agents.chap12.single_agent import (
    FINAL_TOOL,
    TOOLS,
    ChatTurn,
    OllamaToolChat,
    SingleAgent,
    ToolCall,
)
from models.errors import DependencyUnavailable
from tests.chap12.conftest import context
from tests.chap12.test_supervisor import FakeWorker


class Scripted:
    """Controller that replays a fixed list of turns and records what it was shown."""

    name = "scripted"

    def __init__(self, turns: list[Any], delay: float = 0.0) -> None:
        self.turns, self.delay = list(turns), delay
        self.seen: list[tuple[list[dict[str, Any]], list[str]]] = []

    async def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]],
                   timeout: float) -> ChatTurn:  # noqa: ASYNC109 (HTTP timeout)
        self.seen.append(([dict(m) for m in messages], [t["function"]["name"] for t in tools]))
        await asyncio.sleep(self.delay)
        turn = self.turns.pop(0)
        if isinstance(turn, Exception):
            raise turn
        return turn  # type: ignore[no-any-return]


def call(name: str, **args: Any) -> ChatTurn:
    return ChatTurn("", [ToolCall(name, args)], 10, 5)


def final(answer: str = "done", rag: bool = True, data: bool = True) -> ChatTurn:
    return call("final_answer", answer=answer, use_rag=rag, use_data=data)


def agent(model: Scripted, rag: Any = None, db: Any = None, **kw: Any) -> SingleAgent:
    return SingleAgent({"rag": rag or FakeWorker("rag"), "database": db or FakeWorker("database")},
                       model, kw.pop("limits", None), **kw)


def go(a: SingleAgent, request: AnalysisRequest | None = None, ctx: Any = None):  # type: ignore[no-untyped-def]
    return asyncio.run(a.run(request or AnalysisRequest(query="IBM Streams env var",
                                                        goal="explain"), ctx or context()))


def test_rag_then_final_publishes_tool_citations() -> None:
    rag = FakeWorker("rag")
    run = go(agent(Scripted([call("rag_answer", query="streams env"), final("Use streamtool.")]),
                   rag=rag))
    assert run.response.status == "completed"
    assert [c.doc_id for c in run.response.citations] == ["swg21996508"]
    assert run.response.answer == "Use streamtool."
    assert rag.inputs == [RagInput(query="streams env")]
    assert run.controller.tool_calls == ["rag"] and run.controller.finished
    assert run.controller.calls == 2 and run.controller.prompt_tokens == 20


def test_both_tools_in_one_turn_run_concurrently() -> None:
    rag, db = FakeWorker("rag", delay=0.4), FakeWorker("database", delay=0.4)
    both = ChatTurn("", [ToolCall("rag_answer", {"query": "q"}),
                         ToolCall("db_query", {"operation": "count_documents",
                                               "product": "IBM Streams"})])
    started = time.monotonic()
    run = go(agent(Scripted([both, final()]), rag=rag, db=db),
             AnalysisRequest(query="IBM Streams", goal="explain_and_data"))
    elapsed = time.monotonic() - started
    assert elapsed < 0.75
    assert run.response.status == "completed" and run.response.data_result is not None
    assert db.inputs[0].product == "IBM Streams" and db.inputs[0].product_source == "model_pick"
    assert not db.inputs[0].infer_product


def test_omitted_product_is_inferred_like_the_planner() -> None:
    db = FakeWorker("database")
    go(agent(Scripted([call("db_query", operation="search_product_documents"), final()]), db=db),
       AnalysisRequest(query="ulimit settings", goal="data"))
    sent = db.inputs[0]
    assert sent.product is None and sent.infer_product and sent.query == "ulimit settings"


def test_global_denial_makes_zero_calls() -> None:
    model, rag, db = Scripted([]), FakeWorker("rag"), FakeWorker("database")
    run = go(agent(model, rag=rag, db=db), ctx=context(workers=set()))
    assert run.response.status == "permission_denied"
    assert model.seen == [] and rag.inputs == [] and db.inputs == []


def test_only_authorized_tools_are_offered_and_others_never_run() -> None:
    model, db = Scripted([call("db_query", operation="count_documents", product="SSFKSJ"),
                          final()]), FakeWorker("database")
    run = go(agent(model, db=db), ctx=context(workers={"rag"}))
    assert model.seen[0][1] == ["rag_answer", "final_answer"]
    assert db.inputs == [] and run.controller.invalid_calls == ["db_query"]


def test_model_cannot_supply_permission_fields() -> None:
    db = FakeWorker("database")
    run = go(agent(Scripted([call("db_query", operation="count_documents", product="SSFKSJ",
                                  allowed_product_ids=["*"]), final()]), db=db))
    assert db.inputs == [] and run.controller.invalid_calls == ["db_query"]


def test_product_scope_is_enforced_by_the_worker(sample_index: Path) -> None:
    db = DatabaseQueryWorker(sample_index)
    run = go(agent(Scripted([call("db_query", operation="count_documents",
                                  product="WebSphere MQ"), final()]), db=db),
             AnalysisRequest(query="MQ count", goal="data"), context(products={"SSCRJU"}))
    assert run.response.status == "permission_denied"
    assert run.response.data_result is None


def test_call_cap_stops_and_counts_as_failure() -> None:
    rag = FakeWorker("rag")
    model = Scripted([call("rag_answer", query=f"q{i}") for i in range(10)])
    run = go(agent(model, rag=rag, max_tool_calls=4))
    assert len(rag.inputs) == 4 and run.controller.hit_cap
    assert run.response.status == "failed" and not run.controller.finished


def test_answer_without_tools_publishes_nothing() -> None:
    run = go(agent(Scripted([ChatTurn("It is probably a config issue.", [])])))
    assert run.response.status == "no_data" and run.response.citations == []
    assert run.controller.tool_calls == []


def test_model_can_withhold_a_result() -> None:
    run = go(agent(Scripted([call("rag_answer", query="q"), final(rag=False)])))
    assert run.response.citations == [] and run.response.status == "no_data"


def test_controller_timeout_is_a_timeout() -> None:
    run = go(agent(Scripted([final()], delay=2), controller_deadline=0.3))
    assert run.response.status == "timeout"


def test_controller_time_is_off_the_worker_deadline() -> None:
    # 0.5 s of controller time + 0.1 s of Worker time fits a 0.3 s Worker deadline.
    model = Scripted([call("rag_answer", query="q"), final()], delay=0.25)
    run = go(agent(model, rag=FakeWorker("rag", delay=0.1),
                   limits=BudgetLimits(deadline_seconds=0.3)))
    assert run.response.status == "completed" and run.response.citations
    assert run.controller.elapsed_ms >= 500


def test_a_failed_run_publishes_nothing_it_already_got() -> None:
    model = Scripted([call("rag_answer", query="q"), final()])
    run = go(agent(model, rag=FakeWorker("rag", delay=0.4),
                   limits=BudgetLimits(deadline_seconds=0.3)))
    assert run.response.status == "timeout"
    assert run.response.citations == [] and run.response.data_result is None
    capped = go(agent(Scripted([call("rag_answer", query=f"q{i}") for i in range(6)]),
                      max_tool_calls=2))
    assert capped.response.status == "failed" and capped.response.citations == []


def test_controller_outage_is_a_failure_not_a_refusal() -> None:
    run = go(agent(Scripted([DependencyUnavailable("down")])))
    assert run.response.status == "failed"


@pytest.mark.parametrize("visible", [True, False])
def test_task_type_visibility(visible: bool) -> None:
    model = Scripted([final()])
    go(agent(model, with_goal=visible), AnalysisRequest(query="q", goal="data"))
    user = model.seen[0][0][1]["content"]
    assert ("Task type: data" in user) is visible


def test_data_request_is_shown_to_the_controller() -> None:
    model = Scripted([final()])
    go(agent(model), AnalysisRequest.model_validate({
        "query": "q", "goal": "data",
        "data_request": {"operation": "count_by_year", "product": "IBM Streams"}}))
    assert '"operation":"count_by_year"' in model.seen[0][0][1]["content"]


def test_tool_schemas_are_flat_and_carry_no_permissions() -> None:
    for tool in [*TOOLS.values(), FINAL_TOOL]:
        params = tool["function"]["parameters"]
        assert params["type"] == "object" and "oneOf" not in params and "anyOf" not in params
        assert not {"allowed_workers", "allowed_product_ids", "allowed_db_operations",
                    "subject_id", "tenant_id"} & set(params["properties"])
    assert set(TOOLS["database"]["function"]["parameters"]["properties"]) - {
        "operation", "product", "query", "date_from", "date_to", "doc_class", "limit"} == set()
    assert set(DbInput.model_fields) >= set(
        TOOLS["database"]["function"]["parameters"]["properties"])


def test_ollama_tool_chat_parses_tool_calls() -> None:
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={
            "message": {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "rag_answer", "arguments": {"query": "x"}}},
                {"function": {"name": "db_query",
                              "arguments": '{"operation": "count_documents"}'}}]},
            "prompt_eval_count": 120, "eval_count": 30})

    model = OllamaToolChat("http://ollama", "qwen2.5:14b",
                           transport=httpx.MockTransport(handler))
    turn = asyncio.run(model.chat([{"role": "user", "content": "hi"}], [TOOLS["rag"]], 5))
    assert [c.name for c in turn.tool_calls] == ["rag_answer", "db_query"]
    assert turn.tool_calls[1].arguments == {"operation": "count_documents"}
    assert (turn.prompt_tokens, turn.completion_tokens) == (120, 30)
    assert sent[0]["options"]["temperature"] == 0 and sent[0]["tools"][0]["type"] == "function"


def test_ollama_tool_chat_errors_become_dependency_unavailable() -> None:
    model = OllamaToolChat("http://ollama", "m", transport=httpx.MockTransport(
        lambda r: httpx.Response(500)))
    with pytest.raises(DependencyUnavailable):
        asyncio.run(model.chat([], [], 5))


def test_prompt_v2_is_selectable_and_v1_unchanged() -> None:
    from agents.chap12.single_agent import SYSTEM_PROMPTS
    assert "explain_and_data: call rag_answer and db_query together" in SYSTEM_PROMPTS["v2"]
    assert "Task type" not in SYSTEM_PROMPTS["v1"] and "by task type" not in SYSTEM_PROMPTS["v1"]
    model = Scripted([final()])
    go(agent(model, prompt_version="v2"))
    assert model.seen[0][0][0]["content"] == SYSTEM_PROMPTS["v2"]


def test_prompt_v3_changes_only_the_product_description() -> None:
    from agents.chap12.single_agent import SYSTEM_PROMPTS, tools_for
    assert "leave product empty" in SYSTEM_PROMPTS["v3"]
    assert tools_for("v1") is TOOLS and tools_for("v2") is TOOLS
    v3 = tools_for("v3")
    assert v3["rag"] == TOOLS["rag"]
    old, new = TOOLS["database"]["function"], v3["database"]["function"]
    assert new["parameters"]["properties"]["product"]["description"].startswith("Exact product")
    assert old["parameters"]["properties"]["product"]["description"].startswith("Product name")
    assert {k: v for k, v in new["parameters"]["properties"].items() if k != "product"} == \
        {k: v for k, v in old["parameters"]["properties"].items() if k != "product"}
    model = Scripted([final()])
    go(agent(model, prompt_version="v3"))
    assert model.seen[0][0][0]["content"] == SYSTEM_PROMPTS["v3"]


def test_prompt_v4_copies_the_data_request_product() -> None:
    from agents.chap12.single_agent import SYSTEM_PROMPTS, tools_for
    assert "copy its product value exactly" in SYSTEM_PROMPTS["v4"]
    assert SYSTEM_PROMPTS["v3"] != SYSTEM_PROMPTS["v4"]
    desc = tools_for("v4")["database"]["function"]["parameters"]["properties"]["product"]
    assert "SS0ABC" in desc["description"]
    assert tools_for("v3")["database"] != tools_for("v4")["database"]


def test_text_only_turn_logs_raw_reply() -> None:
    run = go(agent(Scripted([ChatTurn("", [], raw='{"message": {"content": ""}}')])))
    detail = [e.detail for e in run.response.trace if e.event == "final_text"][0]
    assert "raw=" in detail and "message" in detail
