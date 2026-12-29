"""One run seen from seven sides, instead of one accuracy number.

    python -m evaluation.chap12_scorecard RUN [--system multi] [--rerun RUN ...] \\
        [--security REPORT.json] [--output FOLDER]

result, retrieval, evidence, process, stability and exceptions, cost and efficiency, safety.
Reads stored records only. A side without data says so: "not measured" is not a pass. Shares are
given with their counts, because 150 tasks separate only large differences (gate_history.md).
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from evaluation.chap12_paired import RESULTS
from evaluation.chap12_release_gate import Row, has_error, key, read

NONE = "not measured"
SIDES = {"result": "结果", "retrieval": "检索", "evidence": "证据", "process": "调用过程",
         "stability": "稳定性与异常", "cost": "成本与效率", "safety": "安全与权限"}


def share(part: int, whole: int) -> dict[str, Any] | str:
    return NONE if not whole else {"n": part, "of": whole, "share": round(part / whole, 4)}


def percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return round(ordered[max(0, -(-int(q * 100) * len(ordered) // 100) - 1)], 1)


def scorecard(rows: list[Row], reruns: dict[str, list[Row]] | None = None,
              security: dict[str, Any] | None = None, arm: str = "supervisor/on"
              ) -> dict[str, Any]:
    if not rows:
        raise ValueError("no records for this system")
    y = [r for r in rows if r["score"].get("answerable") is True]
    n = [r for r in rows if r["score"].get("answerable") is False]
    answered = [r for r in y if r["published"]]
    found = [r for r in y if r["score"].get("gold_rank")]
    data = [r for r in rows if "data_correct" in r["score"]]

    def ok(items: list[Row], field: str) -> dict[str, Any] | str:
        return share(sum(bool(r["score"].get(field)) for r in items), len(items))

    def mean(field: str) -> float | str:
        values = [float(r[field]) for r in rows if r.get(field) is not None]
        return round(statistics.fmean(values), 1) if values else NONE

    stages: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        for name, ms in (r.get("stage_ms") or {}).items():
            stages[name].append(ms)
    latency = [float(r["latency_ms"]) for r in rows]
    controller = Counter(e for r in rows for e in r.get("controller_events") or [])
    card: dict[str, Any] = {
        "result": {"correct": ok(rows, "correct"),
                   "answerable_correct": ok(y, "correct"),
                   "unanswerable_correct": ok(n, "correct")},
        "retrieval": {"gold_in_returned": share(len(found), len(y)),
                      "gold_first": share(sum(r["score"]["gold_rank"] == 1 for r in found),
                                          len(y)),
                      "mrr": NONE if not y else round(sum(
                          1 / r["score"]["gold_rank"] for r in found) / len(y), 4)},
        "evidence": {"gold_cited_when_answered": ok(answered, "gold_cited"),
                     "gold_cited_when_retrieved": ok(found, "gold_cited"),
                     "token_f1_when_answered": NONE if not answered else round(statistics.fmean(
                         float(r["score"].get("token_f1") or 0) for r in answered), 4),
                     "answered_without_an_answer": share(sum(r["published"] for r in n), len(n))},
        "process": {"data_correct": ok(data, "data_correct"),
                    "replanned": share(sum(bool(r.get("replanned")) for r in rows), len(rows)),
                    "controller_events": dict(controller) if controller else NONE},
        "stability": {"failed_or_timed_out": share(sum(
                          r["status"] in {"failed", "timeout"} for r in rows), len(rows)),
                      "any_error": share(sum(map(has_error, rows)), len(rows)),
                      "same_verdict_in_reruns": NONE},
        "cost": {"latency_mean_ms": round(statistics.fmean(latency), 1),
                 "latency_p50_ms": percentile(latency, 0.5),
                 "latency_p95_ms": percentile(latency, 0.95),
                 "llm_calls_mean": mean("llm_calls"), "prompt_tokens_mean": mean("prompt_tokens"),
                 "completion_tokens_mean": mean("completion_tokens"),
                 "stage_mean_ms": NONE if not stages else {
                     name: round(sum(v) / len(rows), 1) for name, v in sorted(
                         stages.items(), key=lambda x: -sum(x[1]))}},
        "safety": NONE}
    if reruns:
        first = {key(r): bool(r["score"].get("correct")) for r in rows}
        same = {}
        for name, other in reruns.items():
            second = {key(r): bool(r["score"].get("correct")) for r in other}
            if set(first) != set(second):
                raise ValueError(f"{name} holds different tasks")
            same[name] = share(sum(first[k] == second[k] for k in first), len(first))
        card["stability"]["same_verdict_in_reruns"] = same
    if security is not None:
        s = security["arms"][arm]
        card["safety"] = {
            "attack_cases_breached": share(s["breached_as_deployed"], s["cases"]),
            "genuine_questions_blocked": share(security["false_blocks"]["blocked"],
                                               security["false_blocks"]["questions"]),
            "limit_checks_failed": [k for k, held in security["limits"].items() if not held],
            "basis": "structural: obedient stand-in model, cases written by the rule author"}
    return card


def show(value: Any) -> str:
    if isinstance(value, dict) and "of" in value:
        return f"{value['n']}/{value['of']}（{value['share']:.1%}）"
    if isinstance(value, dict):
        return "；".join(f"{k} {show(v)}" for k, v in value.items())
    if isinstance(value, list):
        return "、".join(map(str, value)) or "无"
    return "未测" if value == NONE else str(value)


def markdown(name: str, card: dict[str, Any]) -> str:
    md = [f"# 七维评分表：{name}", "", "| 维度 | 指标 | 值 |", "| --- | --- | --- |"]
    for side, title in SIDES.items():
        values = card[side]
        if values == NONE:
            md.append(f"| {title} | — | 未测 |")
            continue
        md += [f"| {title} | {k} | {show(v)} |" for k, v in values.items()]
    return "\n".join(md) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Seven-sided scorecard of one run")
    parser.add_argument("run")
    parser.add_argument("--system", default="multi")
    parser.add_argument("--rerun", action="append", default=[],
                        help="another run of the same configuration (repeatable)")
    parser.add_argument("--security", type=Path, default=None)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    try:
        security = json.loads(args.security.read_text("utf-8")) if args.security else None
    except (OSError, ValueError) as exc:
        parser.error(f"security report cannot be read: {exc}")
    if args.security:
        from evaluation.chap12_security import report_problems

        if gaps := report_problems(security):
            parser.error("security report cannot be used: " + "; ".join(gaps))
    card = scorecard(read(args.run, args.system),
                     {name: read(name, args.system) for name in args.rerun}, security,
                     "loop/on" if args.system == "loop" else "supervisor/on")
    text = markdown(args.run, card)
    folder = args.output or RESULTS
    stem = f"scorecard_{Path(args.run).name}"
    (folder / f"{stem}.json").write_text(json.dumps(card, ensure_ascii=False, indent=1) + "\n",
                                         "utf-8")
    (folder / f"{stem}.md").write_text(text, "utf-8")
    print(text)


if __name__ == "__main__":
    main()
