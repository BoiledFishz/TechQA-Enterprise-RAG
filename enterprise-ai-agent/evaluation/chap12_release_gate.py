"""Release gate: may this candidate run replace the baseline?

    python -m evaluation.chap12_release_gate BASE CANDIDATE --mode upgrade
    python -m evaluation.chap12_release_gate BASE CANDIDATE --mode regression [--json OUT]
    ... --security REPORT        # of evaluation.chap12_security structural, for the candidate
    ... --candidate-system loop  # compare two orchestrators

BASE / CANDIDATE are run names under results/chap12 or directories holding runs.jsonl.
Exit code: 0 PASS, 1 BLOCK, 2 INVALID (the two runs cannot be compared; nothing is concluded).

INVALID, checked first and in both modes:
  - the task files differ, or a run does not say which task file it used (summary.json);
    --allow-unverified accepts a missing fingerprint, never a different one;
  - gold file or scoring code differ. Runs before 2026-12-28 did not record these: the report
    then lists them as unverified;
  - a fingerprint is recorded but is not a SHA-256 (an empty one proves nothing);
  - token F1 is missing for some of the tasks both runs answered;
  - a record is malformed: wrong type, unknown status, a text where a truth value belongs;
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
  check fails, or more than 1% of genuine questions are refused. INVALID when the report lacks an
  arm, a case or a limit check, contradicts itself, or was made with other code than this
  checkout. Without a report the output says that safety was not checked.

The gate compares two finished runs. It does not say that the task set is unbiased: the tune
split has been reused in many rounds, so PASS on it is not evidence on new questions.
"""

from __future__ import annotations

import argparse
import json
import math
import re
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
NOT_MEASURED = "not measured"
TYPES = {"explain", "data", "explain_and_data"}
STATUSES = {"completed", "partial", "no_data", "permission_denied", "timeout", "failed"}
REQUIRED = ("tasks_file_sha256",)
FINGERPRINT = ("split", *REQUIRED, "gold_file_sha256", "scoring_sha256")

Row = dict[str, Any]
Key = tuple[str, int]


def read(run: str, system: str = "multi") -> list[Row]:
    path = Path(run)
    folder = path if (path / "runs.jsonl").is_file() else RESULTS / run
    lines = (folder / "runs.jsonl").read_text("utf-8-sig").splitlines()
    records = [json.loads(line) for line in lines if line.strip()]
    if not all(isinstance(r, dict) for r in records):
        raise ValueError("a line of runs.jsonl is not a record")
    rows = [r for r in records if r.get("system") == system]
    for r in rows:
        # The one legacy format: early runs stored `published` as the text "True" / "False".
        if isinstance(r.get("published"), str):
            r["published"] = {"True": True, "False": False}.get(r["published"])
    return rows


def fingerprint(run: str) -> dict[str, Any]:
    """What the run says about its task file, gold file and scoring code (None = not recorded)."""
    path = Path(run)
    folder = path if (path / "runs.jsonl").is_file() else RESULTS / run
    file = folder / "summary.json"
    summary = json.loads(file.read_text("utf-8-sig")) if file.is_file() else {}
    if not isinstance(summary, dict):
        raise ValueError("summary.json is not an object")
    return {name: summary.get(name) for name in FINGERPRINT}


def provenance(base: dict[str, Any], candidate: dict[str, Any], allow_unverified: bool = False
               ) -> tuple[list[str], list[str]]:
    """(problems, unverified): differences make the runs incomparable, gaps are named."""
    wrong, unverified = [], []
    for name in FINGERPRINT:
        a, b = base.get(name), candidate.get(name)
        bad = [v for v in (a, b) if v is not None and not (
            isinstance(v, str) and re.fullmatch(r"[a-z0-9_]+" if name == "split"
                                                else r"[0-9a-f]{64}", v))]
        if bad:
            wrong.append(f"{name} is recorded but not usable: {bad[0]!r:.40}")
        elif a is not None and b is not None:
            if a != b:
                wrong.append(f"{name} differs: {str(a)[:12]} / {str(b)[:12]}")
        else:
            unverified.append(name)
            if name in REQUIRED and not allow_unverified:
                wrong.append(f"{name} is not recorded; --allow-unverified accepts that")
    return wrong, unverified


