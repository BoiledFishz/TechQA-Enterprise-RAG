"""Metered wrappers for reused Project 1 components (no Project 1 code is modified)."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import sqlite3
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import closing, contextmanager
from typing import Any

from rag.techqa.index import TechQAIndex, tokens
from rag.techqa.retrieval import TechQAReranker

from agents.chap12.budget import CURRENT, charge, deadline_remaining

LOGGER = logging.getLogger(__name__)


class MeteredConnection:
    """sqlite3 connection proxy: one `sql` reservation (and deadline check) per statement."""

    def __init__(self, inner: sqlite3.Connection) -> None:
        self.inner = inner

    def execute(self, sql: str, params: Any = ()) -> sqlite3.Cursor:
        charge("sql")
        return self.inner.execute(sql, params)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


@contextmanager
def metered_connection(db: sqlite3.Connection) -> Iterator[MeteredConnection]:
    remaining = deadline_remaining()
    if remaining is not None:
        stop = time.monotonic() + remaining
        db.set_progress_handler(lambda: int(time.monotonic() > stop), 1000)
    yield MeteredConnection(db)


class MeteredIndex(TechQAIndex):
    """TechQAIndex whose every SQL statement is metered and deadline-interruptible."""

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        with super().connect() as db, metered_connection(db) as metered:
            # Project 1 waits 30 s for a lock; the request would be over, its thread would not.
            db.execute("PRAGMA busy_timeout = 2000")
            yield metered  # type: ignore[misc]

    def match_expression(self, db: Any, query: str) -> str:
        """The FTS5 expression that TechQAIndex.search builds inline (Project 1, not modified).

        Kept identical so that a filtered search ranks like the unfiltered one;
        tests/chap12/test_product_search.py compares the two orders."""
        terms = Counter(tokens(query))
        if not terms:
            return ""
        title_terms = set(tokens(query.splitlines()[0]))
        count = int(self.manifest["document_count"])
        weights = {}
        for term in terms:
            row = db.execute("SELECT doc FROM vocabulary WHERE term=?", (term,)).fetchone()
            df = row[0] if row else max(10, count // 100)
            weights[term] = math.log1p(count / (df + 1)) * (1.5 if term in title_terms else 1)
        chosen = sorted(terms, key=lambda t: weights[t], reverse=True)[:24]
        return " OR ".join('"' + term + '"' for term in chosen)


# Vector length of the embedding models in use. A length is a property of the model, so a vector of
# another length is damage, whether it comes from the service or from the cache.
DIMENSIONS = {"nomic-embed-text": 768}


def usable(vector: Any, dimension: int | None) -> bool:
    try:
        return _usable(vector, dimension)
    except OverflowError:  # an integer too large for a float
        return False


def _usable(vector: Any, dimension: int | None) -> bool:
    return (isinstance(vector, list) and bool(vector)
            and (dimension is None or len(vector) == dimension)
            and all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
                    for x in vector) and any(vector))


class CountingReranker(TechQAReranker):
    """The Project 1 reranker with its cache checked on both sides, and cache hits counted.

    Same table and keys as Project 1. A damaged cached vector is fetched again and replaced; a
    damaged new vector fails the call before anything is written, so the pipeline falls back to
    the fused order for this request only."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.dimension = DIMENSIONS.get(str(self.embedder.model).split(":")[0])

    async def embeddings(self, texts: list[str]) -> list[list[float]]:
        self.cache.parent.mkdir(parents=True, exist_ok=True)
        keys = [hashlib.sha256((self.embedder.model + ":v1:" + t).encode()).hexdigest()
                for t in texts]
        found: dict[str, list[float]] = {}
        with closing(sqlite3.connect(self.cache)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS embeddings (key TEXT PRIMARY KEY, vector TEXT)")
            for key in dict.fromkeys(keys):
                row = db.execute("SELECT vector FROM embeddings WHERE key=?", (key,)).fetchone()
                vector = _parsed(row[0]) if row else None
                if usable(vector, self.dimension):
                    found[key] = vector  # type: ignore[assignment]
                elif row:
                    LOGGER.warning("Damaged vector in the rerank cache; fetching it again")
        # A model whose length is unknown: at least one length within the request.
        lengths = Counter(len(v) for v in found.values())
        dimension = self.dimension or (lengths.most_common(1)[0][0] if lengths else None)
        found = {k: v for k, v in found.items() if usable(v, dimension)}
        missing = [key for key in dict.fromkeys(keys) if key not in found]
        if missing:
            vectors = await self.embedder.embed_documents([texts[keys.index(k)] for k in missing])
            dimension = dimension or len(vectors[0])
            if len(vectors) != len(missing) or not all(usable(v, dimension) for v in vectors):
                raise ValueError("the embedding service returned unusable vectors")
            found.update(zip(missing, vectors, strict=True))
            with closing(sqlite3.connect(self.cache)) as db:
                db.executemany("INSERT OR REPLACE INTO embeddings VALUES (?,?)",
                               [(k, json.dumps(found[k])) for k in missing])
                db.commit()
        active = CURRENT.get()
        if active is not None:
            active[0].record_cache_hits(len(texts) - len(missing))
        return [found[key] for key in keys]


def _parsed(text: Any) -> Any:
    try:
        return json.loads(text)
    except (TypeError, ValueError):  # TypeError: the column is NULL
        return None
