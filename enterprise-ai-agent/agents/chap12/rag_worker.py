"""RAG Worker: the Project 1 RAGAgent behind the Chap12 Worker contract."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from typing import Protocol

from agents.chap12 import tracing
from agents.chap12.budget import Budget, BudgetExhausted, metered
from agents.chap12.contracts import (
    Citation,
    RagInput,
    RagPayload,
    TrustedContext,
    WorkerError,
    WorkerResult,
)
from agents.chap12.guard import quarantine
from agents.chap12.scope import branch_failures, product_scope
from models.errors import DependencyUnavailable
from models.schemas import AgentRun, QueryRequest

LIMITATIONS = [
    "检索范围仅为本次样本快照（随机 TechQA 训练题的官方候选文档并集），不是全量知识库。",
    "confidence 是证据覆盖启发值，不是校准过的正确概率；引用存在不代表答案事实正确。",
]
SCOPE_LIMITATION = "检索只覆盖调用方被授权的产品文档；其他产品的文档未被检索。"
LOGGER = logging.getLogger(__name__)
BRANCH_NAMES = {"dense": "语义检索", "sparse": "关键词检索"}
RERANK_LIMITATION = "候选文档的重排本次失败，按检索的原始顺序选用文档，可能不是最相关的几篇。"
REWRITE_LIMITATION = "问题改写未成功（模型出错或改写结果未通过校验），直接用原问题检索。"
STATUS = {"answered": "completed", "partial": "partial", "unanswerable": "no_data",
          "clarified": "no_data", "invalid_evidence": "failed"}


class Agent(Protocol):
    async def run(self, request: QueryRequest) -> AgentRun: ...


def doc_id(reference: str) -> str:
    """techqa://ID or techqa:ID:parent -> ID."""
    if reference.startswith("techqa://"):
        return reference.removeprefix("techqa://")
    parts = reference.split(":")
    return parts[1] if len(parts) >= 2 and parts[0] == "techqa" else reference


class RagWorker:
    name = "rag"

    def __init__(self, agent: Agent, *, timeout: float = 140.0) -> None:
        self.agent, self.timeout = agent, timeout

    async def run(self, run_id: str, task_id: str, request: RagInput, ctx: TrustedContext,
                  budget: Budget) -> WorkerResult:
        started = time.monotonic()
        limitations = list(LIMITATIONS)
        if "*" not in ctx.allowed_product_ids:
            limitations.append(SCOPE_LIMITATION)

        def result(status: str, payload: RagPayload | None = None,
                   error: WorkerError | None = None) -> WorkerResult:
            return WorkerResult.model_validate({
                "run_id": run_id, "task_id": task_id, "worker": self.name, "status": status,
                "payload": payload, "error": error, "limitations": limitations,
                "usage": {
                    "llm_calls": budget.worker_count(self.name, "llm"),
                    "embedding_calls": budget.worker_count(self.name, "embedding"),
                    "sql_statements": budget.worker_count(self.name, "sql"),
                    "local_compute": budget.worker_count(self.name, "local"),
                    "tool_calls": budget.worker_count(self.name, "tool"),
                    "elapsed_ms": (time.monotonic() - started) * 1000,
                },
            })

        def error(status: str, category: str, message: str, retryable: bool = False
                  ) -> WorkerResult:
            return result(status, error=WorkerError.model_validate(
                {"category": category, "message": message, "retryable": retryable}))

        if self.name not in ctx.allowed_workers:
            return error("permission_denied", "permission_denied", "RAG is not authorized")
        try:
            budget.reserve("tool", self.name)
            with metered(budget, self.name), product_scope(ctx.allowed_product_ids), \
                    branch_failures() as failures, quarantine() as held:
                run = await asyncio.wait_for(self.agent.run(QueryRequest(query=request.query)),
                                             timeout=min(self.timeout, budget.remaining()))
        except TimeoutError:
            return error("timeout", "timeout", "RAG exceeded its deadline", retryable=True)
        except BudgetExhausted as exc:
            if exc.kind == "deadline":  # same mapping as the DB Worker
                return error("timeout", "timeout", "request deadline reached", retryable=True)
            return error("failed", "budget_exhausted", str(exc))
        except DependencyUnavailable as exc:
            return error("failed", "dependency_unavailable", str(exc), retryable=True)
        except sqlite3.Error:
            LOGGER.exception("Index read failed run=%s", run_id)
            return error("failed", "dependency_unavailable", "index read failed", retryable=True)
        except ValueError as exc:
            return error("failed", "invalid_input", str(exc)[:300])

        failed_branches = list(dict.fromkeys(name for name, _ in failures))
        for name in failed_branches:
            limitations.append(RERANK_LIMITATION if name == "rerank" else
                               f"{BRANCH_NAMES.get(name, name)}本次失败，结果只来自其余检索方式，"
                               "可能遗漏相关文档。")
        if run.trace.rewrite_fallback:
            limitations.append(REWRITE_LIMITATION)
        quarantined = list(dict.fromkeys(name for name, _ in held))
        if quarantined:
            limitations.append(f"有 {len(quarantined)} 篇检索到的文档含有针对模型的指令，"
                               "已隔离，未用于回答。")
        trace, response = run.trace, run.response
        tracing.record("rag", {
            "rewritten_query": trace.rewritten_query, "rewrite_fallback": trace.rewrite_fallback,
            "status": trace.status, "retries": trace.retries,
            "validation_failures": trace.validation_failures[:5],
            "context_tokens": trace.context_tokens,
            "evidence": [{"doc": doc_id(e.source_file), "source_id": e.source_id,
                          "relevance": round(e.relevance, 4), "tokens": e.tokens}
                         for e in trace.evidence],
            "cited": [doc_id(s.source_file) for s in response.sources]})
        status = STATUS.get(trace.status, "failed")
        titles = {e.source_id: e.title for e in trace.evidence}
        excerpts = {e.source_id: e.excerpt for e in trace.evidence}
        payload = RagPayload(
            answer=response.answer,
            citations=[Citation(source_id=s.source_id, doc_id=doc_id(s.source_file),
                                title=titles.get(s.source_id, ""), quote=s.quote,
                                excerpt=excerpts.get(s.source_id, ""))
                       for s in response.sources],
            confidence=response.confidence, rag_status=trace.status,
            rewritten_query=trace.rewritten_query,
            retrieved_doc_ids=list(dict.fromkeys(doc_id(c) for c in trace.candidate_ids)),
            failed_branches=failed_branches, quarantined_docs=quarantined,
        )
        if status == "failed":
            return result(status, payload, WorkerError(
                category="invalid_evidence", message="evidence validation failed after retry"))
        if status in {"completed", "partial"} and not payload.citations:
            # A published answer must carry evidence; otherwise it is not a success.
            return result("no_data", payload)
        return result(status, payload)