def malformed(rows: list[Row]) -> list[str]:
    """Why a record cannot be counted. Checked before anything is computed from it."""
    def number(value: Any) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool) \
            and math.isfinite(value)

    out = []
    for i, r in enumerate(rows):
        bad = []
        task, repeat, score = r.get("task_id"), r.get("repeat", 1), r.get("score")
        if not isinstance(task, str) or not task:
            bad.append("task_id")
        if not isinstance(repeat, int) or isinstance(repeat, bool) or repeat < 1:
            bad.append("repeat")
        if r.get("type") not in TYPES:
            bad.append("type")
        if r.get("status") not in STATUSES:
            bad.append("status")
        if not isinstance(r.get("published"), bool):
            bad.append("published")
        if not number(r.get("latency_ms")) or r["latency_ms"] < 0:
            bad.append("latency_ms")
        if not isinstance(r.get("failed_branches") or [], list):
            bad.append("failed_branches")
        if not isinstance(score, dict):
            bad.append("score")
        else:
            needed = {"correct"} | ({"data_correct"} if r.get("type") != "explain" else set()) \
                | ({"answerable"} if r.get("type") != "data" else set())
            bad += [f"score.{f}" for f in sorted(needed) if not isinstance(score.get(f), bool)]
            f1 = score.get("token_f1")
            if f1 is not None and not (number(f1) and 0 <= f1 <= 1):
                bad.append("score.token_f1")
        if bad:
            out.append(f"record {i + 1} ({task!r}): invalid {', '.join(bad)}")
    return out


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
        broken = malformed(rows)
        if broken:
            out += [f"{name}: {x}" for x in broken[:5]]
            if len(broken) > 5:
                out.append(f"{name}: {len(broken) - 5} more malformed records")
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
    if out:
        return out
    # One missing value must not turn the whole F1 check into "not measured".
    old, new = {key(r): r for r in base}, {key(r): r for r in candidate}
    for name, rows in (("baseline", old), ("candidate", new)):
        gaps = [k[0] for k in both_answered(old, new) if rows[k]["score"].get("token_f1") is None]
        if gaps:
            out.append(f"{name}: no token F1 for {len(gaps)} of the tasks both runs answered, "
                       f"e.g. {gaps[0]}")
    return out


def both_answered(a: dict[Key, Row], b: dict[Key, Row]) -> list[Key]:
    return [k for k in a if a[k]["score"].get("answerable") and a[k]["published"]
            and b[k]["published"]]


def measure(base: list[Row], candidate: list[Row]) -> dict[str, Any]:
    a, b = {key(r): r for r in base}, {key(r): r for r in candidate}

    def ok(row: Row, field: str = "correct") -> bool:
        return bool(row["score"].get(field))

    wins = [k for k in a if not ok(a[k]) and ok(b[k])]
    losses = [k for k in a if ok(a[k]) and not ok(b[k])]
    both = both_answered(a, b)

    def f1(rows: dict[Key, Row]) -> float | None:
        """None: no task was answered by both (`problems` refuses missing values)."""
        return statistics.fmean(rows[k]["score"]["token_f1"] for k in both) if both else None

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
        "token_f1_both_answered": [f1(a), f1(b)],
        "wrongly_answered": [wrongly_answered(a), wrongly_answered(b)],
        "data_lost": sum(ok(a[k], "data_correct") and not ok(b[k], "data_correct") for k in a),
        "latency_mean_ms": [latency(a), latency(b)],
        "loss_tasks": sorted(k[0] for k in losses), "win_tasks": sorted(k[0] for k in wins),
    }


