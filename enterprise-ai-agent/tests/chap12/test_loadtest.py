"""Work B: the load-test harness runs end to end against the real app (tiny, fast)."""

from __future__ import annotations

import asyncio

from api.chap12_admission import AdmissionLimits
from evaluation.chap12_loadtest import markdown, run_sim


def test_sim_sweep_produces_consistent_rows() -> None:
    configs = {"unlimited": AdmissionLimits(max_inflight=100, max_queue=0, per_subject=100),
               "tight": AdmissionLimits(max_inflight=1, max_queue=0, queue_timeout=1,
                                        per_subject=100)}
    rows = asyncio.run(run_sim(configs, [3], duration=200, scale=0.002, seed=1))
    by = {r["config"]: r for r in rows}
    for r in rows:
        assert r["sent"] == (r["completed"] + r["degraded_deadline"] + r["rejected_429"]
                             + r["queue_timeout_503"] + r["other"])
        assert r["other"] == 0 and r["completed"] > 0
    assert by["unlimited"]["rejected_429"] == by["unlimited"]["queue_timeout_503"] == 0
    assert by["tight"]["queue_timeout_503"] > 0  # three clients, one slot, no queue: 503
    assert set(by["tight"]["reject_reasons"]) == {"queue_full"}
    assert sum(by["tight"]["reject_reasons"].values()) == by["tight"]["queue_timeout_503"]
    assert "| tight | 3 |" in markdown(rows, {"mode": "sim"})
