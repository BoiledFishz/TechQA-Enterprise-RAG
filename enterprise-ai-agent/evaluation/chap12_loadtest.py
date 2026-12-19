"""Work B: load test for the Chap12 API (python -m evaluation.chap12_loadtest).

Default mode ("sim") starts the real FastAPI app under uvicorn on 127.0.0.1 and drives it with
closed-loop HTTP clients. The app runs the real Supervisor (planning, dispatch, deadline, merge)
and real admission control; only the Workers are simulated:

  * RAG Worker: holds one shared "GPU" slot for a service time drawn from a lognormal fitted to
    Experiment A's measured multi-agent latency (median 12 s, mean 24 s), and respects the request
    deadline while waiting for the GPU - like the 6 GB card, which runs one model call at a time.
  * DB Worker: a few milliseconds, no GPU (SQLite templates).

All times are multiplied by --time-scale (default 0.01: a 24 s request takes 0.24 s) so a full
sweep runs in minutes; reported latencies are divided back to "real" seconds. What this measures
is the service layer (queueing, admission, deadlines, HTTP), not model quality or real GPU
behaviour. Mode "target" sends real requests to a running server for a small real measurement.

For each admission configuration and client concurrency it reports: completed responses per
minute and their latency P50/P95/P99 (status "completed": both parts answered in time), how many
HTTP 200s came back degraded because a Worker hit the request deadline, and 429/503 counts.
Clients are closed-loop and back off 30 real seconds after a 429 or 503.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import itertools
import json
import math
import random
import socket
import statistics
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from agents.chap12.budget import Budget, BudgetLimits
from agents.chap12.contracts import (
    Citation,
    DbPayload,
    RagPayload,
    TrustedContext,
    WorkerResult,
)
from agents.chap12.db_worker import Catalog, Product
from agents.chap12.supervisor import Supervisor
from api.chap12_admission import AdmissionLimits
from api.chap12_main import create_app, load_credentials

HERE = Path(__file__).resolve().parent
TOKEN = "loadtest-token"
REAL_DEADLINE = 150.0          # Supervisor budget deadline in production (seconds)
REAL_QUEUE_TIMEOUT = 30.0      # admission queue timeout default (seconds)
MEDIAN, MEAN = 12.0, 24.0      # Experiment A multi latency on the sample split (seconds)
SIGMA = math.sqrt(2 * math.log(MEAN / MEDIAN))
CATALOG = Catalog([Product("SSCRJU", "IBM Streams")])
BODY = {"query": "IBM Streams environment variable", "goal": "explain_and_data"}


class SimWorker:
    """Stands in for a Worker; the RAG one queues for the single simulated GPU."""

    def __init__(self, name: str, gpu: asyncio.Semaphore, scale: float,
                 rng: random.Random) -> None:
        self.name, self.gpu, self.scale, self.rng = name, gpu, scale, rng

    async def run(self, run_id: str, task_id: str, request: Any, ctx: TrustedContext,
                  budget: Budget) -> WorkerResult:
        def result(status: str, payload: Any = None, error: str | None = None) -> WorkerResult:
            return WorkerResult.model_validate({
                "run_id": run_id, "task_id": task_id, "worker": self.name, "status": status,
                "payload": payload,
                "error": None if error is None else {"category": error, "message": error}})
        if self.name == "database":
            await asyncio.sleep(0.005 * self.scale)
            return result("completed", DbPayload(
                operation="count_documents", product_name="IBM Streams", product_id="SSCRJU",
                date_from=None, date_to=None, doc_class=None, metric="m", unit="documents",
                count=3, snapshot="sim", query_template="count_documents"))
        service = self.rng.lognormvariate(math.log(MEDIAN), SIGMA) * self.scale
        if budget.remaining() <= 0:
            return result("timeout", error="timeout")
        try:
            await asyncio.wait_for(self.gpu.acquire(), timeout=budget.remaining())
        except TimeoutError:
            return result("timeout", error="timeout")
        try:
            if service > budget.remaining():
                await asyncio.sleep(max(budget.remaining(), 0.0))
                return result("timeout", error="timeout")
            await asyncio.sleep(service)
        finally:
            self.gpu.release()
        return result("completed", RagPayload(
            answer="Set it with streamtool.", confidence=0.5, rag_status="answered",
            citations=[Citation(source_id="S1", doc_id="swg21996508",
                                quote="streamtool setproperty")]))


@dataclass
class Cell:
    config: str
    clients: int
    sent: int = 0
    ok: int = 0           # HTTP 200 and status "completed": both parts answered in time
    deadline: int = 0     # HTTP 200, but a Worker hit the request deadline (partial / timeout)
    rejected: int = 0     # 429: subject over its limit
    queue_timeout: int = 0  # 503: service full (immediate) or queue wait timeout; see reasons
    other: int = 0
    reasons: Counter[str] = field(default_factory=Counter)   # 429/503 by response `reason`
    statuses: Counter[str] = field(default_factory=Counter)  # body status of non-completed 200s
    latencies: list[float] = field(default_factory=list)  # real seconds, completed only
    by_goal: dict[str, list[float]] = field(default_factory=dict)  # completed, per task type
    wall: float = 0.0     # real seconds

    def row(self) -> dict[str, Any]:
        lat = sorted(self.latencies)

        def pct(q: float) -> float | None:
            return None if not lat else round(lat[min(len(lat) - 1, int(q * len(lat)))], 1)
        return {"config": self.config, "clients": self.clients, "sent": self.sent,
                "completed": self.ok, "degraded_deadline": self.deadline,
                "rejected_429": self.rejected, "queue_timeout_503": self.queue_timeout,
                "other": self.other, "reject_reasons": dict(self.reasons),
                "degraded_statuses": dict(self.statuses),
                "completed_per_min": round(60 * self.ok / self.wall, 2) if self.wall else None,
                "p50_s": pct(0.50), "p95_s": pct(0.95), "p99_s": pct(0.99),
                "mean_s": round(statistics.mean(lat), 1) if lat else None,
                "completed_by_goal": {
                    goal: {"n": len(v), "p50_s": round(sorted(v)[len(v) // 2], 1),
                           "p95_s": round(sorted(v)[min(len(v) - 1, int(0.95 * len(v)))], 1)}
                    for goal, v in sorted(self.by_goal.items())}}


async def drive(base: str, headers: dict[str, str], clients: int, duration: float,
                scale: float, cell: Cell, bodies: list[dict[str, Any]] | None = None,
                backoff: float | None = None) -> None:
    """Closed loop: each client sends its next request when the last one ends. After a 429 it
    waits `backoff` real seconds (default: the Retry-After header); likewise after a 503."""
    async with httpx.AsyncClient(base_url=base, timeout=None,
                                 limits=httpx.Limits(max_connections=clients + 4)) as c:
        requests = itertools.cycle(bodies or [BODY])

        async def loop() -> None:
            while time.monotonic() < stop:
                body = next(requests)
                t0 = time.monotonic()
                r = await c.post("/v1/chap12/analyze", json=body, headers=headers)
                elapsed = (time.monotonic() - t0) / scale
                cell.sent += 1
                if r.status_code == 200:
                    if r.json().get("status") == "completed":
                        cell.ok += 1
                        cell.latencies.append(elapsed)
                        cell.by_goal.setdefault(str(body.get("goal")), []).append(elapsed)
                    else:
                        # In "sim" this can only be the RAG deadline; against a real service
                        # check `degraded_statuses` (partial / no_data / timeout ...).
                        cell.deadline += 1
                        cell.statuses[str(r.json().get("status"))] += 1
                elif r.status_code in (429, 503):
                    # 429: this subject over its limit; 503: service full or queue timeout.
                    # Both ask the client to come back later, so both back off.
                    if r.status_code == 429:
                        cell.rejected += 1
                    else:
                        cell.queue_timeout += 1
                    try:
                        cell.reasons[str(r.json().get("reason"))] += 1
                    except ValueError:
                        cell.reasons["unparsed"] += 1
                    wait = backoff if backoff is not None else float(
                        r.headers.get("Retry-After", "1"))
                    await asyncio.sleep(wait * scale)
                else:
                    cell.other += 1
        started = time.monotonic()
        stop = started + duration  # after client set-up (Codex: Windows init took 0.4-0.75 s)
        await asyncio.gather(*(loop() for _ in range(clients)))
        cell.wall = (time.monotonic() - started) / scale


def make_factory(supervisor: Supervisor) -> Any:
    return lambda: supervisor


def load_bodies(path: Path, limit_per_type: int) -> list[dict[str, Any]]:
    """Request bodies from a Chap12 task file, interleaved by type so every client mixes them."""
    per_type: dict[str, list[dict[str, Any]]] = {}
    for line in path.read_text("utf-8").splitlines():
        if not line.strip():
            continue
        task = json.loads(line)
        group = per_type.setdefault(task["type"], [])
        if len(group) < limit_per_type:
            group.append({k: task[k] for k in ("query", "goal", "data_request") if k in task}
                         | {"query": task["query"][:4000]})
    mixed = [b for row in itertools.zip_longest(*per_type.values()) for b in row if b]
    return mixed


RAG_GOALS = {"explain", "explain_and_data"}
BAD_STATUSES = {"failed", "timeout", "permission_denied"}


def parse_expect(text: str | None) -> dict[str, float]:
    """"max_inflight=1,max_queue=4" -> {"max_inflight": 1.0, "max_queue": 4.0}"""
    out: dict[str, float] = {}
    for item in (text or "").split(","):
        if item.strip():
            key, _, value = item.partition("=")
            out[key.strip()] = float(value)
    return out


def preflight_problems(health: int, stats_status: int, limits: dict[str, Any] | None,
                       runs: list[dict[str, Any]], expect: dict[str, float]) -> list[str]:
    """Every warm-up must succeed on its own, and the live limits must be the expected ones
    (Codex review of b4f22fc: one model call among three failed warm-ups passed before)."""
    problems = []
    if health != 200:
        problems.append(f"/healthz returned {health}")
    if stats_status != 200:
        problems.append(f"/stats returned {stats_status}: token must be a monitoring subject")
    for key, want in expect.items():
        got = (limits or {}).get(key)
        if got is None or float(got) != want:
            problems.append(f"limit {key} is {got}, expected {want:g}")
    if not runs:
        problems.append("no warm-up request")
    for run in runs:
        where = f"warm-up {run['goal']}"
        if run["http"] != 200:
            problems.append(f"{where}: HTTP {run['http']}")
        elif run["status"] in BAD_STATUSES or run["status"] is None:
            problems.append(f"{where}: status {run['status']}")
        if run["goal"] in RAG_GOALS and not (run["llm_calls"] or 0) > 0:
            problems.append(f"{where}: no model call (offline profile or wrong service?)")
    return problems


async def preflight(base: str, headers: dict[str, str], bodies: list[dict[str, Any]],
                    warmup: int, expect: dict[str, float] | None = None) -> dict[str, Any]:
    """Check the real service before timing anything: it answers, it is the configuration we
    think it is, and it really calls models (not the offline profile, not refused by limits)."""
    async with httpx.AsyncClient(base_url=base, timeout=None) as c:
        health = (await c.get("/healthz")).status_code
        stats = await c.get("/v1/chap12/stats", headers=headers)
        runs = []
        for body in bodies[:warmup]:
            t0 = time.monotonic()
            r = await c.post("/v1/chap12/analyze", json=body, headers=headers)
            data = r.json() if r.headers.get("content-type", "").startswith(
                "application/json") else {}
            runs.append({"goal": body.get("goal"), "http": r.status_code,
                         "status": data.get("status"),
                         "llm_calls": (data.get("usage") or {}).get("llm_calls"),
                         "seconds": round(time.monotonic() - t0, 1)})
    stats_body = stats.json() if stats.status_code == 200 else None
    problems = preflight_problems(health, stats.status_code,
                                  (stats_body or {}).get("limits"), runs, expect or {})
    return {"healthz": health, "stats": stats_body, "warmup": runs, "expect": expect or {},
            "problems": problems}


async def final_stats(base: str, headers: dict[str, str]) -> Any:
    async with httpx.AsyncClient(base_url=base, timeout=30) as c:
        r = await c.get("/v1/chap12/stats", headers=headers)
        return r.json() if r.status_code == 200 else None


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def run_sim(configs: dict[str, AdmissionLimits], levels: list[int], duration: float,
                  scale: float, seed: int) -> list[dict[str, Any]]:
    import uvicorn

    rows = []
    for name, limits in configs.items():
        for clients in levels:
            rng = random.Random(seed)
            gpu = asyncio.Semaphore(1)
            workers = {w: SimWorker(w, gpu, scale, rng) for w in ("rag", "database")}
            supervisor = Supervisor(workers, CATALOG,  # type: ignore[arg-type]
                                    BudgetLimits(deadline_seconds=REAL_DEADLINE * scale))
            credentials = load_credentials(json.dumps({
                hashlib.sha256(TOKEN.encode()).hexdigest(): {
                    "subject_id": "load", "tenant_id": "t",
                    "allowed_workers": ["rag", "database"],
                    "allowed_db_operations": ["count_documents"],
                    "allowed_product_ids": ["*"]}}))
            app = create_app(make_factory(supervisor), credentials, limits)
            port = free_port()
            server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                                   log_level="warning", lifespan="off"))
            serving = asyncio.create_task(server.serve())
            while not server.started:  # noqa: ASYNC110 - uvicorn exposes only a flag
                await asyncio.sleep(0.01)
            cell = Cell(name, clients)
            try:
                # Retry-After is computed from scaled times, so back off a real 30 s instead.
                await drive(f"http://127.0.0.1:{port}", {"Authorization": f"Bearer {TOKEN}"},
                            clients, duration * scale, scale, cell, backoff=REAL_QUEUE_TIMEOUT)
            finally:
                server.should_exit = True
                await serving
            rows.append(cell.row())
            print(json.dumps(rows[-1]), flush=True)
    return rows


def sim_configs(scale: float, clients_max: int) -> dict[str, AdmissionLimits]:
    unlimited = AdmissionLimits(max_inflight=10_000, max_queue=0,
                                queue_timeout=REAL_QUEUE_TIMEOUT * scale, per_subject=10_000)
    return {
        "no_admission": unlimited,
        "inflight1_queue4": AdmissionLimits(max_inflight=1, max_queue=4,
                                            queue_timeout=REAL_QUEUE_TIMEOUT * scale,
                                            per_subject=clients_max + 1),
        "inflight2_queue4": AdmissionLimits(max_inflight=2, max_queue=4,
                                            queue_timeout=REAL_QUEUE_TIMEOUT * scale,
                                            per_subject=clients_max + 1),
    }


def markdown(rows: list[dict[str, Any]], meta: dict[str, Any]) -> str:
    head = ("| 配置 | 并发客户端 | 发出 | 完整完成 | 超时降级 | 429 | 503 | 完成/分钟 | "
            "P50 秒 | P95 秒 | P99 秒 |\n| --- | --- | --- | --- | --- | --- | --- | --- | "
            "--- | --- | --- |\n")
    body = "".join(
        f"| {r['config']} | {r['clients']} | {r['sent']} | {r['completed']} | "
        f"{r['degraded_deadline']} | {r['rejected_429']} | {r['queue_timeout_503']} | "
        f"{r['completed_per_min']} | {r['p50_s']} | {r['p95_s']} | {r['p99_s']} |\n"
        for r in rows)
    return (f"# Chap12 API 压测（{meta['mode']}）\n\n```json\n{json.dumps(meta, indent=1)}\n```\n\n"
            + head + body)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", choices=["sim", "target"], default="sim")
    parser.add_argument("--levels", default="1,2,4,8,16")
    parser.add_argument("--duration", type=float, default=600.0,
                        help="per cell, in real seconds (sim: scaled by --time-scale)")
    parser.add_argument("--time-scale", type=float, default=0.01)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--target", default="http://127.0.0.1:8000")
    parser.add_argument("--token", default=None,
                        help="target mode: bearer token of a monitoring subject")
    parser.add_argument("--tasks", type=Path, default=None,
                        help="target mode: Chap12 task file to cycle through (default: one query)")
    parser.add_argument("--limit-per-type", type=int, default=30)
    parser.add_argument("--backoff", type=float, default=None,
                        help="target mode: fixed client back-off after 429/503 (s); default "
                             "Retry-After. Fix it when comparing server queue timeouts.")
    parser.add_argument("--warmup", type=int, default=3,
                        help="target mode: untimed requests that must succeed before timing")
    parser.add_argument("--label", default="target")
    parser.add_argument("--expect-limits", default=None,
                        help='target mode: e.g. "max_inflight=1,max_queue=4,per_subject=5,'
                             'queue_timeout_seconds=30"; preflight fails on any mismatch')
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    levels = [int(x) for x in args.levels.split(",") if x]
    meta: dict[str, Any] = {"mode": args.mode, "levels": levels, "duration_real_s": args.duration,
                            "seed": args.seed}
    if args.mode == "sim":
        meta |= {"time_scale": args.time_scale, "deadline_real_s": REAL_DEADLINE,
                 "queue_timeout_real_s": REAL_QUEUE_TIMEOUT,
                 "rag_service_lognormal": {"median_s": MEDIAN, "mean_s": MEAN},
                 "gpu_slots": 1}
        rows = asyncio.run(run_sim(sim_configs(args.time_scale, max(levels)), levels,
                                   args.duration, args.time_scale, args.seed))
    else:
        if not args.token:
            parser.error("--token is required in target mode")
        headers = {"Authorization": f"Bearer {args.token}"}
        bodies = load_bodies(args.tasks, args.limit_per_type) if args.tasks else [BODY]
        check = asyncio.run(preflight(args.target, headers, bodies, args.warmup,
                                      parse_expect(args.expect_limits)))
        meta |= {"target": args.target, "label": args.label, "backoff_s": args.backoff,
                 "tasks": str(args.tasks) if args.tasks else "fixed single query",
                 "request_bodies": len(bodies), "preflight": check}
        print(json.dumps(check, ensure_ascii=False), flush=True)
        if check["problems"]:
            raise SystemExit("preflight failed: " + "; ".join(check["problems"]))
        rows = []
        for clients in levels:
            cell = Cell(args.label, clients)
            asyncio.run(drive(args.target, headers, clients, args.duration, 1.0, cell,
                              bodies=bodies[args.warmup:] + bodies[:args.warmup],
                              backoff=args.backoff))
            rows.append(cell.row())
            print(json.dumps(rows[-1]), flush=True)
        meta["stats_after"] = asyncio.run(final_stats(args.target, headers))
    out = args.output or HERE / "results" / "chap12" / f"loadtest_{args.mode}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "loadtest.json").write_text(json.dumps({"meta": meta, "rows": rows}, indent=1),
                                       "utf-8")
    (out / "loadtest.md").write_text(markdown(rows, meta), "utf-8")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
