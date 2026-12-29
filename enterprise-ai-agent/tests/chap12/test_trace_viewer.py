"""The viewer's data must match the stored runs."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from evaluation.chap12_trace_viewer import DEFAULT, RESULTS, build, write


def test_every_stored_task_is_shown_with_the_reported_layer(tmp_path: Path) -> None:
    write(tmp_path, DEFAULT, tmp_path / "no-index.sqlite")
    assert (tmp_path / "index.html").is_file()
    data = json.loads((tmp_path / "data.js").read_text("utf-8").split("const RUNS=", 1)[1]
                      .rstrip().rstrip(";"))
    adopted, compared = data
    layers = Counter(r["layer"] for t in adopted["tasks"] for r in t["runs"])
    report = json.loads((RESULTS / adopted["run"] / "layer_attribution.json").read_text("utf-8"))
    assert layers == {k: v["Y"] + v["N"] for k, v in report["by_layer"].items()}
    assert len(adopted["tasks"]) == 150 and layers["correct"] == 66
    assert [[r["system"] for r in t["runs"]] for t in compared["tasks"]] == [["multi", "loop"]] * 15
    assert [sum(t["runs"][i]["correct"] for t in compared["tasks"]) for i in (0, 1)] == [12, 9]


def test_missing_steps_are_null_not_empty() -> None:
    for name, title in DEFAULT.items():
        for task in build(name, title)["tasks"]:
            for run in task["runs"]:
                assert run["judge"] != {} and run["data"] != {}
