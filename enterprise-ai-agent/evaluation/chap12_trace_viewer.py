"""One page that shows, for each question of a traced run, what every step did.

    python -m evaluation.chap12_trace_viewer --output FOLDER [RUN ...]

Reads stored records only (runs.jsonl + traces.jsonl of chap12_eval --trace); no model is called
and nothing is recomputed except the layer attribution (chap12_trace_report). Writes index.html
and data.js; open index.html in a browser. Document titles come from the tune index if present.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from evaluation.chap12_trace_report import attribute

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results/chap12"
TEMPLATE = HERE / "chap12_trace_viewer.html"
DEFAULT = {"tune_real_e10_base": "采用配置，150 题",
           "platform_real_20261228_run2/smoke": "两种编排对比，15 题"}
STAGES = ("dense", "sparse", "fusion", "rerank")
EVENT_FIELDS = ("at_ms", "node", "event", "detail")


def lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text("utf-8").splitlines() if x.strip()]


def titles(index: Path, wanted: set[str]) -> dict[str, str]:
    if not index.is_file():
        return {}
    with closing(sqlite3.connect(index.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute("SELECT doc_id, title FROM technotes").fetchall()
    return {d: str(t).removeprefix("IBM ").removesuffix(" - United States")
            for d, t in rows if d in wanted}


def compact(run: dict[str, Any], trace: dict[str, Any], gold: dict[str, Any]) -> dict[str, Any]:
    """Only what the page shows."""
    layers = trace["layers"]
    retrieval, rag = layers.get("retrieval") or {}, layers.get("rag") or {}
    selector, supervisor = layers.get("selector") or {}, layers.get("supervisor") or {}
    judge = selector.get("judge") or {}
    data = run.get("data") or {}
    return {
        "system": run["system"], "status": run["status"], "correct": run["score"].get("correct"),
        "layer": attribute(trace, gold)["layer"], "score": {
            k: run["score"].get(k) for k in ("token_f1", "gold_cited", "data_correct")},
        "rewritten": rag.get("rewritten_query"), "fallback": rag.get("rewrite_fallback"),
        "ranks": {s: [x["doc"] for x in sorted(retrieval.get("stages", {}).get(s, []),
                                               key=lambda x: x["rank"])] for s in STAGES},
        "returned": [[x["doc"], x["score"], x["threshold"]]
                     for x in retrieval.get("returned", [])],
        "evidence": [[e["source_id"], e["doc"], e["tokens"]] for e in rag.get("evidence", [])],
        "selected": selector.get("selected", []), "judge": None if not judge else {
            "asked": judge.get("asked"), "decision": selector.get("decision"),
            "rejected": {r["source_id"]: r["rule"] for r in judge.get("rejected", [])}},
        "cited": rag.get("cited", []), "answer": (run.get("answer") or "").strip()[:900],
        "data": None if not data else {
            "product": data.get("product_id"), "source": data.get("product_source"),
            "count": data.get("count"), "rows": (data.get("rows") or [])[:5]},
        "data_status": run.get("data_status"), "rag_status": run.get("rag_status"),
        "events": [[e[f] for f in EVENT_FIELDS] for e in supervisor.get("events", [])],
        "stage_ms": run.get("stage_ms") or {}, "ms": round(run["latency_ms"]),
        "llm": run["llm_calls"], "sql": run.get("sql"),
        "tokens": (run.get("prompt_tokens") or 0) + (run.get("completion_tokens") or 0)}


def build(name: str, title: str) -> dict[str, Any]:
    folder = RESULTS / name
    gold = {g["task_id"]: g for g in lines(HERE / "chap12/tune/mixed_gold.jsonl")}
    tasks = {t["task_id"]: t for t in lines(HERE / "chap12/tune/mixed_tasks.jsonl")}
    traces = {(t["task_id"], t["system"], t.get("repeat", 1)): t
              for t in lines(folder / "traces.jsonl")}
    out: dict[str, dict[str, Any]] = {}
    for run in lines(folder / "runs.jsonl"):
        task, answer = tasks[run["task_id"]], gold[run["task_id"]]
        entry = out.setdefault(run["task_id"], {
            "id": run["task_id"], "type": run["type"], "query": " ".join(task["query"].split()),
            "gold": answer.get("document") if answer.get("answerable") == "Y" else None,
            "answerable": {"Y": True, "N": False}.get(answer.get("answerable")), "runs": []})
        repeat = run.get("repeat", 1)
        entry["runs"].append(compact(run, traces[run["task_id"], run["system"], repeat], answer)
                             | {"repeat": repeat})
    for entry in out.values():
        entry["runs"].sort(key=lambda r: (r["system"] != "multi", r["repeat"]))  # the default first
    return {"title": title, "run": name, "tasks": list(out.values())}


def documents(dataset: dict[str, Any]) -> set[str]:
    found = set()
    for task in dataset["tasks"]:
        found.add(task["gold"])
        for run in task["runs"]:
            found |= {d for ranks in run["ranks"].values() for d in ranks}
            found |= {e[1] for e in run["evidence"]}
    return found - {None}


def write(output: Path, runs: dict[str, str], index: Path) -> None:
    data = [build(name, title) for name, title in runs.items()]
    names = titles(index, set().union(*map(documents, data)))
    output.mkdir(parents=True, exist_ok=True)
    text = json.dumps(names, ensure_ascii=False)
    body = ",\n".join(json.dumps(d, ensure_ascii=False, separators=(",", ":")) for d in data)
    (output / "data.js").write_text(f"const TITLES={text};\nconst RUNS=[\n{body}\n];\n", "utf-8")
    shutil.copyfile(TEMPLATE, output / "index.html")


def main() -> None:
    from rag.techqa.data import ROOT

    parser = argparse.ArgumentParser(description="Request trace viewer")
    parser.add_argument("runs", nargs="*", help="run folders under results/chap12 (tune split)")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--index", type=Path, default=ROOT / ".rag_data/chap12_tune.sqlite")
    args = parser.parse_args()
    write(args.output, {r: r for r in args.runs} or DEFAULT, args.index)
    print(args.output / "index.html")


if __name__ == "__main__":
    main()
