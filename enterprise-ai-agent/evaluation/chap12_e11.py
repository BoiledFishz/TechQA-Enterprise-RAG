"""E11: ease over-strict selection / judge refusals, local models only (TUNE split).

    python -m evaluation.chap12_e11

Variants (current adopted configuration otherwise; Ollama as pinned for E10, 0.40.21):
  tune_real_e11_s    CHAP12_SELECT_PROMPT=v2 (Project 1 selection prompt + 3 clarifications)
  tune_real_e11_j    CHAP12_JUDGE_PROMPT=v3  (judge J4 narrowed; negative answers are answers)
  tune_real_e11_sj   both
Base: tune_real_e10_base (same Ollama version).
Rules, fixed and committed before the runs:
  valid   a run is interpretable only if at most 8 of its 150 tasks carry an error.
  adopt   the usual rule against the base: net >= 5, answerable tasks lost <= 3, failure rate
          not higher, token F1 (both answered) drop <= 0.05. Several pass: highest net, then
          fewest lost. None passes: nothing changes. An adopted variant sets
          adopted.select_prompt / adopted.judge_prompt and is then reported on the evaluation
          split (single + multi, 90 tasks, 1 repeat, against a base re-run on the same Ollama
          version), labelled "no independent confirmation" (no unused confirmation split left).
  report  for every run: paired numbers; unanswerable tasks answered correctly (refused) base
          vs variant; on the 112 answerable tasks correct / answered / gold-span coverage; and,
          as an auxiliary line that never decides adoption, the paired net with the 8 E5
          "labels to review" tasks removed.
Writes results/chap12/e11_summary.{json,md} and `e11` in real_config.json (adopted changed only
by the rule above).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from evaluation.chap12_e10 import BASE, answerable_view, paired
from evaluation.chap12_paired import RESULTS, compare, load

HERE = Path(__file__).resolve().parent
RUNS = {"tune_real_e11_s": {"select_prompt": "v2"},
        "tune_real_e11_j": {"judge_prompt": "v3"},
        "tune_real_e11_sj": {"select_prompt": "v2", "judge_prompt": "v3"}}
LABELS_TO_REVIEW = {"M-tune-003", "M-tune-008", "M-tune-031", "M-tune-094",
                    "M-tune-011", "M-tune-039", "M-tune-122", "M-tune-136"}


def unanswerable_correct(run: str, gold: dict[str, Any]) -> int:
    return sum(bool(r["score"].get("correct")) for r in load(run).values()
               if gold[r["task_id"]].get("answerable") != "Y")


def aux_net(run: str) -> dict[str, Any]:
    pair = compare(BASE, run)
    wins = [t for t in pair["win_tasks"] if t not in LABELS_TO_REVIEW]
    losses = [t for t in pair["loss_tasks"] if t not in LABELS_TO_REVIEW]
    return {"wins": len(wins), "losses": len(losses), "net": len(wins) - len(losses)}


def decide(views: dict[str, Any]) -> str | None:
    passing = [r for r, v in views.items() if v.get("valid") and v["paired_vs_base"]["would_pass"]]
    if not passing:
        return None
    return max(passing, key=lambda r: (views[r]["paired_vs_base"]["net"],
                                       -views[r]["paired_vs_base"]["correct_answerable_lost"]))


def main() -> None:
    gold = {g["task_id"]: g for g in map(json.loads, (HERE / "chap12/tune/mixed_gold.jsonl")
                                         .read_text("utf-8").splitlines())}
    base_view = answerable_view(BASE, gold) | {"unanswerable_correct":
                                               unanswerable_correct(BASE, gold)}
    views: dict[str, Any] = {}
    for run in RUNS:
        if not (RESULTS / run / "summary.json").is_file():
            views[run] = {"not_run": True}
            continue
        v = answerable_view(run, gold)
        v["valid"] = v["tasks_with_error"] <= 8
        v["unanswerable_correct"] = unanswerable_correct(run, gold)
        v["paired_vs_base"] = paired(run)
        v["aux_without_labels_to_review"] = aux_net(run)
        views[run] = v
    chosen = decide({r: v for r, v in views.items() if not v.get("not_run")})
    out = {"base": BASE, "base_view": base_view, "runs": views, "adopted_variant": chosen}
    (RESULTS / "e11_summary.json").write_text(json.dumps(out, indent=1), "utf-8")
    md = ["# E11（调参集；配对为全部 150 题，答对/作答/片段覆盖为 112 道可回答题）", "",
          "| 运行 | 有效 | 配对基线 | 丢失 | 会通过 | 不可回答答对 | 可回答答对 | 作答 | 片段覆盖 "
          "| 辅助：去掉 8 道待复核题的净胜 |", "|" + " --- |" * 10,
          f"| {BASE} | — | — | — | — | {base_view['unanswerable_correct']} | "
          f"{base_view['correct']} | {base_view['answered']} | {base_view['gold_span_covered']} "
          "| — |"]
    for run, v in views.items():
        if v.get("not_run"):
            md.append(f"| {run} | 未执行 |")
            continue
        p = v["paired_vs_base"]
        md.append(f"| {run} | {v['valid']} | {p['variant_correct']} vs {p['base_correct']}，"
                  f"净 {p['net']}，p = {p['mcnemar_p_one_sided']:.3f} | "
                  f"{p['correct_answerable_lost']} | {'会' if p['would_pass'] else '不会'} | "
                  f"{v['unanswerable_correct']} | {v['correct']} | {v['answered']} | "
                  f"{v['gold_span_covered']} | {v['aux_without_labels_to_review']['net']} |")
    md += ["", f"采用：{chosen or '无（配置不变）'}"]
    (RESULTS / "e11_summary.md").write_text("\n".join(md) + "\n", "utf-8")
    path = HERE / "chap12/tune/real_config.json"
    config = json.loads(path.read_text("utf-8-sig"))
    if chosen:
        config["adopted"].update(RUNS[chosen])
    config["e11"] = out | {"rule": __doc__.split("Rules, fixed")[1].split("Writes")[0].strip()}
    path.write_text(json.dumps(config, ensure_ascii=False, indent=1) + "\n", "utf-8")
    print("\n".join(md))


if __name__ == "__main__":
    main()
