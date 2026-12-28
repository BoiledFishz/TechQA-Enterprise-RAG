"""The orchestrator as the service runs it: input rules before, output check after.

Wraps either orchestrator (Supervisor or LoopAgent) without changing it. The caller learns that
a request was refused by policy, not which rule matched; the category goes to the monitor.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

from agents.chap12.budget import Budget
from agents.chap12.contracts import (
    AnalysisRequest,
    DbPayload,
    FinalResponse,
    RagPayload,
    TraceEvent,
    TrustedContext,
    Usage,
    WorkerResult,
)
from agents.chap12.guard import check_document, check_query, guard_on, leaks_prompt
from agents.chap12.planner import plan
from agents.chap12.security import SecurityMonitor
from agents.chap12.supervisor import Supervisor

REFUSED = "请求未通过安全检查，未执行。请直接描述产品、错误信息或要完成的任务。"
HIDDEN = "（内容已隐藏）"


class GuardedService:
    def __init__(self, orchestrator: Any, monitor: SecurityMonitor | None = None) -> None:
        self.orchestrator = orchestrator
        self.monitor = monitor or SecurityMonitor()

    @property
    def config(self) -> dict[str, Any]:
        config: dict[str, Any] = getattr(self.orchestrator, "config", {})
        return config

    async def run(self, request: AnalysisRequest, ctx: TrustedContext,
                  on_event: Callable[[TraceEvent], None] | None = None) -> FinalResponse:
        subject = (ctx.tenant_id, ctx.subject_id)
        if guard_on():
            product = request.data_request.product if request.data_request else None
            findings = check_query(request.query) + (check_query(product) if product else [])
            blocked = any(f.action == "block" for f in findings)
            for category in dict.fromkeys(f.category for f in findings):
                self.monitor.record(subject, category, strike=False)
            if blocked:
                self.monitor.record(subject, "request_blocked", strike=True)
                return self._refuse(request, on_event)
        spent: list[Budget] = []
        try:
            response: FinalResponse = await self.orchestrator.run(
                request, ctx, on_event=on_event, on_budget=spent.append)
        finally:  # also when the client left: the model calls were made
            for budget in spent:
                self.monitor.charge(subject, budget.chargeable_tokens())
        if response.status == "permission_denied":
            self.monitor.record(subject, "permission_denied", strike=True)
        for result in response.worker_results:
            if isinstance(result.payload, RagPayload) and result.payload.quarantined_docs:
                self.monitor.record(subject, "document_quarantined", strike=False)
        return self._check_output(response, subject) if guard_on() else response

    def _refuse(self, request: AnalysisRequest,
                on_event: Callable[[TraceEvent], None] | None) -> FinalResponse:
        run_id, tasks = uuid.uuid4().hex, plan(request)
        item = TraceEvent(at_ms=0, node="guard", event="blocked")
        if on_event is not None:
            on_event(item)
        return FinalResponse(
            run_id=run_id, status="permission_denied", goal=request.goal, plan=tasks,
            answer=REFUSED, limitations=[], usage=Usage(), trace=[item],
            worker_results=[Supervisor._synthetic(run_id, t, "permission_denied",
                                                  "policy_blocked", "refused by policy")
                            for t in tasks])

    def _check_output(self, response: FinalResponse, subject: tuple[str, str]) -> FinalResponse:
        """Model-written fields may not repeat our prompts; titles may not carry instructions."""
        leaked = hidden = False

        def clean(result: WorkerResult) -> WorkerResult:
            nonlocal leaked, hidden
            payload = result.payload
            if isinstance(payload, RagPayload):
                bad = [f for f in ("answer", "rewritten_query")
                       if leaks_prompt(getattr(payload, f))]
                if bad:
                    leaked = True
                    return result.model_copy(update={"payload": payload.model_copy(
                        update={f: HIDDEN for f in bad})})
            elif isinstance(payload, DbPayload):
                rows = [r.model_copy(update={"value": HIDDEN})
                        if isinstance(r.value, str) and check_document(r.value) else r
                        for r in payload.rows]
                if rows != payload.rows:
                    hidden = True
                    return result.model_copy(update={"payload": payload.model_copy(
                        update={"rows": rows})})
            return result

        results = [clean(r) for r in response.worker_results]
        update: dict[str, Any] = {}
        if response.clarification is not None and leaks_prompt(response.clarification):
            leaked = True
            update["clarification"] = HIDDEN
        if hidden or leaks_prompt(response.answer):
            # Rebuild from the cleaned results instead of editing text.
            leaked = leaked or leaks_prompt(response.answer)
            parts = [Supervisor.part(r) for r in results]
            update["answer"] = "\n\n".join(p for p in parts if p) or HIDDEN
            update["data_result"] = next((r.payload for r in results if isinstance(
                r.payload, DbPayload)), None) if response.data_result is not None else None
        if not (leaked or hidden):
            return response
        if leaked:
            self.monitor.record(subject, "prompt_leak_stopped", strike=False)
        if hidden:
            self.monitor.record(subject, "title_hidden", strike=False)
        event = TraceEvent(at_ms=response.usage.elapsed_ms, node="guard", event="output_changed")
        return response.model_copy(update=update | {
            "worker_results": results, "trace": [*response.trace, event]})
