"""Work B: client disconnects against a real uvicorn server over TCP (Codex review of 925613e).

Checks, for the plain endpoint and the stream, queued and running: the Worker is cancelled, the
place is given back only after the Worker has stopped, the next request never overlaps the old
one, a request whose client left while queued never starts, and repeated disconnects leave no
pending tasks behind.
"""

from __future__ import annotations

import asyncio
import json
import socket
from typing import Any

import uvicorn

from agents.chap12.budget import BudgetLimits
from agents.chap12.contracts import WorkerResult
from agents.chap12.supervisor import Supervisor
from api.chap12_admission import AdmissionLimits
from api.chap12_main import create_app
from tests.chap12.test_api_stream import CREDENTIALS, TOKENS
from tests.chap12.test_supervisor import CATALOG, FakeWorker, payload

BODY = {"query": "IBM Streams env var", "goal": "explain"}  # RAG Worker only


class Tracked:
    """A RAG Worker that blocks until released or cancelled, and records its lifecycle."""

    def __init__(self) -> None:
        self.active = self.max_active = self.started = self.cancelled = self.finished = 0
        self.cleaned = 0
        self.release = asyncio.Event()

    async def run(self, run_id: str, task_id: str, request: Any, ctx: Any,
                  budget: Any) -> WorkerResult:
        self.started += 1
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            await asyncio.sleep(0.08)  # simulate an async close after a disconnect
            self.cleaned += 1
            raise
        finally:
            self.active -= 1
        self.finished += 1
        return WorkerResult.model_validate({
            "run_id": run_id, "task_id": task_id, "worker": "rag", "status": "completed",
            "payload": payload("rag")})


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def serve(worker: Tracked, **limits: Any) -> tuple[Any, uvicorn.Server, Any, list[int]]:
    supervisor = Supervisor({"rag": worker, "database": FakeWorker("database")}, CATALOG,
                            BudgetLimits(deadline_seconds=30))
    app = create_app(lambda: supervisor, CREDENTIALS, AdmissionLimits(**limits),
                     monitors=set())
    gate = app.state.admission
    active_at_release: list[int] = []
    reserve = gate.reserve

    def tracking_reserve(subject: Any) -> Any:  # record Worker activity at each release
        ticket = reserve(subject)
        release = ticket.release

        def release_and_record() -> None:
            if ticket.state != "released":
                active_at_release.append(worker.active)
            release()
        ticket.release = release_and_record  # type: ignore[method-assign]
        return ticket
    gate.reserve = tracking_reserve  # type: ignore[method-assign]
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_level="warning", lifespan="off"))
    task = asyncio.create_task(server.serve())
    while not server.started:  # noqa: ASYNC110 - uvicorn exposes only a flag
        await asyncio.sleep(0.01)
    return gate, server, (task, port), active_at_release


async def send(port: int, path: str, subject: str = "alice"
               ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    body = json.dumps(BODY).encode()
    writer.write((f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                  f"Authorization: Bearer {TOKENS[subject]}\r\n"
                  f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
                  ).encode() + body)
    await writer.drain()
    return reader, writer


async def until(check: Any, limit: float = 3.0) -> None:
    deadline = asyncio.get_running_loop().time() + limit
    while not check():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not reached")
        await asyncio.sleep(0.01)


async def close(writer: asyncio.StreamWriter) -> None:
    writer.close()
    await writer.wait_closed()


def run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


def test_disconnect_while_running_cancels_the_worker_before_freeing_the_place() -> None:
    async def go() -> None:
        worker = Tracked()
        gate, server, (task, port), at_release = await serve(
            worker, max_inflight=1, max_queue=1, per_subject=1)
        baseline = None
        try:
            for path in ["/v1/chap12/analyze/stream", "/v1/chap12/analyze"] * 3:
                _, writer = await send(port, path)
                await until(lambda: worker.active == 1)
                await close(writer)
                await until(lambda: gate.inflight == 0 and gate.queued == 0)
                assert worker.active == 0
                await asyncio.sleep(0.05)
                if baseline is None:
                    baseline = len(asyncio.all_tasks())
                # no pending tasks pile up across rounds (Codex saw +1 Queue.get per round)
                assert len(asyncio.all_tasks()) <= baseline
            assert worker.cleaned == 6
            assert worker.cancelled == 6 and worker.finished == 0
            assert at_release == [0] * 6  # the place came back only after the Worker stopped
            assert worker.max_active == 1  # never two Workers at once with one slot
        finally:
            server.should_exit = True
            await task
    run(go())


def test_disconnect_while_queued_never_starts_the_worker() -> None:
    async def go() -> None:
        worker = Tracked()
        gate, server, (task, port), _ = await serve(
            worker, max_inflight=1, max_queue=2, per_subject=5)
        try:
            for path in ["/v1/chap12/analyze", "/v1/chap12/analyze/stream"]:
                first_reader, first = await send(port, "/v1/chap12/analyze")
                await until(lambda: worker.active == 1)
                _, waiting = await send(port, path, "bob")
                await until(lambda: gate.queued == 1)
                await close(waiting)
                await until(lambda: gate.queued == 0)
                started = worker.started
                worker.release.set()  # let the first request finish normally
                status = await first_reader.readline()
                assert b"200" in status
                await close(first)
                await until(lambda: gate.inflight == 0)
                await asyncio.sleep(0.1)
                assert worker.started == started  # the abandoned request never ran
                worker.release.clear()
            assert worker.max_active == 1 and worker.cancelled == 0
        finally:
            server.should_exit = True
            await task
    run(go())