def checks(m: dict[str, Any], mode: str) -> list[dict[str, Any]]:
    # Compared as measured; rounding is for display only.
    f1_base, f1_new = m["token_f1_both_answered"]
    if f1_base is None or f1_new is None:
        f1_check = ("token F1, answered by both", NOT_MEASURED, "no pair to compare", True)
    else:
        f1_check = ("token F1, answered by both", round(f1_new, 4),
                    f">= {round(f1_base - MAX_F1_DROP, 4)}", f1_new >= f1_base - MAX_F1_DROP)
    out = [("net paired wins", m["net"], f">= {MIN_NET[mode]}", m["net"] >= MIN_NET[mode]),
           ("correct answerable answers lost", m["lost_answerable"], f"<= {MAX_LOST}",
            m["lost_answerable"] <= MAX_LOST),
           ("failed or timed out", m["failed"][1], f"<= {m['failed'][0]} (baseline)",
            m["failed"][1] <= m["failed"][0]),
           f1_check]
    if mode == "regression":
        wrong = m["wrongly_answered"][0] + MAX_MORE_WRONGLY_ANSWERED
        limit = MAX_LATENCY_RATIO * m["latency_mean_ms"][0]
        out += [("unanswerable questions answered", m["wrongly_answered"][1], f"<= {wrong}",
                 m["wrongly_answered"][1] <= wrong),
                ("correct data parts lost", m["data_lost"], f"<= {MAX_DATA_LOST}",
                 m["data_lost"] <= MAX_DATA_LOST),
                ("mean latency (ms)", round(m["latency_mean_ms"][1], 1), f"<= {round(limit, 1)}",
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


def with_security(report: dict[str, Any], security: Any, cases: Path | None = None
                  ) -> dict[str, Any]:
    """A breach blocks; a report that is incomplete or of other code decides nothing."""
    from evaluation.chap12_security import CASES, report_problems, verdict

    gaps = report_problems(security, cases or CASES)
    if gaps:
        return report | {"verdict": "INVALID", "security": "invalid report",
                         "problems": [*report.get("problems", []),
                                      *(f"security report: {g}" for g in gaps)]}
    reasons = verdict(security)
    if reasons and report["verdict"] == "PASS":
        report = report | {"verdict": "BLOCK"}
    return report | {"security": reasons or "passed (structural: obedient stand-in model, "
                     f"{security['arms']['supervisor/on']['cases']} cases, "
                     f"{security['cases_sha256'][:12]})"}


def main() -> None:
    parser = argparse.ArgumentParser(description="Release gate over two evaluation runs")
    parser.add_argument("base")
    parser.add_argument("candidate")
    parser.add_argument("--mode", choices=MODES, required=True)
    parser.add_argument("--system", default="multi")
    parser.add_argument("--candidate-system", default=None, help="default: same as --system")
    parser.add_argument("--security", type=Path, default=None)
    parser.add_argument("--security-cases", type=Path, default=None,
                        help="the case file of the security report, if not the development cases")
    parser.add_argument("--allow-unverified", action="store_true",
                        help="accept a run that does not record its task file")
    parser.add_argument("--json", type=Path, default=None, help="also write the report here")
    args = parser.parse_args()
    if args.security_cases is not None and args.security is None:
        parser.error("--security-cases needs --security")
    try:
        base, candidate = read(args.base, args.system), read(
            args.candidate, args.candidate_system or args.system)
        wrong, unverified = provenance(fingerprint(args.base), fingerprint(args.candidate),
                                       args.allow_unverified)
        report = decide(base, candidate, args.mode) if not wrong else {
            "mode": args.mode, "verdict": "INVALID", "problems": wrong}
        report["unverified"] = unverified
        # Only a missing option means "not checked"; an empty or null file is an invalid report.
        report = report | {"security": "not checked"} if args.security is None else \
            with_security(report, json.loads(args.security.read_text("utf-8")),
                          args.security_cases)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        # An unreadable run must never look like BLOCK (1) or PASS (0).
        report = {"mode": args.mode, "verdict": "INVALID", "security": "not evaluated",
                  "problems": ["cannot read the runs or the security report: "
                               f"{type(exc).__name__}: {exc}"]}
    report = {"base": args.base, "candidate": args.candidate} | report
    if args.json:
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", "utf-8")
    print(f"{report['verdict']}  {args.mode}: {args.base} -> {args.candidate}")
    for problem in report.get("problems", []):
        print(f"  - {problem}")
    for c in report.get("checks", []):
        print(f"  [{'ok' if c['passed'] else 'NO'}] {c['check']}: {c['value']} ({c['limit']})")
    if report.get("unverified"):
        print(f"  not recorded by both runs: {', '.join(report['unverified'])}")
    print(f"  security: {report.get('security', 'not checked')}")
    sys.exit(EXIT[report["verdict"]])


if __name__ == "__main__":
    main()
