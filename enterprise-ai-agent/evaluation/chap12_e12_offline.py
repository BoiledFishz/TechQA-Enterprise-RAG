"""E12, offline step: is variant b (m=1) worth a night of GPU time? (TUNE split, no model calls)

    python -m evaluation.chap12_e12_offline --index PATH/chap12_tune.sqlite

Variant b (m=1): only when the 7B selection picks nothing and evidence exists, the first evidence
passage S1 (highest reranked, already past the relevance gates) goes to the unchanged 14B judge,
which may still veto it. Everything else stays as it is, so only "selector empty" tasks can change:
  answerable    wrong now; becomes correct only if S1 is from the gold document, the judge keeps
                it and the data part (combined tasks) is already correct
  unanswerable  a correct refusal now; becomes wrong if the judge keeps S1

Go / no-go, fixed on 2026-12-22 before this script was run (follows from the E11 adoption rule,
net >= 5, applied to the base run tune_real_e10_base):
  ceiling     tasks b could win even with a perfect judge. Below 5: no-go.
  optimistic  ceiling minus the unanswerable tasks expected to be answered, at the rate at which
              the 14B judge kept at least one source on unanswerable tasks in the base run.
              Below 5: no-go.
  Otherwise   go: run base and b on the same merged version.
Other runs with the adopted configuration are reported for stability and never change the
verdict. The verdict only decides about GPU time; it is not a measured effect of b.

Also reported, descriptive only: where the gold document sits in the evidence (m = 2, 3), what the
14B judge already said in any earlier run about the same task and the same S1 document, and
whether S1's text covers the gold answer (span recall >= 0.5, as in E10; replayed without the
retrieved excerpt, so only passages whose token count equals the traced one are used).
Writes results/chap12/e12_offline.{json,md}.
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
RESULTS = HERE / "results/chap12"
BASE = "tune_real_e10_base"
SAME_CONFIG = ("tune_real_r9_judged14", "tune_real_e8_base", "tune_real_e9_base")
NEED = 5


def load(path: Path) -> dict[str, dict[str, Any]]:
    return {r["task_id"]: r for r in map(json.loads, path.read_text("utf-8-sig").splitlines())}


def rest_correct(score: dict[str, Any], kind: str) -> bool:
    """The parts of `correct` that b does not touch (see Scorer.score)."""
    return kind == "explain" or bool(score.get("data_correct")
                                     and score.get("product_matches_gold_doc", True))


def analyse(run: str, gold: dict[str, dict[str, Any]]) -> dict[str, Any]:
    runs, traces = load(RESULTS / run / "runs.jsonl"), load(RESULTS / run / "traces.jsonl")
    counts: Counter[str] = Counter()
    kept = judged = 0
    tasks: dict[str, Any] = {}
    for tid, r in runs.items():
        if r["type"] == "data":
            continue
        layers = traces[tid]["layers"]
        selector, rag = layers.get("selector"), layers.get("rag") or {}
        answerable = gold[tid]["answerable"] == "Y"
        side = "Y" if answerable else "N"
        counts[f"{side} tasks"] += 1
        if r.get("error"):
            counts[f"{side} error"] += 1
            continue
        if selector is None:
            counts[f"{side} no evidence, selector not called"] += 1
            continue
        if selector["selected"]:
            if not answerable:
                judged += 1
                kept += selector.get("decision") == "ANSWER"
            continue
        evidence = rag.get("evidence") or []
        counts[f"{side} selector empty"] += 1
        if not evidence:
            counts[f"{side} selector empty, no evidence"] += 1
            continue
        docs = list(dict.fromkeys(e["doc"] for e in evidence))
        g = gold[tid].get("document") if answerable else None
        tasks[tid] = {"answerable": answerable, "type": r["type"], "s1": evidence[0]["doc"],
                      "s1_tokens": evidence[0]["tokens"], "s1_score": evidence[0]["relevance"],
                      "query": rag.get("rewritten_query") or layers["retrieval"]["query"],
                      "gold_position_in_evidence": docs.index(g) + 1 if g in docs else None,
                      "rest_correct": rest_correct(r["score"], r["type"]),
                      "correct_now": bool(r["score"]["correct"])}
    ys = [t for t in tasks.values() if t["answerable"]]
    ns = [t for t in tasks.values() if not t["answerable"]]
    ceiling = {m: sum(1 for t in ys if t["gold_position_in_evidence"]
                      and t["gold_position_in_evidence"] <= m and t["rest_correct"])
               for m in (1, 2, 3, 8)}
    at_risk = sum(t["correct_now"] for t in ns)
    rate = kept / judged if judged else 0.0
    return {"counts": dict(counts), "eligible_answerable": len(ys),
            "eligible_unanswerable": len(ns),
            "s1_is_gold": sum(t["gold_position_in_evidence"] == 1 for t in ys),
            "ceiling_by_m": ceiling, "unanswerable_correct_at_risk": at_risk,
            "judge_kept_on_unanswerable": [kept, judged],
            "optimistic_net": round(ceiling[1] - at_risk * rate, 2), "tasks": tasks}


def earlier_verdicts(tasks: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """14B verdicts in earlier runs on the same task where S1's document was a selected source."""
    out: dict[str, list[dict[str, Any]]] = {}
    for path in sorted(RESULTS.glob("tune_real_*/traces.jsonl")):
        for tid, t in load(path).items():
            selector = t["layers"].get("selector") or {}
            if tid not in tasks or not selector.get("judge") \
                    or "14b" not in str(selector.get("judge_model")):
                continue
            by_sid = {e["source_id"]: e["doc"] for e in
                      (t["layers"].get("rag") or {}).get("evidence") or []}
            rejected = {r["source_id"]: r["rule"] for r in selector["judge"]["rejected"]}
            for sid in selector["selected"]:
                if by_sid.get(sid) == tasks[tid]["s1"]:
                    out.setdefault(tid, []).append({
                        "run": path.parent.name, "judge_prompt": selector.get("judge_prompt", "v1"),
                        "kept": sid not in rejected, "rule": rejected.get(sid)})
    return out


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--index", type=Path, required=True)
    args = p.parse_args()
    gold = load(HERE / "chap12/tune/mixed_gold.jsonl")
    base = analyse(BASE, gold)
    ceiling, optimistic = base["ceiling_by_m"][1], base["optimistic_net"]
    verdict = "no-go" if ceiling < NEED or optimistic < NEED else "go"

    db = sqlite3.connect(args.index.resolve().as_uri() + "?mode=ro", uri=True)
    texts = dict(db.execute("SELECT doc_id, text FROM docs"))
    verdicts = earlier_verdicts(base["tasks"])
    replay: Counter[str] = Counter()
    for tid, t in base["tasks"].items():
        t["earlier_14b_verdicts_on_s1"] = verdicts.get(tid, [])
        match = next((x.text for x in aspect_passages(t["query"], texts[t["s1"]], limit=2)
                      if token_count(x.text) == t["s1_tokens"]), None)
        t["s1_covers_gold_answer"] = None
        if t["answerable"] and match is not None:
            t["s1_covers_gold_answer"] = span_recall(match, gold[tid].get("answer", "")) >= 0.5
        if t["answerable"]:
            replay["compared"] += 1
            replay["replayed"] += match is not None
            replay["covers"] += bool(t["s1_covers_gold_answer"])
            replay["gold doc and covers"] += bool(
                t["s1_covers_gold_answer"] and t["gold_position_in_evidence"] == 1)
    stability = {}
    for run in SAME_CONFIG:
        a = analyse(run, gold)
        stability[run] = {k: v for k, v in a.items() if k != "tasks"} | {
            "same_eligible_tasks_as_base": len(set(a["tasks"]) & set(base["tasks"]))}
    out = {"variant": "b (m=1)", "base": BASE, "need": NEED, "ceiling": ceiling,
           "optimistic_net": optimistic, "verdict": verdict, "base_analysis": base,
           "s1_text": dict(replay), "same_configuration_runs": stability}
    (RESULTS / "e12_offline.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1) + "\n", "utf-8")

    md = ["# E12 离线覆盖分析：b（m=1，仅在 7B 选空时补入第一段证据）", "",
          "在已多轮使用的 tune 上的探索性分析，没有模型调用，不是 b 的实测效果。", "",
          "| 运行 | 选空：可回答 / 不可回答 | 首段来自标准文档 | 上限（m=1 / 2 / 3 / 全部） | "
          "14B 对不可回答题放行 | 乐观净增 |", "|" + " --- |" * 6]
    for run, a in {BASE: base, **stability}.items():
        c, k = a["ceiling_by_m"], a["judge_kept_on_unanswerable"]
        md.append(f"| {run} | {a['eligible_answerable']} / {a['eligible_unanswerable']} | "
                  f"{a['s1_is_gold']} | {c[1]} / {c[2]} / {c[3]} / {c[8]} | {k[0]}/{k[1]} | "
                  f"{a['optimistic_net']} |")
    md += ["", f"判定（以 {BASE} 为准，上限与乐观净增都须 ≥ {NEED}）：**{verdict}**"]
    (RESULTS / "e12_offline.md").write_text("\n".join(md) + "\n", "utf-8")
    print("\n".join(md))
    print(json.dumps({"counts": base["counts"], "s1_text": dict(replay)}, indent=1))


if __name__ == "__main__":
    main()
