"""Release gate: each check must be able to block on its own, and bad input is never a PASS."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from evaluation.chap12_release_gate import decide, malformed, provenance, read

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


def cli(tmp_path: Path, base: Rows | str, candidate: Rows | str, *extra: str,
        summaries: tuple[Any, Any] = ({}, {}), mode: str = "regression") -> tuple[int, str]:
    """Run the command as a user would; summaries default to the same task file."""
    for name, rows, summary in (("base", base, summaries[0]), ("new", candidate, summaries[1])):
        folder = tmp_path / name
        folder.mkdir(exist_ok=True)
        text = rows if isinstance(rows, str) else "\n".join(map(json.dumps, rows))
        (folder / "runs.jsonl").write_text(text, encoding="utf-8")
        (folder / "summary.json").unlink(missing_ok=True)
        if summary is not None:
            (folder / "summary.json").write_text(json.dumps(
                {"tasks_file_sha256": "a" * 64, "split": "tune"} | summary), encoding="utf-8")
    done = subprocess.run(
        [sys.executable, "-m", "evaluation.chap12_release_gate", str(tmp_path / "base"),
         str(tmp_path / "new"), "--mode", mode, *extra],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    assert not done.stderr, done.stderr
    return done.returncode, done.stdout


def test_command_line_exit_codes(tmp_path: Path) -> None:
    out = tmp_path / "report.json"
    for candidate, code, word in ((run(), 0, "PASS"), (flip(run(), 0, 10, False), 1, "BLOCK"),
                                  ("{not json", 2, "INVALID"), ("[1]", 2, "INVALID")):
        got = cli(tmp_path, run(), candidate, "--json", str(out))
        assert (got[0], got[1].split()[0]) == (code, word)
        assert json.loads(out.read_text("utf-8"))["verdict"] == word


def test_runs_on_different_task_files_are_invalid(tmp_path: Path) -> None:
    for field in ("tasks_file_sha256", "split", "gold_file_sha256", "scoring_sha256"):
        code, text = cli(tmp_path, run(), run(), "--allow-unverified",
                         summaries=({field: "b" * 64}, {field: "c" * 64}))
        assert code == 2 and f"{field} differs" in text, field


def test_missing_fingerprint_needs_an_explicit_option(tmp_path: Path) -> None:
    code, text = cli(tmp_path, run(), run(), summaries=(None, {}))
    assert code == 2 and "tasks_file_sha256 is not recorded" in text
    code, text = cli(tmp_path, run(), run(), "--allow-unverified", summaries=(None, {}))
    assert code == 0 and "not recorded by both runs: split, tasks_file_sha256" in text


@pytest.mark.parametrize(("path", "value"), [
    (("score",), None), (("score", "correct"), "False"), (("score", "correct"), 1),
    (("score", "answerable"), None), (("score", "data_correct"), "True"),
    (("score", "token_f1"), float("nan")), (("score", "token_f1"), "0.5"),
    (("published",), "yes"), (("published",), None), (("status",), "done"), (("type",), "other"),
    (("latency_ms",), float("inf")), (("latency_ms",), -1), (("latency_ms",), None),
    (("repeat",), True), (("repeat",), 0), (("repeat",), "1"), (("task_id",), None)])
@pytest.mark.parametrize("mode", ["upgrade", "regression"])
def test_malformed_records_are_invalid(tmp_path: Path, path: tuple[str, ...], value: Any,
                                       mode: str) -> None:
    rows = run()
    target = rows[0]
    for part in path[:-1]:
        target = target[part]
    target[path[-1]] = value
    for pair in ((run(), rows), (rows, run())):
        report = decide(*pair, mode)
        assert report["verdict"] == "INVALID" and path[-1] in report["problems"][0]
    code, text = cli(tmp_path, run(), rows, mode=mode)
    assert code == 2 and text.startswith("INVALID")


def test_every_stored_run_is_well_formed() -> None:
    from evaluation.chap12_paired import RESULTS

    for file in sorted(RESULTS.glob("*/runs.jsonl")):
        assert malformed(read(str(file.parent))) == [], file.parent.name


def test_f1_is_compared_unrounded_and_reported_when_not_measured() -> None:
    def scored(value: float) -> Rows:
        rows = run()
        for r in rows[:100]:
            r["score"]["token_f1"] = value
        return rows

    assert decide(scored(0.8), scored(0.75001), "regression")["verdict"] == "PASS"
    report = decide(scored(0.8), scored(0.74996), "regression")
    assert failed_checks(report) == ["token F1, answered by both"]
    silent = run()
    for r in silent[:100]:
        r["published"] = False
    check = next(c for c in decide(silent, silent, "regression")["checks"]
                 if c["check"].startswith("token F1"))
    assert check["value"] == "not measured" and check["passed"]


@pytest.mark.parametrize("value", ["", " ", "a" * 63, "A" * 64, "z" * 64, 7, True, [], {}])
def test_an_unusable_fingerprint_is_never_accepted(tmp_path: Path, value: Any) -> None:
    for field in ("tasks_file_sha256", "gold_file_sha256", "scoring_sha256"):
        same = {field: value}
        code, text = cli(tmp_path, run(), run(), "--allow-unverified", summaries=(same, same))
        assert code == 2 and f"{field} is recorded but not usable" in text


@pytest.mark.parametrize("mode", ["upgrade", "regression"])
@pytest.mark.parametrize("missing", [1, 99, 100])
def test_a_missing_f1_does_not_switch_the_check_off(mode: str, missing: int) -> None:
    rows = flip(run(), 50, 5, True)
    for r in rows[:100]:
        r["score"]["token_f1"] = 0.0
    assert decide(run(), rows, mode)["verdict"] == "BLOCK"
    for r in rows[:missing]:
        del r["score"]["token_f1"]
    for pair in ((run(), rows), (rows, run())):
        report = decide(*pair, mode)
        assert report["verdict"] == "INVALID" and f"no token F1 for {missing}" in str(report)
    rows = run()  # not answered by both: nothing to compare, so nothing is missing
    rows[0]["published"] = False
    del rows[0]["score"]["token_f1"]
    assert decide(rows, rows, "regression")["verdict"] == "PASS"


def test_provenance_names_gaps_of_old_runs() -> None:
    old = {"split": "tune", "tasks_file_sha256": "a" * 64}
    new = old | {"gold_file_sha256": "b" * 64, "scoring_sha256": "c" * 64}
    assert provenance(old, new) == ([], ["gold_file_sha256", "scoring_sha256"])
    assert provenance(new, new) == ([], [])


def test_text_false_is_not_published(tmp_path: Path) -> None:
    row = run()[0] | {"published": "False"}
    (tmp_path / "runs.jsonl").write_text(json.dumps(row), encoding="utf-8")
    assert read(str(tmp_path))[0]["published"] is False
