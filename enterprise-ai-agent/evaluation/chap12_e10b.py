"""E10b: E10's hosted runs again with the schema fix (TUNE split, report only).

    python -m evaluation.chap12_e10b

E10 lost 25 (A, online), 8 (B, gptsel) and 9 (D, oracle_gpt) tasks to one cause, found by the
2026-12-06 diagnostics (results/chap12/e10_diag): Project 1's `selection_schema` is a top-level
`oneOf`, and when OpenRouter routes gpt-5.6-luna to Azure the request is rejected with HTTP 400
invalid_json_schema. `agents/chap12/openrouter.object_schema` now sends it as one object schema;
replies are validated exactly as before. Nothing else changes.

Runs (same environment as E10: CHAP12_EXPLAIN_REFUSAL=1, OpenRouter retries 2 / 120 s,
deadline 600 s, Ollama as pinned for E10; failure causes logged to <run>/openrouter_errors.jsonl):
  tune_real_e10b_online      = E10 A   (every LLM call on gpt-5.6-luna)
  tune_real_e10b_gptsel      = E10 B   (selection + judge on gpt-5.6-luna, 7B rewrite)
  tune_real_e10b_oracle_gpt  = E10 D   (oracle retrieval, selection + judge on gpt-5.6-luna)
Base: tune_real_e10_base (Ollama 0.40.21). Rules, fixed and committed before the runs: exactly
E10's (valid if at most 8 of 150 tasks carry an error; report only; paired numbers and "would
pass" for online and gptsel; answerable-task metrics incl. gold-span coverage for all). E10's
own results stay as recorded (B there is valid and is not replaced).
Writes results/chap12/e10b_summary.{json,md} and `e10b` in real_config.json (adopted unchanged).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from evaluation.chap12_e10 import BASE, answerable_view, paired
from evaluation.chap12_paired import RESULTS

HERE = Path(__file__).resolve().parent
RUNS = ["tune_real_e10b_online", "tune_real_e10b_gptsel", "tune_real_e10b_oracle_gpt"]


def main() -> None:
    gold = {g["task_id"]: g for g in map(json.loads, (HERE / "chap12/tune/mixed_gold.jsonl")
                                         .read_text("utf-8").splitlines())}
    out: dict[str, Any] = {"base": BASE, "runs": {BASE: answerable_view(BASE, gold)}}
    for run in RUNS:
        if not (RESULTS / run / "summary.json").is_file():
            out["runs"][run] = {"not_run": True}
            continue
        view = answerable_view(run, gold)
        view["valid"] = view["tasks_with_error"] <= 8
        errlog = RESULTS / run / "openrouter_errors.jsonl"
        view["openrouter_failures_logged"] = len(errlog.read_text("utf-8").splitlines()) \
            if errlog.is_file() else 0
        if "oracle" not in run:
            view["paired_vs_base"] = paired(run)
        out["runs"][run] = view
    (RESULTS / "e10b_summary.json").write_text(json.dumps(out, indent=1), "utf-8")
    cols = ["correct", "gold_cited", "gold_span_covered", "answered", "token_f1_answered",
            "tasks_with_error", "openrouter_failures_logged"]
    md = ["# E10b（调参集，112 道可回答题；配对为全部 150 题）", "",
          "| 运行 | " + " | ".join(cols) + " | 有效 | 配对 |", "|" + " --- |" * (len(cols) + 3)]
    for run, v in out["runs"].items():
        if v.get("not_run"):
            md.append(f"| {run} | 未执行 |")
            continue
        p = v.get("paired_vs_base")
        pair = f"{p['variant_correct']} vs {p['base_correct']}，净 {p['net']}，丢失 " \
               f"{p['correct_answerable_lost']}，p = {p['mcnemar_p_one_sided']:.3f}，" \
               f"{'会' if p['would_pass'] else '不会'}通过" if p else ""
        md.append(f"| {run} | " + " | ".join(str(v.get(c, "")) for c in cols)
                  + f" | {v.get('valid', '')} | {pair} |")
    (RESULTS / "e10b_summary.md").write_text("\n".join(md) + "\n", "utf-8")
    config_path = HERE / "chap12/tune/real_config.json"
    config = json.loads(config_path.read_text("utf-8-sig"))
    config["e10b"] = out | {"rule": __doc__.split("Rules, fixed")[1].split("Writes")[0].strip()}
    config_path.write_text(json.dumps(config, ensure_ascii=False, indent=1) + "\n", "utf-8")
    print("\n".join(md))


if __name__ == "__main__":
    main()
