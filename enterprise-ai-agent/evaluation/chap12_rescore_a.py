"""Offline Experiment A audit. Run with python -m evaluation.chap12_rescore_a."""
from __future__ import annotations

import argparse
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path
from typing import Any

from evaluation.chap12_eval import HERE, Scorer, summarize


def digest(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def load(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text("utf-8-sig").splitlines() if line]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="exp-a worktree root")
    parser.add_argument("--output", type=Path, required=True, help="new directory")
    args = parser.parse_args()
    source = args.source / "enterprise-ai-agent/evaluation/results/chap12"
    index = args.source / ".rag_data/chap12_tune.sqlite"
    tasks = HERE / "tune/mixed_tasks.jsonl"
    gold = HERE / "tune/mixed_gold.jsonl"
    inputs = [tasks, gold, index, HERE.parent / "chap12_eval.py"]
    versions = ("multi", "v1", "v2", "v3", "v4")
    for v in versions:
        folder = source / f"exp_a_tune_{v}"
        inputs.extend([folder / "runs.jsonl", folder / "summary.json", folder / "traces.jsonl"])
    hashes = {p: digest(p) for p in inputs}
    scorer = Scorer(index, {g["task_id"]: g for g in load(gold)})
    seen: Counter[str] = Counter()
    selected: dict[str, dict[str, Any]] = {}
    for task in load(tasks):
        if seen[task["type"]] < 30:
            selected[task["task_id"]] = task
            seen[task["type"]] += 1
    if len(selected) != 90:
        raise ValueError("Expected 90 unique tune tasks")
    output = args.output
    output.mkdir(parents=True, exist_ok=False)
    report: dict[str, Any] = {}
    for v in versions:
        folder = source / f"exp_a_tune_{v}"
        runs = load(folder / "runs.jsonl")
        meta = json.loads((folder / "summary.json").read_text("utf-8-sig"))
        system = "multi" if v == "multi" else "single_tools"
        if (meta["split"] != "tune" or meta["tasks_file_sha256"] != hashes[tasks]
                or len(runs) != len(selected) or {r["task_id"] for r in runs} != selected.keys()):
            raise ValueError(f"Unexpected task set for {v}")
        changes = []
        before = sum(r["score"]["correct"] for r in runs)
        for r in runs:
            task_id = r["task_id"]
            task = selected[task_id]
            if (r["system"], r["type"], r["repeat"]) != (system, task["type"], 1):
                raise ValueError(f"Unexpected run identity for {v} {task_id}")
            old = r["score"]
            new = scorer.score(task, r)
            if old != new:
                expected = {**old, "n_refuse": False, "rag_correct": False, "correct": False}
                if (old.get("answerable") is not False or new != expected
                        or not (r["status"] in ("timeout", "failed") or r.get("hit_cap"))):
                    raise ValueError(f"Unrelated scoring difference for {v} {task_id}")
                changes.append({"task": task_id, "status": r["status"], "old": old, "new": new})
            r["score"] = new
        summary = summarize(runs)
        dest = output / folder.name
        dest.mkdir()
        with (dest / "runs.jsonl").open("x", encoding="utf-8", newline="\n") as handle:
            for r in runs:
                print(json.dumps(r, ensure_ascii=False), file=handle)
        summary_record = {**meta, "systems": summary, "rescored_offline": True,
                          "scorer_sha256": hashes[HERE.parent / "chap12_eval.py"]}
        (dest / "summary.json").write_text(json.dumps(summary_record, indent=2), "utf-8")
        after = sum(r["score"]["correct"] for r in runs)
        report[v] = {"n": len(runs), "before": before, "after": after, "changes": changes}
        print(v, len(runs), before, after, [c["task"] for c in changes])
    if any(hashes[p] != digest(p) for p in inputs):
        raise RuntimeError("An input changed during replay")
    audit = {"inputs_sha256": {str(p): h for p, h in hashes.items()}, "runs": report}
    (output / "audit.json").write_text(json.dumps(audit, indent=2), "utf-8")


if __name__ == "__main__":
    main()
