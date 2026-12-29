"""Program-enforced request budget: deadline plus per-kind call caps.

A call is reserved *before* it starts; failed, retried or cancelled calls still consume budget.
The current budget/worker travel in ContextVars so shared, already-built Project 1 components
(model, reranker embedder) are metered without rebuilding them per request.
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Literal

from pydantic import Field

from agents.chap12.contracts import Strict

# llm: model generations; embedding: nomic embedding requests (cache misses);
# db: logical DB Worker queries/inferences; tool: Worker invocations;
# sql: every individual SQL statement (RAG BM25/parents and DB Worker);
# local: local model compute (MiniLM query encoding); controller: routing decisions of the loop
# orchestrator, model calls too but with a limit of their own.
Kind = Literal["llm", "embedding", "db", "tool", "sql", "local", "controller"]


UNREPORTED_CALL_TOKENS = 1000


class BudgetExhausted(RuntimeError):
    def __init__(self, kind: str, detail: str) -> None:
        super().__init__(f"{kind} budget exhausted: {detail}")
        self.kind = kind


class BudgetLimits(Strict):
    deadline_seconds: float = Field(default=150, gt=0, le=900)
    max_llm_calls: int = Field(default=8, ge=0, le=64)
    # Loop orchestrator only, on top of max_llm_calls and reported separately. LoopAgent sets it;
    # 0 when max_llm_calls is 0, because that means "no model calls".
    max_controller_calls: int = Field(default=0, ge=0, le=64)
    max_embedding_calls: int = Field(default=4, ge=0, le=64)
    max_db_queries: int = Field(default=4, ge=0, le=64)
    max_tool_calls: int = Field(default=4, ge=0, le=64)
    max_sql_statements: int = Field(default=400, ge=0, le=10000)
    max_local_compute: int = Field(default=16, ge=0, le=256)


class Budget:
    def __init__(self, limits: BudgetLimits, clock: Any = time.monotonic) -> None:
        self.limits, self.clock = limits, clock
        self.started = clock()
        self.used: dict[str, int] = {"llm": 0, "embedding": 0, "db": 0, "tool": 0, "sql": 0,
                                     "local": 0, "controller": 0}
        # Informational: texts served from the nomic embedding cache (no external call).
        self.embedding_cache_hits = 0
        # Observed model tokens; None until a response actually reports them.
        self.prompt_tokens: int | None = None
        self.completion_tokens: int | None = None
        self.by_worker: dict[str, dict[str, int]] = {}
        self.token_reports = 0  # model calls that reported their tokens
        self.stages: dict[str, float] = {}  # stage -> milliseconds, failed calls included
        self._lock = threading.Lock()

    def cap(self, kind: Kind) -> int:
        return {
            "llm": self.limits.max_llm_calls,
            "embedding": self.limits.max_embedding_calls,
            "db": self.limits.max_db_queries,
            "tool": self.limits.max_tool_calls,
            "sql": self.limits.max_sql_statements,
            "local": self.limits.max_local_compute,
            "controller": self.limits.max_controller_calls,
        }[kind]

    def remaining(self) -> float:
        return max(0.0, self.limits.deadline_seconds - self._elapsed())

    def elapsed_ms(self) -> float:
        return self._elapsed() * 1000

    def _elapsed(self) -> float:
        return float(self.clock()) - float(self.started)

    def reserve(self, kind: Kind, worker: str = "supervisor") -> None:
        with self._lock:
            if self.remaining() <= 0:
                raise BudgetExhausted("deadline", f"{self.limits.deadline_seconds}s elapsed")
            if self.used[kind] >= self.cap(kind):
                raise BudgetExhausted(kind, f"call {self.used[kind] + 1} > cap {self.cap(kind)}")
            self.used[kind] += 1
            counts = self.by_worker.setdefault(worker, {k: 0 for k in self.used})
            counts[kind] += 1

    def record_cache_hits(self, count: int) -> None:
        with self._lock:
            self.embedding_cache_hits += count

    def record_tokens(self, prompt: Any, completion: Any) -> None:
        with self._lock:
            known = [isinstance(x, int) and not isinstance(x, bool) for x in (prompt, completion)]
            if known[0]:
                self.prompt_tokens = (self.prompt_tokens or 0) + prompt
            if known[1]:
                self.completion_tokens = (self.completion_tokens or 0) + completion
            self.token_reports += all(known)  # an incomplete report is still estimated

    def chargeable_tokens(self) -> int:
        """Observed tokens plus an estimate for calls that never reported any, so that leaving
        early or failing does not make a model call free."""
        with self._lock:
            unreported = max(0, self.used["llm"] + self.used["controller"]
                             - self.token_reports)
            return ((self.prompt_tokens or 0) + (self.completion_tokens or 0)
                    + unreported * UNREPORTED_CALL_TOKENS)

    @contextmanager
    def stage(self, name: str) -> Iterator[None]:
        started = float(self.clock())
        try:
            yield
        finally:
            spent = (float(self.clock()) - started) * 1000
            with self._lock:
                self.stages[name] = self.stages.get(name, 0.0) + spent

    def stage_ms(self) -> dict[str, float]:
        with self._lock:
            return {k: round(v, 1) for k, v in sorted(self.stages.items())}

    def worker_count(self, worker: str, kind: Kind) -> int:
        return self.by_worker.get(worker, {}).get(kind, 0)


CURRENT: ContextVar[tuple[Budget, str] | None] = ContextVar("chap12_budget", default=None)


@contextmanager
def metered(budget: Budget, worker: str) -> Iterator[None]:
    token = CURRENT.set((budget, worker))
    try:
        yield
    finally:
        CURRENT.reset(token)


def charge(kind: Kind) -> None:
    """Reserve against the active request budget. Outside a request (e.g. tests) is a no-op.

    Called immediately before every external or expensive call, including from worker
    threads (asyncio.to_thread copies the context). After the deadline it raises, so a thread
    abandoned by a cancelled coroutine cannot start any further call."""
    active = CURRENT.get()
    if active is not None:
        active[0].reserve(kind, active[1])


def deadline_remaining() -> float | None:
    active = CURRENT.get()
    return None if active is None else active[0].remaining()


@contextmanager
def timed(name: str) -> Iterator[None]:
    """Time a stage of the active request; a no-op outside a request."""
    active = CURRENT.get()
    if active is None:
        yield
        return
    with active[0].stage(name):
        yield


STAGES = (("KIND: ANSWER_JUDGE", "judge"), ("KIND: PRODUCT_PICK", "product_pick"),
          ("KIND: ANSWER_VERIFY", "verify"), ("KIND: ANSWER_GRADE", "verify"),
          ("KIND: ANSWERABILITY_SELECT", "select"), ("Rewrite a user question", "rewrite"),
          ("Answer an enterprise", "select"))


def stage_of(prompt: str) -> str:
    return next((name for start, name in STAGES if prompt.startswith(start)), "other_llm")


class BudgetedModel:
    """StructuredModel proxy: reserves one LLM call before each generation."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    async def generate(self, prompt: str, schema: dict[str, Any]) -> str:
        charge("llm")
        with timed(stage_of(prompt)):
            result: str = await self.inner.generate(prompt, schema)
        return result


class BudgetedEmbedder:
    """Reranker embedding proxy: one reservation per embedding batch request."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        charge("embedding")
        self.last_batch_size = len(texts)
        result: list[list[float]] = await self.inner.embed_documents(texts)
        # Checked here because the reranker caches what it gets: one bad vector would break every
        # later request with the same text.
        if len({len(v) for v in result}) > 1 or not all(
                v and all(math.isfinite(x) for x in v) for v in result):
            raise ValueError("the embedding service returned unusable vectors")
        return result
