"""Request-scoped authorization for retrieval (decision D3: filter at retrieval time).

The RAG Worker sets the caller's authorized product IDs here; scoped retrievers read it and
never return, rerank or pass to the model a document outside that scope. Unset (None) means
unrestricted and is used only outside requests (offline studies, tests of the bare tool).

It also records failed retrieval branches. The shared Project 1 pipeline turns an exception in
a branch into an empty list, so without this record an outage looks like "nothing found".
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

PRODUCT_SCOPE: ContextVar[frozenset[str] | None] = ContextVar("chap12_scope", default=None)
# (branch name, exception) of each failed branch of the current retrieval. The list object is
# shared with the tasks that asyncio.gather creates, which only copy the reference.
BRANCH_FAILURES: ContextVar[list[tuple[str, Exception]] | None] = ContextVar(
    "chap12_branch_failures", default=None)
OVERFETCH = 20
OVERFETCH_CAP = 1000


@contextmanager
def product_scope(products: frozenset[str]) -> Iterator[None]:
    token = PRODUCT_SCOPE.set(products)
    try:
        yield
    finally:
        PRODUCT_SCOPE.reset(token)


@contextmanager
def branch_failures() -> Iterator[list[tuple[str, Exception]]]:
    """Collect branch failures inside the block; an enclosing collector receives them too."""
    outer = BRANCH_FAILURES.get()
    failures: list[tuple[str, Exception]] = []
    token = BRANCH_FAILURES.set(failures)
    try:
        yield failures
    finally:
        BRANCH_FAILURES.reset(token)
        if outer is not None:
            outer.extend(failures)


class DocumentScope:
    """doc_id -> official product IDs of the sample snapshot."""

    def __init__(self, index_path: Path) -> None:
        uri = index_path.resolve().as_uri() + "?mode=ro"
        # sqlite3's own `with` ends a transaction but leaves the file open.
        with closing(sqlite3.connect(uri, uri=True)) as db:
            pairs = db.execute("SELECT doc_id, product_id FROM document_products").fetchall()
            docs = [r[0] for r in db.execute("SELECT doc_id FROM technotes")]
        self.products: dict[str, frozenset[str]] = {d: frozenset() for d in docs}
        grouped: dict[str, set[str]] = {}
        for doc_id, product_id in pairs:
            grouped.setdefault(doc_id, set()).add(product_id)
        self.products.update({d: frozenset(p) for d, p in grouped.items()})

    def allowed(self, doc_id: str, scope: frozenset[str] | None) -> bool:
        if scope is None or "*" in scope:
            return True
        return bool(self.products.get(doc_id, frozenset()) & scope)


class ScopedRetriever:
    """Wrap a retriever: over-fetch, then keep only authorized documents, before fusion."""

    def __init__(self, inner: Any, scope: DocumentScope, name: str = "retrieval") -> None:
        self.inner, self.scope, self.name = inner, scope, name

    async def retrieve(self, query: str, *, limit: int = 30,
                       filters: dict[str, Any] | None = None) -> list[Any]:
        try:
            return await self._retrieve(query, limit, filters)
        except Exception as exc:
            failures = BRANCH_FAILURES.get()
            if failures is not None:
                failures.append((self.name, exc))
            raise  # the pipeline logs it and continues with the other branch

    async def _retrieve(self, query: str, limit: int,
                        filters: dict[str, Any] | None) -> list[Any]:
        active = PRODUCT_SCOPE.get()
        if active is None or "*" in active:
            result: list[Any] = await self.inner.retrieve(query, limit=limit, filters=filters)
            return result
        wide = await self.inner.retrieve(query, limit=min(limit * OVERFETCH, OVERFETCH_CAP),
                                         filters=filters)
        kept = [r for r in wide
                if self.scope.allowed(str(r.metadata.get("techqa_document_id")), active)]
        return kept[:limit]
