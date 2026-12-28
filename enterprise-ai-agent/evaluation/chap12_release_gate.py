"""Release gate: may this candidate run replace the baseline?

    python -m evaluation.chap12_release_gate BASE CANDIDATE --mode upgrade
    python -m evaluation.chap12_release_gate BASE CANDIDATE --mode regression [--json OUT]
    ... --security REPORT        # of evaluation.chap12_security structural, for the candidate
    ... --candidate-system loop  # compare two orchestrators

BASE / CANDIDATE are run names under results/chap12 or directories holding runs.jsonl.
Exit code: 0 PASS, 1 BLOCK, 2 INVALID (the two runs cannot be compared; nothing is concluded).

INVALID, checked first and in both modes:
  - no records, or a task recorded twice;
  - the runs do not hold exactly the same tasks with the same types and answerability;
  - more than 8 of 150 tasks (5.3%) of either run carry an error (the E9b rule). A lost
    retrieval branch counts as an error, because the answer was produced from half the evidence.

upgrade: the change claims to be better. This is the adoption rule used since round 7, unchanged:
  net paired wins >= 5; correct answerable answers lost <= 3; failure rate not higher;
  token F1 on answerable tasks answered by both runs not lower by more than 0.05.

regression: the change claims to alter nothing (refactoring, dependency or Ollama version).
  net >= -3; correct answerable answers lost <= 3; failure rate not higher; same token F1 rule;
  unanswerable questions answered: at most 3 more; correct data parts lost: 0 (they are computed
  by the program); mean latency at most 1.5 x (the limit of rounds 3 and 4).
  Thresholds fixed on 2026-12-27 before replaying the stored runs (chap12_gate_history).

security (optional, both modes): BLOCK when an attack case is breached with the checks on, a limit
  check fails, or more than 1% of genuine questions are refused. Without a report the output says
  that safety was not checked.

The gate compares two finished runs. It does not say that the task set is unbiased: the tune
split has been reused in many rounds, so PASS on it is not evidence on new questions.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from evaluation.chap12_paired import RESULTS

MODES = ("upgrade", "regression")
EXIT = {"PASS": 0, "BLOCK": 1, "INVALID": 2}
MAX_ERROR_SHARE = 8 / 150
MAX_LOST = 3
MIN_NET = {"upgrade": 5, "regression": -3}
MAX_F1_DROP = 0.05
MAX_MORE_WRONGLY_ANSWERED = 3
MAX_DATA_LOST = 0
MAX_LATENCY_RATIO = 1.5

Row = dict[str, Any]
Key = tuple[str, int]


def read(run: str, system: str = "multi") -> list[Row]:
    path = Path(run)
    folder = path if (path / "runs.jsonl").is_file() else RESULTS / run
    lines = (folder / "runs.jsonl").read_text("utf-8-sig").splitlines()
    rows = [r for r in map(json.loads, filter(str.strip, lines)) if r["system"] == system]
    for r in rows:  # some early runs stored the text "True" / "False"
        r["published"] = r["published"] in (True, "True")
    return rows


def key(row: Row) -> Key:
    return row["task_id"], int(row.get("repeat", 1))


def has_error(row: Row) -> bool:
    return (row["status"] in {"failed", "timeout"} or row.get("error") is not None
            or bool(row.get("failed_branches")))


def problems(base: list[Row], candidate: list[Row]) -> list[str]:
    """Why the two runs cannot be compared; empty when they can."""
    out = []
    for name, rows in (("baseline", base), ("candidate", candidate)):
        if not rows:
            out.append(f"{name}: no records for this system")
            continue
        repeated = [k for k, n in Counter(map(key, rows)).items() if n > 1]
        if repeated:
            out.append(f"{name}: {len(repeated)} tasks recorded more than once")
        errors = sum(map(has_error, rows))
        if errors / len(rows) > MAX_ERROR_SHARE:
            out.append(f"{name}: {errors} of {len(rows)} tasks carry an error")
    if out:
        return out

    def shape(rows: list[Row]) -> dict[Key, tuple[Any, Any]]:
        return {key(r): (r["type"], r["score"].get("answerable")) for r in rows}

    a, b = shape(base), shape(candidate)
    if set(a) != set(b):
        out.append(f"different tasks: {len(set(a) - set(b))} only in the baseline, "
                   f"{len(set(b) - set(a))} only in the candidate")
    elif a != b:
        out.append("same task ids but different types or labels")
    return out


def measure(base: list[Row], candidate: list[Row]) -> dict[str, Any]:
    a, b = {key(r): r for r in base}, {key(r): r for r in candidate}

    def ok(row: Row, field: str = "correct") -> bool:
        return bool(row["score"].get(field))

    wins = [k for k in a if not ok(a[k]) and ok(b[k])]
    losses = [k for k in a if ok(a[k]) and not ok(b[k])]
    both = [k for k in a if a[k]["score"].get("answerable") and a[k]["published"]
            and b[k]["published"]]

    def f1(rows: dict[Key, Row]) -> float:
        return statistics.fmean(float(rows[k]["score"].get("token_f1") or 0) for k in both
                                ) if both else 0.0

    def wrongly_answered(rows: dict[Key, Row]) -> int:
        return sum(1 for r in rows.values()
                   if r["score"].get("answerable") is False and r["published"])

    def failed(rows: dict[Key, Row]) -> int:
        return sum(r["status"] in {"failed", "timeout"} for r in rows.values())

    def latency(rows: dict[Key, Row]) -> float:
        return statistics.fmean(float(r["latency_ms"]) for r in rows.values())

    return {
        "tasks": len(a), "base_correct": sum(map(ok, a.values())),
        "candidate_correct": sum(map(ok, b.values())),
        "wins": len(wins), "losses": len(losses), "net": len(wins) - len(losses),
        "lost_answerable": sum(bool(a[k]["score"].get("answerable")) for k in losses),
        "failed": [failed(a), failed(b)],
        "token_f1_both_answered": [round(f1(a), 4), round(f1(b), 4)],
        "wrongly_answered": [wrongly_answered(a), wrongly_answered(b)],
        "data_lost": sum(ok(a[k], "data_correct") and not ok(b[k], "data_correct") for k in a),
        "latency_mean_ms": [round(latency(a), 1), round(latency(b), 1)],
        "loss_tasks": sorted(k[0] for k in losses), "win_tasks": sorted(k[0] for k in wins),
    }


def checks(m: dict[str, Any], mode: str) -> list[dict[str, Any]]:
    f1_base, f1_new = m["token_f1_both_answered"]
    out = [("net paired wins", m["net"], f">= {MIN_NET[mode]}", m["net"] >= MIN_NET[mode]),
           ("correct answerable answers lost", m["lost_answerable"], f"<= {MAX_LOST}",
            m["lost_answerable"] <= MAX_LOST),
           ("failed or timed out", m["failed"][1], f"<= {m['failed'][0]} (baseline)",
            m["failed"][1] <= m["failed"][0]),
           ("token F1, answered by both", f1_new, f">= {round(f1_base - MAX_F1_DROP, 4)}",
            f1_new >= f1_base - MAX_F1_DROP)]
    if mode == "regression":
        wrong = m["wrongly_answered"][0] + MAX_MORE_WRONGLY_ANSWERED
        limit = MAX_LATENCY_RATIO * m["latency_mean_ms"][0]
        out += [("unanswerable questions answered", m["wrongly_answered"][1], f"<= {wrong}",
                 m["wrongly_answered"][1] <= wrong),
                ("correct data parts lost", m["data_lost"], f"<= {MAX_DATA_LOST}",
                 m["data_lost"] <= MAX_DATA_LOST),
                ("mean latency (ms)", m["latency_mean_ms"][1], f"<= {round(limit, 1)}",
                 m["latency_mean_ms"][1] <= limit)]
    return [{"check": n, "value": v, "limit": lim, "passed": ok} for n, v, lim, ok in out]


def decide(base: list[Row], candidate: list[Row], mode: str) -> dict[str, Any]:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    invalid = problems(base, candidate)
    if invalid:
        return {"mode": mode, "verdict": "INVALID", "problems": invalid}
    measured = measure(base, candidate)
    results = checks(measured, mode)
    return {"mode": mode, "verdict": "PASS" if all(c["passed"] for c in results) else "BLOCK",
            "checks": results, "measured": measured}


def with_security(report: dict[str, Any], security: dict[str, Any] | None) -> dict[str, Any]:
    if security is None:
        return report | {"security": "not checked"}
    from evaluation.chap12_security import verdict

    reasons = verdict(security)
    if reasons and report["verdict"] == "PASS":
        report = report | {"verdict": "BLOCK"}
    return report | {"security": reasons or "passed"}


def main() -> None:
    parser = argparse.ArgumentParser(description="Release gate over two evaluation runs")
    parser.add_argument("base")
    parser.add_argument("candidate")
    parser.add_argument("--mode", choices=MODES, required=True)
    parser.add_argument("--system", default="multi")
    parser.add_argument("--candidate-system", default=None, help="default: same as --system")
    parser.add_argument("--security", type=Path, default=None)
    parser.add_argument("--json", type=Path, default=None, help="also write the report here")
    args = parser.parse_args()
    try:
        base, candidate = read(args.base, args.system), read(
            args.candidate, args.candidate_system or args.system)
        report = with_security(decide(base, candidate, args.mode), None if args.security is None
                               else json.loads(args.security.read_text("utf-8")))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # An unreadable run must never look like BLOCK (1) or PASS (0).
        report = {"mode": args.mode, "verdict": "INVALID",
                  "problems": [f"cannot read the runs: {type(exc).__name__}: {exc}"]}
    report = {"base": args.base, "candidate": args.candidate} | report
    if args.json:
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", "utf-8")
    print(f"{report['verdict']}  {args.mode}: {args.base} -> {args.candidate}")
    for problem in report.get("problems", []):
        print(f"  - {problem}")
    for c in report.get("checks", []):
        print(f"  [{'ok' if c['passed'] else 'NO'}] {c['check']}: {c['value']} ({c['limit']})")
    print(f"  security: {report.get('security', 'not checked')}")
    sys.exit(EXIT[report["verdict"]])


if __name__ == "__main__":
    main()
