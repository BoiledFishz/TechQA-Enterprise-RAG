"""Data checks before anything is evaluated or served.

    python -m evaluation.chap12_data_audit --splits tune        # needs ../.rag_data/chap12_*.sqlite
Exit code: 0 no error, 1 at least one error. Warnings describe the data and do not fail.

Errors: the index differs from its approved digest; empty documents; documents that contain
instructions to a model; key material; a gold document missing from the index; a question used
twice across the task sets, other than the known ones. Warnings: those known repeats, duplicate
bodies, missing product or date, e-mail addresses.
Reads only; prints document ids and counts, never document text.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from typing import Any

from rag.techqa.data import ROOT

from agents.chap12.guard import check_document, normalize
from agents.chap12.integrity import approved

HERE = Path(__file__).resolve().parent / "chap12"
FOLDERS = {"sample": HERE, "tune": HERE / "tune", "confirm": HERE / "confirm",
           "confirm2": HERE / "confirm2"}
KEYS = re.compile(r"-----BEGIN (?:\w+ )?PRIVATE KEY-----\s*[A-Za-z0-9+/]{40}|\bAKIA[0-9A-Z]{16}\b")
EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b")
ERRORS = ("not_approved", "empty", "instructions_to_model", "key_material", "gold_missing")
SHOWN = 10
# Found on 2026-12-27: the official training file holds the same question under two IDs, and the
# splits were drawn by ID. The task sets are frozen; results on them are reported with this known.
KNOWN_REPEATS = {("TRAIN_Q022", "TRAIN_Q340"), ("TRAIN_Q024", "TRAIN_Q505"),
                 ("TRAIN_Q358", "TRAIN_Q398"), ("TRAIN_Q373", "TRAIN_Q516"),
                 ("TRAIN_Q402", "TRAIN_Q551"), ("TRAIN_Q455", "TRAIN_Q593")}


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text("utf-8").splitlines() if x.strip()]


def audit_index(path: Path, gold: set[str]) -> dict[str, Any]:
    found: dict[str, list[str]] = defaultdict(list)
    bodies: dict[str, list[str]] = defaultdict(list)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        ids = set()
        for doc, title, text in db.execute("SELECT doc_id, title, text FROM docs"):
            ids.add(doc)
            if not text.strip():
                found["empty"].append(doc)
            else:
                bodies[hashlib.sha256(normalize(text).encode()).hexdigest()].append(doc)
            if check_document(text) or check_document(title):
                found["instructions_to_model"].append(doc)
            if KEYS.search(text):
                found["key_material"].append(doc)
            if EMAIL.search(text):
                found["email_address"].append(doc)
        for doc, product, date in db.execute(
                "SELECT doc_id, product_id, published_date FROM technotes"):
            if not product:
                found["no_product"].append(doc)
            if not date:
                found["no_date"].append(doc)
    found["duplicate_body"] = [d for group in bodies.values() if len(group) > 1
                               for d in group[1:]]
    found["gold_missing"] = sorted(gold - ids)
    if approved(path) is None:
        found["not_approved"] = [path.name]
    checks = {name: {"level": "error" if name in ERRORS else "warning", "count": len(found[name]),
                     "examples": sorted(found[name])[:SHOWN]}
              for name in (*ERRORS, "duplicate_body", "no_product", "no_date", "email_address")}
    return {"documents": len(ids), "checks": checks}


def repeated_questions() -> list[dict[str, Any]]:
    """Questions that occur more than once over all task sets, compared on normalised text."""
    seen: dict[str, list[tuple[str, dict[str, Any], dict[str, Any]]]] = defaultdict(list)
    for name, folder in FOLDERS.items():
        gold = {g["task_id"]: g for g in read_jsonl(folder / "gold.jsonl")}
        for task in read_jsonl(folder / "tasks.jsonl"):
            seen[normalize(task["query"])].append((name, task, gold[task["task_id"]]))
    out = []
    for uses in seen.values():
        if len(uses) > 1:
            ids = sorted(str(task["question_id"]) for _, task, _ in uses)
            out.append({"question_ids": ids, "splits": [name for name, _, _ in uses],
                        "labels_disagree": len({(g.get("answerable"), g.get("document"))
                                                for _, _, g in uses}) > 1,
                        "known": tuple(ids) in KNOWN_REPEATS})
    return sorted(out, key=lambda x: x["question_ids"])


def audit(splits: list[str], data: Path) -> dict[str, Any]:
    report: dict[str, Any] = {"splits": {}, "repeated_questions": repeated_questions()}
    errors = [f"question used twice: {', '.join(r['question_ids'])}"
              for r in report["repeated_questions"] if not r["known"]]
    for split in splits:
        gold = {g["document"] for g in read_jsonl(FOLDERS[split] / "gold.jsonl")
                if g.get("answerable") == "Y"}
        result = audit_index(data / f"chap12_{split}.sqlite", gold)
        report["splits"][split] = result
        errors += [f"{split}: {name} ({c['count']})" for name, c in result["checks"].items()
                   if c["level"] == "error" and c["count"]]
    return report | {"errors": errors}


def main() -> None:
    parser = argparse.ArgumentParser(description="Chap12 data audit")
    parser.add_argument("--splits", default="sample,tune,confirm,confirm2")
    parser.add_argument("--data", type=Path, default=ROOT / ".rag_data")
    parser.add_argument("--json", type=Path, default=None)
    args = parser.parse_args()
    report = audit([s for s in args.splits.split(",") if s], args.data)
    text = json.dumps(report, ensure_ascii=False, indent=1) + "\n"
    if args.json:
        args.json.write_text(text, "utf-8")
    print(text)
    raise SystemExit(1 if report["errors"] else 0)


if __name__ == "__main__":
    main()
