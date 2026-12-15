"""Work B: admission control and SSE streaming through the real FastAPI app.

Uses the real Supervisor (planner, dispatch, merge) over fake Workers, so the streamed trace
events are the ones production would emit.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any

import httpx
import pytest

from agents.chap12.budget import BudgetLimits
from agents.chap12.supervisor import Supervisor
from api.chap12_admission import AdmissionLimits
from api.chap12_main import create_app, load_credentials
from tests.chap12.test_supervisor import CATALOG, FakeWorker

TOKENS = {"alice": "token-a", "bob": "token-b"}
CREDENTIALS = load_credentials(json.dumps({
    hashlib.sha256(token.encode()).hexdigest(): {
        "subject_id": subject, "tenant_id": "t", "allowed_workers": ["rag", "database"],
        "allowed_db_operations": ["count_documents", "count_by_year", "list_recent_documents",
                                  "search_product_documents"],
        "allowed_product_ids": ["*"]}
    for subject, token in TOKENS.items()}))
BODY = {"query": "IBM Streams env var", "goal": "explain_and_data"}


def auth(subject: str = "alice") -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKENS[subject]}"}


def app_with(delay: float = 0.0, **limits: Any) -> Any:
    supervisor = Supervisor({"rag": FakeWorker("rag", delay=delay),
                             "database": FakeWorker("database", delay=delay)}, CATALOG,
                            BudgetLimits(deadline_seconds=30))
    return create_app(lambda: supervisor, CREDENTIALS, AdmissionLimits(**limits),
                      monitors={("t", "alice")})


def client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                             timeout=30)


def parse(text: str) -> list[tuple[str, Any]]:
    out = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line
                     and not line.startswith(":"))
        if "event" in lines:
            out.append((lines["event"], json.loads(lines["data"])))
    return out


def test_stream_sends_admitted_trace_and_result() -> None:
    async def go() -> list[tuple[str, Any]]:
        async with client(app_with(max_inflight=1, max_queue=2)) as c:
            r = await c.post("/v1/chap12/analyze/stream", json=BODY, headers=auth())
            assert r.status_code == 200
            assert r.headers["content-type"].startswith("text/event-stream")
            return parse(r.text)
    events = asyncio.run(go())
    kinds = [k for k, _ in events]
    assert kinds[0] == "admitted" and kinds[-1] == "result"
    traces = [d for k, d in events if k == "trace"]
    assert traces[0]["event"] == "planned" and traces[0]["detail"] == "rag,database"
    assert {"dispatched", "result"} <= {t["event"] for t in traces}
    final = events[-1][1]
    assert final["status"] == "completed" and final["data_result"] is not None
    # the streamed trace is exactly the final response's trace
    assert traces == final["trace"]


def test_stream_and_plain_endpoints_need_credentials() -> None:
    async def go() -> list[int]:
        async with client(app_with()) as c:
            return [(await c.post(path, json=BODY)).status_code for path in (
                "/v1/chap12/analyze/stream", "/v1/chap12/analyze")] + [
                (await c.get("/v1/chap12/stats")).status_code]
    assert asyncio.run(go()) == [401, 401, 401]


def test_service_full_is_503_with_retry_after_and_counted() -> None:
    async def go() -> tuple[list[int], dict[str, Any], httpx.Response]:
        app = app_with(delay=0.3, max_inflight=1, max_queue=1, queue_timeout=5, per_subject=5)
        async with client(app) as c:
            calls = [c.post("/v1/chap12/analyze", json=BODY, headers=auth()) for _ in range(4)]
            responses = await asyncio.gather(*calls)
            stats = (await c.get("/v1/chap12/stats", headers=auth())).json()
            rejected = next(r for r in responses if r.status_code != 200)
            return sorted(r.status_code for r in responses), stats, rejected
    codes, stats, rejected = asyncio.run(go())
    assert codes == [200, 200, 503, 503]  # 1 running + 1 queued, the rest turned away at once
    assert int(rejected.headers["Retry-After"]) >= 1
    assert rejected.json()["reason"] == "queue_full"
    assert stats["counts"]["admitted"] == 2 and stats["counts"]["rejected_queue_full"] == 2
    assert stats["inflight"] == 0 and stats["queued"] == 0


def test_subject_over_its_limit_is_429() -> None:
    async def go() -> list[httpx.Response]:
        app = app_with(delay=0.3, max_inflight=1, max_queue=5, per_subject=1)
        async with client(app) as c:
            first = asyncio.create_task(c.post("/v1/chap12/analyze", json=BODY, headers=auth()))
            await asyncio.sleep(0.05)
            second = await c.post("/v1/chap12/analyze", json=BODY, headers=auth())
            return [await first, second]
    first, second = asyncio.run(go())
    assert first.status_code == 200 and second.status_code == 429
    assert second.json()["reason"] == "subject_limit" and int(second.headers["Retry-After"]) >= 1


def test_stats_are_for_monitoring_subjects_only() -> None:
    async def go() -> list[httpx.Response]:
        async with client(app_with()) as c:
            return [await c.get("/v1/chap12/stats", headers=auth(s)) for s in ("alice", "bob")]
    monitor, other = asyncio.run(go())
    assert monitor.status_code == 200 and monitor.headers["Cache-Control"] == "no-store"
    assert other.status_code == 403
    assert "alice" not in monitor.text and "bob" not in monitor.text


def test_stream_overload_is_a_plain_503() -> None:
    async def go() -> list[int]:
        app = app_with(delay=0.3, max_inflight=1, max_queue=0, per_subject=5)
        async with client(app) as c:
            first = asyncio.create_task(c.post("/v1/chap12/analyze", json=BODY, headers=auth()))
            await asyncio.sleep(0.05)
            second = await c.post("/v1/chap12/analyze/stream", json=BODY, headers=auth("bob"))
            return [(await first).status_code, second.status_code]
    assert asyncio.run(go()) == [200, 503]


def test_queued_stream_reports_queueing_then_runs() -> None:
    async def go() -> list[str]:
        app = app_with(delay=0.2, max_inflight=1, max_queue=2, per_subject=5)
        async with client(app) as c:
            first = asyncio.create_task(c.post("/v1/chap12/analyze", json=BODY, headers=auth()))
            await asyncio.sleep(0.05)
            r = await c.post("/v1/chap12/analyze/stream", json=BODY, headers=auth("bob"))
            await first
            return [k for k, _ in parse(r.text)]
    kinds = asyncio.run(go())
    assert kinds[:2] == ["queued", "admitted"] and kinds[-1] == "result"


def test_stream_queue_timeout_is_an_error_event_with_retry_hint() -> None:
    async def go() -> list[tuple[str, Any]]:
        app = app_with(delay=0.5, max_inflight=1, max_queue=2, queue_timeout=0.05, per_subject=5)
        async with client(app) as c:
            first = asyncio.create_task(c.post("/v1/chap12/analyze", json=BODY, headers=auth()))
            await asyncio.sleep(0.05)
            r = await c.post("/v1/chap12/analyze/stream", json=BODY, headers=auth("bob"))
            await first
            return parse(r.text)
    events = asyncio.run(go())
    assert [k for k, _ in events] == ["queued", "error"]
    assert events[1][1]["status"] == 503 and events[1][1]["reason"] == "queue_timeout"
    assert events[1][1]["retry_after"] >= 1


def test_queue_timeout_is_503() -> None:
    async def go() -> tuple[int, str]:
        app = app_with(delay=0.5, max_inflight=1, max_queue=2, queue_timeout=0.05, per_subject=5)
        async with client(app) as c:
            first = asyncio.create_task(c.post("/v1/chap12/analyze", json=BODY, headers=auth()))
            await asyncio.sleep(0.05)
            second = await c.post("/v1/chap12/analyze", json=BODY, headers=auth("bob"))
            await first
            return second.status_code, second.headers.get("Retry-After", "")
    status, retry = asyncio.run(go())
    assert status == 503 and int(retry) >= 1


@pytest.mark.parametrize("cancel_after", [0.05, 0.25])
def test_client_leaving_a_stream_frees_the_slot(cancel_after: float) -> None:
    """Leaving while queued (0.05 s) or while running (0.25 s) must give the place back."""
    async def go() -> dict[str, Any]:
        app = app_with(delay=0.2, max_inflight=1, max_queue=2, per_subject=5)
        async with client(app) as c:
            first = asyncio.create_task(c.post("/v1/chap12/analyze", json=BODY, headers=auth()))
            await asyncio.sleep(0.02)

            async def read_stream() -> None:
                async with c.stream("POST", "/v1/chap12/analyze/stream", json=BODY,
                                    headers=auth("bob")) as r:
                    async for _ in r.aiter_bytes():
                        pass
            reader = asyncio.create_task(read_stream())
            await asyncio.sleep(cancel_after)
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
            await first
            await asyncio.sleep(0.3)
            return dict(app.state.admission.stats())
    stats = asyncio.run(go())
    assert stats["inflight"] == 0 and stats["queued"] == 0
