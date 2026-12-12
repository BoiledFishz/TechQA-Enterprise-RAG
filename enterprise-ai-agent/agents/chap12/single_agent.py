"""Experiment A: one tool-calling agent over the same Workers as the Supervisor.

The only difference from `Supervisor` is who routes and who merges:

  Supervisor    the program dispatches by `goal` (planner.GOAL_TASKS) and merges the results.
  SingleAgent   a controller model sees the request and the tools, decides which tool to call,
                how often (at most `max_tool_calls`), and which results to publish.

Held equal: the Worker objects themselves, the TrustedContext, the BudgetLimits and the Worker
deadline. The controller's own model calls are counted apart from the Worker budget: they do not
use up the Workers' llm/tool caps, and (amended 2026-12-10, see PLAN.md) their time does not run
against the Worker deadline either — on a 6 GB GPU the 14B runs ~60% on CPU and two controller
calls alone take most of 150 s. The controller has its own time cap
(CHAP12_CONTROLLER_DEADLINE_SECONDS, default 150). Its calls, tokens and time are reported
separately as the cost of this way of orchestrating; end-to-end latency includes them.

Safety rules kept from the Supervisor:
  * Tools are offered only for Workers the TrustedContext allows; no tool at all -> zero calls
    and `permission_denied`, exactly like the Supervisor's global denial.
  * The model never fills permission fields: the context goes to the Worker from the server.
  * Citations and data in the response come only from Worker payloads. The model writes the
    answer text and chooses (use_rag / use_data) which results to publish; it cannot add any.
Not applied here: the program Critic (adopted in round 2) — it is part of the Supervisor's
merge, which this experiment replaces. The answer Verifier is off in the adopted config.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from agents.chap12.budget import Budget, BudgetLimits
from agents.chap12.contracts import (
    USEFUL,
    AnalysisRequest,
    DbInput,
    DbPayload,
    FinalResponse,
    RagInput,
    RagPayload,
    TaskSpec,
    TraceEvent,
    TrustedContext,
    Usage,
    WorkerError,
    WorkerResult,
)
from agents.chap12.supervisor import Worker, _data_sentence, merge
from models.errors import DependencyUnavailable

PROMPT_VERSION = "v1"
DB_OPERATIONS = ["count_documents", "count_by_year", "list_recent_documents",
                 "search_product_documents"]
DOC_CLASSES = ["apar", "technote", "product_documentation", "other"]

SYSTEM_PROMPTS = {
    "v1": (
        "You handle IBM technical support requests. You can call tools.\n"
        "- rag_answer: searches IBM TechNotes and returns an evidence-checked answer with "
        "citations, or a refusal when the evidence does not answer the question.\n"
        "- db_query: runs one read-only query over the document catalogue of the sample "
        "snapshot for one product: count_documents, count_by_year, list_recent_documents, or "
        "search_product_documents (the product's documents most relevant to the question).\n"
        "Decide which tools the request needs and call them; you may call both in one turn. "
        "Only tool results can be published: never invent facts, citations or numbers. "
        "When you are done, call final_answer with a short answer and set use_rag / use_data "
        "to the tool results that should be published. If a tool refused or found nothing, "
        "say so instead of guessing."
    ),
    # v2 (tune round 1, registered in PLAN.md before running): the three changes are
    # task type -> tools, data requests always go to db_query, always finish with final_answer.
    "v2": (
        "You handle IBM technical support requests. You can call tools.\n"
        "- rag_answer: searches IBM TechNotes and returns an evidence-checked answer with "
        "citations, or a refusal when the evidence does not answer the question.\n"
        "- db_query: runs one read-only query over the document catalogue of the sample "
        "snapshot for one product: count_documents, count_by_year, list_recent_documents, or "
        "search_product_documents (the product's documents most relevant to the question).\n"
        "Which tools to call, by task type:\n"
        "- explain: call rag_answer only.\n"
        "- data: call db_query only.\n"
        "- explain_and_data: call rag_answer and db_query together, in the same turn.\n"
        "If no task type is given, decide from the question which of these cases it is.\n"
        "If the request has a Data request, you must call db_query with its fields "
        "(operation, product, dates, doc_class, limit); never answer a data request in text "
        "without calling db_query.\n"
        "Only tool results can be published: never invent facts, citations or numbers.\n"
        "After the tool results come back, finish by calling final_answer, on its own in "
        "that turn: a short answer, with use_rag / use_data set to the tool results that "
        "should be published. Never finish with plain text, and never call final_answer in "
        "the same turn as another tool. If a tool refused or found nothing, say so in the "
        "answer instead of guessing."
    ),
    # v3 (tune round 2, registered in PLAN.md before running): v2 plus (1) product left empty
    # in combined tasks, so the DB Worker infers it from the question like the Supervisor does;
    # (2) explain must call rag_answer first; final_answer only alone, after tool results.
    "v3": (
        "You handle IBM technical support requests. You can call tools.\n"
        "- rag_answer: searches IBM TechNotes and returns an evidence-checked answer with "
        "citations, or a refusal when the evidence does not answer the question.\n"
        "- db_query: runs one read-only query over the document catalogue of the sample "
        "snapshot for one product: count_documents, count_by_year, list_recent_documents, or "
        "search_product_documents (the product's documents most relevant to the question).\n"
        "Which tools to call, by task type:\n"
        "- explain: call rag_answer only. Always call it before you finish; never finish an "
        "explain task without a rag_answer result.\n"
        "- data: call db_query only.\n"
        "- explain_and_data: call rag_answer and db_query together, in the same turn. For "
        "db_query use operation search_product_documents and leave product empty: the "
        "database identifies the product from the question.\n"
        "If no task type is given, decide from the question which of these cases it is.\n"
        "If the request has a Data request, you must call db_query with its fields "
        "(operation, product, dates, doc_class, limit); never answer a data request in text "
        "without calling db_query. Only fill product when the Data request gives it; "
        "otherwise leave it empty.\n"
        "Only tool results can be published: never invent facts, citations or numbers.\n"
        "Your first turn calls tools only; do not call final_answer in it. After the tool "
        "results come back, finish with a turn that contains only final_answer: a short "
        "answer, with use_rag / use_data set to the tool results that should be published. "
        "Never finish with plain text. If a tool refused or found nothing, say so in the "
        "answer instead of guessing."
    ),
    # v4 (tune round 3, registered in PLAN.md before running): v3 with the Data-request product
    # copied verbatim (IDs allowed); after v3 returned empty turns on 19 data tasks.
    "v4": (
        "You handle IBM technical support requests. You can call tools.\n"
        "- rag_answer: searches IBM TechNotes and returns an evidence-checked answer with "
        "citations, or a refusal when the evidence does not answer the question.\n"
        "- db_query: runs one read-only query over the document catalogue of the sample "
        "snapshot for one product: count_documents, count_by_year, list_recent_documents, or "
        "search_product_documents (the product's documents most relevant to the question).\n"
        "Which tools to call, by task type:\n"
        "- explain: call rag_answer only. Always call it before you finish; never finish an "
        "explain task without a rag_answer result.\n"
        "- data: call db_query only.\n"
        "- explain_and_data: call rag_answer and db_query together, in the same turn. For "
        "db_query use operation search_product_documents and leave product empty: the "
        "database identifies the product from the question.\n"
        "If no task type is given, decide from the question which of these cases it is.\n"
        "If the request has a Data request, you must call db_query with its fields "
        "(operation, product, dates, doc_class, limit); never answer a data request in text "
        "without calling db_query. Only fill product when the Data request gives it: copy its "
        "product value exactly as written (it may be a product ID code such as SS0ABC). Otherwise "
        "leave product empty.\n"
        "Only tool results can be published: never invent facts, citations or numbers.\n"
        "Your first turn calls tools only; do not call final_answer in it. After the tool "
        "results come back, finish with a turn that contains only final_answer: a short "
        "answer, with use_rag / use_data set to the tool results that should be published. "
        "Never finish with plain text. If a tool refused or found nothing, say so in the "
        "answer instead of guessing."
    ),
}

# Tool descriptions that change with the prompt version (registered with it); v1/v2 use TOOLS.
DB_PRODUCT_DESCRIPTION_V3 = (
    "Exact product name from the Data request. Leave empty otherwise: the database then "
    "identifies the product from the question.")
DB_PRODUCT_DESCRIPTION_V4 = (
    "The product exactly as given in the Data request (a product ID code such as SS0ABC, or a "
    "name). Leave empty otherwise: the database then identifies the product from the "
    "question.")

# Flat object schemas only: no top-level oneOf/anyOf (some providers reject them, see
# openrouter.object_schema). No permission fields: the server supplies the TrustedContext.
TOOLS: dict[str, dict[str, Any]] = {
    "rag": {"type": "function", "function": {
        "name": "rag_answer",
        "description": "Answer a technical question from IBM TechNotes, with citations.",
        "parameters": {"type": "object", "additionalProperties": False,
                       "properties": {"query": {"type": "string",
                                                "description": "The question to answer."}},
                       "required": ["query"]}}},
    "database": {"type": "function", "function": {
        "name": "db_query",
        "description": "Read-only catalogue query about one product's documents.",
        "parameters": {"type": "object", "additionalProperties": False, "properties": {
            "operation": {"type": "string", "enum": DB_OPERATIONS},
            "product": {"type": "string",
                        "description": "Product name; omit to infer it from the question."},
            "query": {"type": "string",
                      "description": "Question text; used to infer the product and by "
                                     "search_product_documents."},
            "date_from": {"type": "string", "description": "YYYY-MM-DD"},
            "date_to": {"type": "string", "description": "YYYY-MM-DD"},
            "doc_class": {"type": "string", "enum": DOC_CLASSES},
            "limit": {"type": "integer", "minimum": 1, "maximum": 10}},
            "required": ["operation"]}}},
}
FINAL_TOOL: dict[str, Any] = {"type": "function", "function": {
    "name": "final_answer",
    "description": "Finish: the answer to show and which tool results to publish with it.",
    "parameters": {"type": "object", "additionalProperties": False, "properties": {
        "answer": {"type": "string"},
        "use_rag": {"type": "boolean"},
        "use_data": {"type": "boolean"}},
        "required": ["answer", "use_rag", "use_data"]}}}
TOOL_WORKER = {"rag_answer": "rag", "db_query": "database"}


def tools_for(prompt_version: str) -> dict[str, dict[str, Any]]:
    descriptions = {"v3": DB_PRODUCT_DESCRIPTION_V3, "v4": DB_PRODUCT_DESCRIPTION_V4}
    if prompt_version not in descriptions:
        return TOOLS
    db = json.loads(json.dumps(TOOLS["database"]))
    db["function"]["parameters"]["properties"]["product"]["description"] = \
        descriptions[prompt_version]
    return {"rag": TOOLS["rag"], "database": db}


@dataclass
class ToolCall:
    name: str
    arguments: dict[str, Any]


@dataclass
class ChatTurn:
    content: str
    tool_calls: list[ToolCall]
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    raw: str = ""  # diagnostics only (logged for turns without tool calls); never read back


class ToolChatModel(Protocol):
    name: str

    async def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]],
                   timeout: float) -> ChatTurn: ...  # noqa: ASYNC109 (HTTP timeout)


class OllamaToolChat:
    """Native tool calling through Ollama /api/chat (temperature 0, fixed seed)."""

    def __init__(self, base_url: str, model: str, *, seed: int = 0,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.base_url, self.name, self.seed, self.transport = base_url, model, seed, transport

    async def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]],
                   timeout: float) -> ChatTurn:  # noqa: ASYNC109 (HTTP timeout)
        try:
            async with httpx.AsyncClient(timeout=timeout, transport=self.transport) as client:
                response = await client.post(self.base_url.rstrip("/") + "/api/chat", json={
                    "model": self.name, "stream": False, "messages": messages, "tools": tools,
                    "options": {"temperature": 0, "seed": self.seed, "num_ctx": 8192,
                                "num_predict": 700}})
                response.raise_for_status()
                body = response.json()
            message = body["message"]
            calls = []
            for raw in message.get("tool_calls") or []:
                fn = raw["function"]
                args = fn.get("arguments") or {}
                if isinstance(args, str):
                    args = json.loads(args)
                if not isinstance(args, dict):
                    raise ValueError("tool arguments must be an object")
                calls.append(ToolCall(str(fn["name"]), args))
            raw = json.dumps({"message": message, "done_reason": body.get("done_reason"),
                              "eval_count": body.get("eval_count")}, ensure_ascii=False)
            return ChatTurn(str(message.get("content") or ""), calls,
                            body.get("prompt_eval_count"), body.get("eval_count"), raw[:2000])
        except (httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
            raise DependencyUnavailable(f"controller call failed ({self.name})") from exc


@dataclass
class ControllerUsage:
    calls: int = 0
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    elapsed_ms: float = 0    # controller model time only (excluded from the Worker deadline)
    tool_calls: list[str] = field(default_factory=list)   # in call order, e.g. ["rag", "database"]
    invalid_calls: list[str] = field(default_factory=list)  # unknown tool / bad arguments
    finished: bool = False   # the model called final_answer
    hit_cap: bool = False    # stopped by max_tool_calls / max_turns without final_answer
    use_rag: bool | None = None
    use_data: bool | None = None

    def add_tokens(self, prompt: int | None, completion: int | None) -> None:
        if isinstance(prompt, int):
            self.prompt_tokens = (self.prompt_tokens or 0) + prompt
        if isinstance(completion, int):
            self.completion_tokens = (self.completion_tokens or 0) + completion


@dataclass
class SingleRun:
    response: FinalResponse
    controller: ControllerUsage


def show_goal() -> bool:
    """Main arm: the task type is visible (same input as the Supervisor). Supplementary arm:
    CHAP12_SINGLE_SHOW_GOAL=0 removes it."""
    return os.getenv("CHAP12_SINGLE_SHOW_GOAL", "1") != "0"


def user_message(request: AnalysisRequest, with_goal: bool) -> str:
    lines = []
    if with_goal:
        lines.append(f"Task type: {request.goal}")
    if request.data_request is not None:
        lines.append("Data request: " + request.data_request.model_dump_json(exclude_none=True))
    lines.append("Question:\n" + request.query)
    return "\n".join(lines)


def tool_report(result: WorkerResult) -> str:
    """What the controller sees of a Worker result (short; payloads stay with the program)."""
    out: dict[str, Any] = {"status": result.status}
    if result.error is not None:
        out["error"] = result.error.message[:200]
    payload = result.payload
    if isinstance(payload, RagPayload):
        out |= {"answer": payload.answer[:1500], "rag_status": payload.rag_status,
                "cited_documents": [c.doc_id for c in payload.citations]}
    elif isinstance(payload, DbPayload):
        out["result"] = _data_sentence(payload)[:1500]
    return json.dumps(out, ensure_ascii=False)


class SingleAgent:
    def __init__(self, workers: dict[str, Worker], controller: ToolChatModel,
                 limits: BudgetLimits | None = None, *, max_tool_calls: int = 4,
                 max_turns: int = 6, prompt_version: str | None = None,
                 with_goal: bool | None = None,
                 controller_deadline: float | None = None) -> None:
        self.workers, self.controller = workers, controller
        self.limits = limits or BudgetLimits()
        self.max_tool_calls, self.max_turns = max_tool_calls, max_turns
        self.prompt_version: str = prompt_version or os.getenv("CHAP12_CONTROLLER_PROMPT",
                                                               "") or PROMPT_VERSION
        if self.prompt_version not in SYSTEM_PROMPTS:
            raise ValueError(f"unknown controller prompt {self.prompt_version}")
        self.with_goal = show_goal() if with_goal is None else with_goal
        self.controller_deadline = controller_deadline if controller_deadline is not None else \
            float(os.getenv("CHAP12_CONTROLLER_DEADLINE_SECONDS", "150"))

    async def run(self, request: AnalysisRequest, ctx: TrustedContext) -> SingleRun:
        run_id = uuid.uuid4().hex
        budget = Budget(self.limits)
        trace: list[TraceEvent] = []
        usage = ControllerUsage()

        def event(node: str, name: str, detail: str = "") -> None:
            trace.append(TraceEvent(at_ms=round(budget.elapsed_ms(), 2), node=node, event=name,
                                    detail=detail[:300]))

        offered = [w for w in ("rag", "database") if w in ctx.allowed_workers and w in
                   self.workers]
        results: list[WorkerResult] = []   # every tool result, in call order
        latest: dict[str, WorkerResult] = {}
        failure: str | None = None         # run-level failure: timeout / failed
        answer = ""
        if not offered:
            # Same as the Supervisor's global denial: no model call, no Worker call.
            event("controller", "denied", "no authorized tool; zero calls")
            spec = TaskSpec(task_id="S0-denied", worker="rag")
            denied = WorkerResult.model_validate({
                "run_id": run_id, "task_id": spec.task_id, "worker": "rag",
                "status": "permission_denied", "error": {"category": "permission_denied",
                                                         "message": "subject is not authorized"}})
            return self._render(run_id, request, [], [denied], "permission_denied", [], "",
                                budget, trace, usage)
        catalogue = tools_for(self.prompt_version)
        tools = [catalogue[w] for w in offered] + [FINAL_TOOL]
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPTS[self.prompt_version]},
            {"role": "user", "content": user_message(request, self.with_goal)}]
        plan: list[TaskSpec] = []
        try:
            for _turn in range(self.max_turns):
                ctl_left = self.controller_deadline - usage.elapsed_ms / 1000
                if budget.remaining() <= 0 or ctl_left <= 0:
                    failure = "timeout"
                    event("controller", "timeout", "worker" if budget.remaining() <= 0
                          else "controller")
                    break
                usage.calls += 1
                t0 = time.monotonic()
                try:
                    turn = await asyncio.wait_for(
                        self.controller.chat(messages, tools, timeout=ctl_left + 0.5),
                        timeout=ctl_left + 0.5)
                finally:
                    spent = time.monotonic() - t0
                    usage.elapsed_ms += spent * 1000
                    budget.started += spent  # controller time is off the Worker clock
                usage.add_tokens(turn.prompt_tokens, turn.completion_tokens)
                messages.append({"role": "assistant", "content": turn.content,
                                 "tool_calls": [{"function": {"name": c.name,
                                                              "arguments": c.arguments}}
                                                for c in turn.tool_calls]})
                final = next((c for c in turn.tool_calls if c.name == "final_answer"), None)
                work = [c for c in turn.tool_calls if c.name != "final_answer"]
                if final is not None and not work:
                    usage.finished = True
                    answer = str(final.arguments.get("answer") or "")
                    usage.use_rag = bool(final.arguments.get("use_rag"))
                    usage.use_data = bool(final.arguments.get("use_data"))
                    event("controller", "final", f"use_rag={usage.use_rag};"
                                                 f"use_data={usage.use_data}")
                    break
                if not turn.tool_calls:
                    # Plain text without final_answer: treated as the final answer; publishes
                    # whatever useful results exist (logged, counted in the report).
                    answer = turn.content
                    event("controller", "final_text",
                          "no final_answer call; raw=" + (turn.raw or repr(turn.content))[:270])
                    break
                if len(usage.tool_calls) + len(work) > self.max_tool_calls:
                    usage.hit_cap = True
                    event("controller", "cap", f"{len(usage.tool_calls) + len(work)} calls")
                    break
                handles: dict[int, asyncio.Task[WorkerResult]] = {}
                specs: dict[int, TaskSpec] = {}
                replies: dict[int, str] = {}
                for i, call in enumerate(work):
                    worker = TOOL_WORKER.get(call.name)
                    if worker not in offered:
                        usage.invalid_calls.append(call.name)
                        replies[i] = json.dumps({"status": "failed",
                                                 "error": f"unknown tool {call.name}"})
                        continue
                    try:
                        payload = self._input(worker, call.arguments, request)
                    except ValueError as exc:
                        usage.invalid_calls.append(call.name)
                        replies[i] = json.dumps({"status": "failed",
                                                 "error": f"invalid arguments: {exc}"[:300]})
                        continue
                    usage.tool_calls.append(worker)
                    spec = TaskSpec(task_id=f"S{len(usage.tool_calls)}-{worker}",
                                    worker=worker)
                    plan.append(spec)
                    specs[i] = spec
                    event(worker, "dispatched", spec.task_id)
                    handles[i] = asyncio.create_task(self.workers[worker].run(
                        run_id, spec.task_id, payload, ctx, budget))
                if handles:
                    done, pending = await asyncio.wait(handles.values(),
                                                       timeout=budget.remaining() + 0.5)
                    for handle in pending:
                        handle.cancel()
                    if pending:
                        await asyncio.gather(*pending, return_exceptions=True)
                    for i, handle in handles.items():
                        spec = specs[i]
                        if handle in pending:
                            result = self._synthetic(run_id, spec, "timeout", "timeout",
                                                     "cancelled at request deadline")
                        elif handle.exception() is not None:
                            result = self._synthetic(run_id, spec, "failed", "internal",
                                                     type(handle.exception()).__name__)
                        else:
                            result = handle.result()
                        results.append(result)
                        latest[result.worker] = result
                        replies[i] = tool_report(result)
                        event(spec.worker, "result", result.status)
                for i, call in enumerate(work):
                    messages.append({"role": "tool", "tool_name": call.name,
                                     "content": replies[i]})
                if final is not None:  # final_answer mixed with work: ask again after results
                    event("controller", "final_ignored", "final_answer sent with tool calls")
            else:
                usage.hit_cap = True
                event("controller", "cap", f"{self.max_turns} turns")
        except TimeoutError:
            failure = "timeout"
            event("controller", "timeout")
        except DependencyUnavailable as exc:
            failure = "failed"
            event("controller", "failed", str(exc))

        if failure is None and usage.hit_cap:
            failure = "failed"  # pre-registered: hitting the call cap counts as a failure
        use_rag = usage.use_rag if usage.finished else True
        use_data = usage.use_data if usage.finished else True
        published: list[WorkerResult] = []
        rag, db = latest.get("rag"), latest.get("database")
        if use_rag and rag is not None and rag.status in USEFUL:
            published.append(rag)
        if use_data and db is not None and db.status in USEFUL | {"no_data"}:
            published.append(db)
        if failure is not None:
            # Pre-registered: timeout / failure / call cap count as failures, so nothing that a
            # Worker returned before the run failed is published (fixed after the smoke run).
            published = []
        if failure is not None:
            status = failure
        elif published:
            status = merge([r.status for r in published])
        else:
            errors: list[str] = [r.status for r in results if r.status in
                      {"permission_denied", "timeout", "failed"}]
            status = merge(errors) if errors else "no_data"
        notes = [] if failure is None else [f"控制模型未完成（{failure}）"]
        return self._render(run_id, request, plan, published, status, notes, answer, budget,
                            trace, usage, all_results=results)

    @staticmethod
    def _input(worker: str, args: dict[str, Any], request: AnalysisRequest
               ) -> RagInput | DbInput:
        """Model arguments -> the Worker's own input contract (validated; extra keys refused).
        Normalisation matches planner.db_input: an omitted query is the user's question and an
        omitted product is inferred by the DB Worker."""
        if worker == "rag":
            query = str(args.get("query") or request.query)[:4000]
            return RagInput(query=query)
        clean = {k: v for k, v in args.items() if v not in (None, "")}
        clean.setdefault("query", request.query)
        named = clean.get("product") is not None
        clean |= {"product_source": "model_pick" if named else "query_literal",
                  "infer_product": not named}
        try:
            return DbInput.model_validate(clean)
        except Exception as exc:  # pydantic ValidationError
            raise ValueError(str(exc).splitlines()[0]) from exc

    @staticmethod
    def _synthetic(run_id: str, task: TaskSpec, status: str, category: str,
                   message: str) -> WorkerResult:
        return WorkerResult.model_validate({
            "run_id": run_id, "task_id": task.task_id, "worker": task.worker, "status": status,
            "error": WorkerError.model_validate({"category": category, "message": message})})

    @staticmethod
    def _render(run_id: str, request: AnalysisRequest, plan: list[TaskSpec],
                published: list[WorkerResult], status: str, notes: list[str], answer: str,
                budget: Budget, trace: list[TraceEvent], usage: ControllerUsage,
                all_results: list[WorkerResult] | None = None) -> SingleRun:
        citations = []
        data = None
        for result in published:
            if isinstance(result.payload, RagPayload) and result.status in USEFUL:
                citations = result.payload.citations
            elif isinstance(result.payload, DbPayload):
                data = result.payload
        text = answer.strip() or "未能给出有证据支持的结果。"
        worker_usage = Usage(
            llm_calls=budget.used["llm"], embedding_calls=budget.used["embedding"],
            db_queries=budget.used["db"], tool_calls=budget.used["tool"],
            sql_statements=budget.used["sql"], local_compute=budget.used["local"],
            embedding_cache_hits=budget.embedding_cache_hits,
            prompt_tokens=budget.prompt_tokens, completion_tokens=budget.completion_tokens,
            tokens=None if budget.prompt_tokens is None and budget.completion_tokens is None
            else (budget.prompt_tokens or 0) + (budget.completion_tokens or 0),
            elapsed_ms=budget.elapsed_ms())
        response = FinalResponse(
            run_id=run_id, status=status, goal=request.goal,  # type: ignore[arg-type]
            plan=plan, answer=text, citations=citations, data_result=data, limitations=notes,
            worker_results=all_results if all_results is not None else published,
            usage=worker_usage, trace=trace)
        return SingleRun(response=response, controller=usage)
