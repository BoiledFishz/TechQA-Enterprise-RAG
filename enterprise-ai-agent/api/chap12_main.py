"""Chap12 versioned API: POST /v1/chap12/analyze. The original api.main is untouched.

Work B adds, without changing the analyze contract:
  * admission control (api.chap12_admission): bounded concurrency and queue; overload -> 429,
    queue wait timeout -> 503, both with Retry-After;
  * POST /v1/chap12/analyze/stream: the same request as Server-Sent Events (queued, admitted,
    each trace event as it happens, then the final result). Progress is streamed, not answer
    tokens: the Workers do not generate token streams;
  * GET /v1/chap12/stats: admission counters (authenticated; no subject data).

Credentials are configured server-side in CHAP12_CREDENTIALS_JSON as
{"<sha256 of bearer token>": {"subject_id": ..., "tenant_id": ..., "allowed_workers": [...],
 "allowed_db_operations": [...], "allowed_product_ids": ["*"]}}. The body never grants rights.
"""

# No `from __future__ import annotations`: FastAPI must resolve the closure dependency.
import asyncio
import hashlib
import hmac
import json
import os
from collections.abc import AsyncIterator, Callable
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.background import BackgroundTask

from agents.chap12.contracts import AnalysisRequest, FinalResponse, TraceEvent, TrustedContext
from api.chap12_admission import AdmissionController, AdmissionLimits, Overloaded, QueueTimeout

HEARTBEAT_SECONDS = 15.0


def sse(event: str, data: Any) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode()


def load_credentials(raw: str | None = None) -> dict[str, TrustedContext]:
    data: dict[str, Any] = json.loads(raw if raw is not None else
                                      os.getenv("CHAP12_CREDENTIALS_JSON", "{}"))
    return {key.lower(): TrustedContext.model_validate(value) for key, value in data.items()}


def create_app(supervisor_factory: Callable[[], Any] | None = None,
               credentials: dict[str, TrustedContext] | None = None,
               admission: AdmissionLimits | None = None) -> FastAPI:
    app = FastAPI(title="Chap12 Supervisor-Worker", version="chap12-v1")
    state: dict[str, Any] = {}
    gate = AdmissionController(admission or AdmissionLimits.from_env())
    app.state.admission = gate

    @app.exception_handler(Overloaded)
    async def overloaded(_: Request, exc: Overloaded) -> JSONResponse:
        return JSONResponse({"detail": exc.reason}, status_code=429,
                            headers={"Retry-After": str(exc.retry_after)})

    @app.exception_handler(QueueTimeout)
    async def queue_timeout(_: Request, exc: QueueTimeout) -> JSONResponse:
        return JSONResponse({"detail": "queue wait timeout"}, status_code=503,
                            headers={"Retry-After": str(exc.retry_after)})

    def supervisor() -> Any:
        if "supervisor" not in state:
            if supervisor_factory is None:
                from agents.chap12.factory import build_supervisor
                state["supervisor"] = build_supervisor()
            else:
                state["supervisor"] = supervisor_factory()
        return state["supervisor"]

    def context(authorization: Annotated[str | None, Header()] = None) -> TrustedContext:
        table = credentials if credentials is not None else load_credentials()
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(401, "missing bearer credential")
        digest = hashlib.sha256(authorization.removeprefix("Bearer ").encode()).hexdigest()
        for key, ctx in table.items():
            if hmac.compare_digest(key, digest):
                return ctx
        raise HTTPException(401, "unknown credential")

    @app.get("/healthz")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/chap12/analyze", response_model=FinalResponse)
    async def analyze(request: AnalysisRequest,
                      ctx: Annotated[TrustedContext, Depends(context)]) -> FinalResponse:
        async with gate.slot(ctx.subject_id):
            result: FinalResponse = await supervisor().run(request, ctx)
        return result

    @app.post("/v1/chap12/analyze/stream")
    async def analyze_stream(request: AnalysisRequest,
                             ctx: Annotated[TrustedContext, Depends(context)]
                             ) -> StreamingResponse:
        # Overload is decided before the stream starts, so it is still a plain HTTP 429.
        ticket = gate.reserve(ctx.subject_id)

        async def events() -> AsyncIterator[bytes]:
            queue: asyncio.Queue[TraceEvent] = asyncio.Queue()
            run: asyncio.Task[Any] | None = None
            try:
                if gate.inflight >= gate.limits.max_inflight:
                    yield sse("queued", {"queued": gate.queued, "inflight": gate.inflight})
                try:
                    wait = await ticket.acquire()
                except QueueTimeout:
                    yield sse("error", {"status": 503, "detail": "queue wait timeout"})
                    return
                yield sse("admitted", {"queue_wait_ms": round(wait * 1000, 1)})
                run = asyncio.create_task(
                    supervisor().run(request, ctx, on_event=queue.put_nowait))
                while True:
                    getter = asyncio.ensure_future(queue.get())
                    done, _ = await asyncio.wait({getter, run}, timeout=HEARTBEAT_SECONDS,
                                                 return_when=asyncio.FIRST_COMPLETED)
                    if getter in done:
                        yield sse("trace", getter.result().model_dump(mode="json"))
                        continue
                    getter.cancel()
                    if run in done:
                        while not queue.empty():
                            yield sse("trace", queue.get_nowait().model_dump(mode="json"))
                        error = run.exception()
                        if error is not None:
                            yield sse("error", {"status": 500, "detail": type(error).__name__})
                        else:
                            yield sse("result", run.result().model_dump(mode="json"))
                        return
                    yield b": keep-alive\n\n"
            finally:
                # Finished, failed, or client gone: stop the work and give the place back.
                # Release before awaiting anything: a second cancellation while awaiting in
                # this block would otherwise skip the release and leak the slot.
                if run is not None and not run.done():
                    run.cancel()
                ticket.release()
                if run is not None:
                    await asyncio.gather(run, return_exceptions=True)

        # The background release also covers a client that leaves before the body starts
        # (then the generator never runs); release() is idempotent.
        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache",
                                          "X-Accel-Buffering": "no"},
                                 background=BackgroundTask(ticket.release))

    @app.get("/v1/chap12/stats")
    async def stats(_: Annotated[TrustedContext, Depends(context)]) -> dict[str, object]:
        return gate.stats()

    return app


app = create_app()
