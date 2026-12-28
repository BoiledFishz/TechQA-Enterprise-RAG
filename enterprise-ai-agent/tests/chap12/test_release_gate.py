"""Release gate: each check must be able to block on its own, and bad input is never a PASS."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from evaluation.chap12_release_gate import decide, read

ROOT = Path(__file__).resolve().parents[2]
Rows = list[dict[str, Any]]


def run(n: int = 150) -> Rows:
    """0-99 answerable (first 50 correct), 100-149 not answerable (first 25 refused)."""
    rows = []
    for i in range(n):
        y = i < 100
        correct = i < 50 if y else i < 125
        rows.append({"system": "multi", "task_id": f"T{i:03}", "repeat": 1,
                     "type": "explain_and_data", "status": "completed", "error": None,
                     "published": y or not correct, "latency_ms": 100.0,
                     "score": {"answerable": y, "correct": correct, "data_correct": True,
                               **({"token_f1": 0.5} if y else {})}})
    return rows


def flip(rows: Rows, start: int, count: int, correct: bool) -> Rows:
    for r in rows[start:start + count]:
        r["score"]["correct"] = correct
    return rows


def failed_checks(report: dict[str, Any]) -> list[str]:
    return [c["check"] for c in report["checks"] if not c["passed"]]


def test_same_run_passes_regression_but_is_no_upgrade() -> None:
    assert decide(run(), run(), "regression")["verdict"] == "PASS"
    report = decide(run(), run(), "upgrade")
    assert report["verdict"] == "BLOCK" and failed_checks(report) == ["net paired wins"]


def test_upgrade_boundary() -> None:
    assert decide(run(), flip(run(), 50, 5, True), "upgrade")["verdict"] == "PASS"
    assert decide(run(), flip(run(), 50, 4, True), "upgrade")["verdict"] == "BLOCK"


def test_many_wins_do_not_buy_lost_answers() -> None:
    candidate = flip(flip(run(), 50, 30, True), 0, 4, False)
    assert failed_checks(decide(run(), candidate, "upgrade")) == [
        "correct answerable answers lost"]


def spoil(rows: Rows, what: str) -> Rows:
    if what == "failed or timed out":
        rows[60]["status"] = "timeout"
    elif what == "token F1, answered by both":
        for r in rows[:100]:
            r["score"]["token_f1"] = 0.44
    elif what == "unanswerable questions answered":  # wrong either way, so `correct` is silent
        for r in rows[100:104]:
            r["published"] = True
    elif what == "correct data parts lost":
        rows[70]["score"]["data_correct"] = False
    elif what == "mean latency (ms)":
        for r in rows:
            r["latency_ms"] = 151.0
    elif what == "net paired wins":
        flip(rows, 100, 4, False)
    elif what == "correct answerable answers lost":
        flip(flip(rows, 0, 4, False), 50, 4, True)
    return rows


@pytest.mark.parametrize("what", [
    "net paired wins", "correct answerable answers lost", "failed or timed out",
    "token F1, answered by both", "unanswerable questions answered",
    "correct data parts lost", "mean latency (ms)"])
def test_each_regression_check_blocks_alone(what: str) -> None:
    report = decide(run(), spoil(run(), what), "regression")
    assert report["verdict"] == "BLOCK" and failed_checks(report) == [what]


@pytest.mark.parametrize("mode", ["upgrade", "regression"])
def test_incomparable_runs_are_invalid(mode: str) -> None:
    relabelled = copy.deepcopy(run())
    relabelled[0]["score"]["answerable"] = False
    broken = run()
    for r in broken[:9]:
        r["failed_branches"] = ["dense"]
    for candidate in ([], run()[:-1], run() + run()[:1], relabelled, broken):
        report = decide(run(), candidate, mode)
        assert report["verdict"] == "INVALID" and report["problems"]
        assert decide(candidate, run(), mode)["verdict"] == "INVALID"


def test_eight_errors_of_150_are_still_comparable() -> None:
    candidate = run()
    for r in candidate[:8]:
        r["failed_branches"] = ["dense"]
    assert decide(run(), candidate, "regression")["verdict"] == "PASS"


def test_command_line_exit_codes(tmp_path: Path) -> None:
    def write(name: str, text: str) -> str:
        (tmp_path / name).mkdir()
        (tmp_path / name / "runs.jsonl").write_text(text, encoding="utf-8")
        return str(tmp_path / name)

    def dump(rows: Rows) -> str:
        return "\n".join(map(json.dumps, rows))

    base = write("base", dump(run()))
    worse = write("worse", dump(flip(run(), 0, 10, False)))
    garbage = write("garbage", "{not json")
    for candidate, code, word in ((base, 0, "PASS"), (worse, 1, "BLOCK"),
                                  (garbage, 2, "INVALID"),
                                  (str(tmp_path / "missing"), 2, "INVALID")):
        out = tmp_path / "report.json"
        done = subprocess.run(
            [sys.executable, "-m", "evaluation.chap12_release_gate", base, candidate,
             "--mode", "regression", "--json", str(out)],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
        assert done.returncode == code, done.stderr
        assert done.stdout.startswith(word)
        assert json.loads(out.read_text("utf-8"))["verdict"] == word


def test_text_false_is_not_published(tmp_path: Path) -> None:
    row = run()[0] | {"published": "False"}
    (tmp_path / "runs.jsonl").write_text(json.dumps(row), encoding="utf-8")
    assert read(str(tmp_path))[0]["published"] is False
