"""Why does the system refuse when it is handed the gold document? (2026-12-07; diagnosis only,
no model calls)

    python -m evaluation.chap12_e10_refusals --index PATH/chap12_tune.sqlite

Reads tune_real_e10_oracle_local (E10 C: oracle retrieval, local 7B selection + 14B judge). For
every answerable task it records where the answer was lost (answered / selector chose nothing /
judge vetoed / other) and replays Project 1's evidence passage choice (`aspect_passages`,
limit 2) on the gold document with the traced rewritten query - exact in oracle mode, since the
retrieved excerpt is empty - to check whether the gold answer reached the model's evidence
(span recall >= 0.5, as E10's gold-span metric). Agreement of the replay with the traced
evidence (passage token counts) is reported. Writes results/chap12/e10_refusals.json.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any

from rag.techqa.evidence import aspect_passages

from agents.rag_agent.text import token_count
from evaluation.chap12_e10 import span_recall

HERE = Path(__file__).resolve().parent
RUN = HERE / "results/chap12/tune_real_e10_oracle_local"


def stage(run: dict[str, Any], layers: dict[str, Any]) -> str:
    selector = layers.get("selector") or {}
    if run.get("answer"):
        return "answered"
    if selector.get("selected") == []:
        return "selector_empty"
    if selector.get("judge"):
        return "judge_veto"
    return "other"


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--index", type=Path, required=True)
    args = p.parse_args()
    db = sqlite3.connect(args.index)
    docs = {d: x for d, x in db.execute("SELECT doc_id, text FROM docs")}
    gold = {g["task_id"]: g for g in map(json.loads, (HERE / "chap12/tune/mixed_gold.jsonl")
                                         .read_text("utf-8").splitlines())}
    runs = {r["task_id"]: r for r in map(json.loads, (RUN / "runs.jsonl")
                                         .read_text("utf-8").splitlines())}
    traces = {t["task_id"]: t for t in map(json.loads, (RUN / "traces.jsonl")
                                           .read_text("utf-8").splitlines())}
    per: dict[str, Any] = {}
    counts: dict[str, Counter[str]] = {}
    agree = compared = 0
    for task_id, g in gold.items():
        if g.get("answerable") != "Y" or task_id not in runs:
            continue
        layers = traces[task_id]["layers"]
        rag = layers.get("rag") or {}
        query = rag.get("rewritten_query") or layers["retrieval"]["query"]
        passages = aspect_passages(query, docs[g["document"]], limit=2, retrieved_excerpt="")
        traced = [e["tokens"] for e in rag.get("evidence") or []]
        if traced:
            compared += 1
            agree += [token_count(x.text) for x in passages][:len(traced)] == traced
        where = stage(runs[task_id], layers)
        in_evidence = span_recall(" ".join(x.text for x in passages), g.get("answer", "")) >= 0.5
        c = counts.setdefault(where, Counter())
        c["tasks"] += 1
        c["gold_answer_in_evidence"] += in_evidence
        selector = layers.get("selector") or {}
        per[task_id] = {"stage": where, "gold_answer_in_evidence": in_evidence,
                        "evidence_tokens": sum(traced),
                        "judge_rules": [r["rule"] for r in (selector.get("judge") or {})
                                        .get("rejected", [])],
                        "refusal_reason": selector.get("refusal_reason")}
    out = {"run": RUN.name, "replay_agreement": [agree, compared],
           "by_stage": {k: dict(v) for k, v in counts.items()}, "tasks": per}
    (HERE / "results/chap12/e10_refusals.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), "utf-8")
    print(json.dumps({k: out[k] for k in ("replay_agreement", "by_stage")}, indent=1))


if __name__ == "__main__":
    main()
