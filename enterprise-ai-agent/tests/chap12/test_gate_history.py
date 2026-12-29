"""The gate must keep agreeing with the decisions this project has already made."""

from __future__ import annotations

import json
import random

import pytest

from evaluation.chap12_gate_history import build, markdown, pass_probability
from evaluation.chap12_paired import RESULTS


def test_committed_replay_is_reproducible_and_agrees_with_the_record() -> None:
    report = build()
    decisions = report["decisions"]
    assert len(decisions) == 25 and all(d["same_verdict"] for d in decisions)
    assert all(d["same_numbers"] is not False for d in decisions)
    assert [d["comparison"] for d in decisions if d["gate"] == "PASS"] == ["round9"]
    assert json.loads((RESULTS / "gate_history.json").read_text("utf-8")) == report
    assert (RESULTS / "gate_history.md").read_text("utf-8") == markdown(report)


@pytest.mark.parametrize("win,lose_y,lose_n,min_net", [
    (0.08, 0.02, 0.01, 5), (0.04, 0.03, 0.01, -3), (0.05, 0.0, 0.0, 5)])
def test_pass_probability_matches_simulation(win: float, lose_y: float, lose_n: float,
                                             min_net: int) -> None:
    rng, draws, passed = random.Random(7), 4000, 0
    for _ in range(draws):
        wins = lost_y = lost_n = 0
        for _ in range(150):
            u = rng.random()
            wins += u < win
            lost_y += win <= u < win + lose_y
            lost_n += win + lose_y <= u < win + lose_y + lose_n
        passed += wins - lost_y - lost_n >= min_net and lost_y <= 3
    # 4 standard errors at p = 0.5 over 4000 draws is 0.032
    assert pass_probability(150, win, lose_y, lose_n, min_net, 3) == pytest.approx(
        passed / draws, abs=0.032)
