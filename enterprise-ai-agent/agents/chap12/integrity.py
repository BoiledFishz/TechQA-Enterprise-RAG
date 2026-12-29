"""Is this index the one that was approved?

Text rules cannot recognise a false statement that contains no instruction, such as a changed
phone number. What can be checked is that nobody changed the index after it was built from the
official data: evaluation/chap12/index_digests.json pins a SHA-256 over every row of every
content table. This does not help against wrong content already present in the source data, nor
against a change made while the service runs.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

DIGESTS = Path(__file__).resolve().parents[2] / "evaluation/chap12/index_digests.json"
CONTENT_TABLES = {"index": ["manifest", "docs", "technotes", "document_products", "vocabulary"],
                  "dense": ["manifest", "chunks"]}


def digest(path: Path, kind: str) -> dict[str, Any]:
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    out: dict[str, Any] = {}
    try:
        for table in CONTENT_TABLES[kind]:
            columns = [r[1] for r in db.execute(f"PRAGMA table_info({table})")]
            order = ", ".join(f'"{c}"' for c in columns)
            h = hashlib.sha256()
            rows = 0
            for row in db.execute(f'SELECT {order} FROM "{table}" ORDER BY {order}'):
                h.update(json.dumps([r.hex() if isinstance(r, bytes) else r for r in row],
                                    ensure_ascii=False).encode("utf-8"))
                rows += 1
            out[table] = {"rows": rows, "sha256": h.hexdigest()}
    finally:
        db.close()
    return out


def approved(path: Path, pinned: dict[str, Any] | None = None) -> str | None:
    """The approved split whose index (and dense sidecar, when present) has this content."""
    table: dict[str, Any] = pinned if pinned is not None else (
        json.loads(DIGESTS.read_text("utf-8")) if DIGESTS.is_file() else {})
    found = digest(path, "index")
    sidecar = path.with_suffix(".dense.sqlite")
    vectors = digest(sidecar, "dense") if sidecar.is_file() else None
    for name, entry in table.items():
        if entry.get("index") == found and vectors in (None, entry.get("dense")):
            return str(name)
    return None


def require_approved(path: Path) -> None:
    if os.getenv("CHAP12_ALLOW_UNVERIFIED_INDEX") == "1" or approved(path) is not None:
        return
    raise RuntimeError(
        "the index content does not match any approved digest (evaluation/chap12/"
        "index_digests.json). Rebuild it, or record a reviewed index with `python -m "
        "evaluation.chap12_rebuild_indices --record`; CHAP12_ALLOW_UNVERIFIED_INDEX=1 skips "
        "this check.")
