"""Chap12 versioned API: POST /v1/chap12/analyze. The original api.main is untouched.

Work B adds, without changing the analyze contract:
  * admission control (api.chap12_admission): bounded concurrency and queue. Subject over its
    limit -> 429; service full or queue wait timeout -> 503; all with Retry-After and `reason`;
  * POST /v1/chap12/analyze/stream: the same request as Server-Sent Events (queued, admitted,
    each trace event as it happens, then the final result). Progress is streamed, not answer
    tokens: the Workers do not generate token streams;
  * GET /v1/chap12/stats: admission counters, for monitoring subjects only
    (CHAP12_MONITOR_SUBJECTS="tenant/subject,..."; everyone else 403).

Safety (2026-12-27): the default service checks each question before it runs, keeps documents that
carry instructions away from the model, checks model-written fields, limits tokens per subject
and pauses a subject that keeps being refused (429 `token_quota` / `security_cooldown`); see
agents/chap12/service.py and security.py. Events and alerts are part of /stats.

Cancellation (revised after Codex review of 925613e): each request runs as one job task that
owns its admission ticket. When the client goes away - plain POST or stream, queued or running -
the job is cancelled; the Supervisor then cancels its Workers and waits for them, and only after
that does the job give its place back. So a freed place never overlaps with old work still
running (for asyncio Workers; a thread or external model call stops at its own deadline).

Credentials are configured server-side in CHAP12_CREDENTIALS_JSON as
{"<sha256 of bearer token>": {"subject_id": ..., "tenant_id": ..., "allowed_workers": [...],
 "allowed_db_operations": [...], "allowed_product_ids": ["*"]}}. The body never grants rights.
"""

# No `from __future__ import annotations`: FastAPI must resolve the closure dependency.
import asyncio
import hashlib
import hmac
import json
import logging
import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.background import BackgroundTask

from agents.chap12.contracts import (
    CONTRACT_VERSION,
    AnalysisRequest,
    FinalResponse,
    TrustedContext,
)
from agents.chap12.security import Refused
from api.chap12_admission import AdmissionController, AdmissionLimits, Overloaded, QueueTimeout

LOGGER = logging.getLogger(__name__)
HEARTBEAT_SECONDS = 15.0


def sse(event: str, data: Any) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode()


def monitor_subjects(raw: str | None = None) -> set[tuple[str, str]]:
    text = raw if raw is not None else os.getenv("CHAP12_MONITOR_SUBJECTS", "")
    pairs = set()
    for item in text.split(","):
        if item.strip():
            tenant, _, subject = item.strip().partition("/")
            pairs.add((tenant, subject))
    return pairs


async def client_gone(request: Request) -> None:
    """Return when the ASGI server reports that the client disconnected. The body has already
    been read by FastAPI, so the next message is http.disconnect (sent by uvicorn when the
    connection drops, by test transports once the response is complete)."""
    while True:
        message = await request.receive()
        if message["type"] == "http.disconnect":
            return


def load_credentials(raw: str | None = None) -> dict[str, TrustedContext]:
    data: dict[str, Any] = json.loads(raw if raw is not None else
                                      os.getenv("CHAP12_CREDENTIALS_JSON", "{}"))
    return {key.lower(): TrustedContext.model_validate(value) for key, value in data.items()}


def create_app(supervisor_factory: Callable[[], Any] | None = None,
               credentials: dict[str, TrustedContext] | None = None,
               admission: AdmissionLimits | None = None,
               monitors: set[tuple[str, str]] | None = None) -> FastAPI:
    state: dict[str, Any] = {}

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # Build before the first request: loading the index and encoder blocks the event loop
        # and would not count against any request's deadline. A failure stops the server.
        config = getattr(supervisor(), "config", {})
        LOGGER.info("Chap12 ready, configuration %s", config.get("fingerprint", "unknown"))
        yield

    app = FastAPI(title="Chap12 Supervisor-Worker", version=CONTRACT_VERSION,
                  lifespan=lifespan)
    gate = AdmissionController(admission or AdmissionLimits.from_env())
    app.state.admission = gate

    @app.exception_handler(Overloaded)
    @app.exception_handler(QueueTimeout)
    @app.exception_handler(Refused)
    async def rejected(_: Request, exc: Overloaded | QueueTimeout | Refused) -> JSONResponse:
        return JSONResponse({"detail": str(exc), "reason": exc.reason},
                            status_code=exc.http_status,
                            headers={"Retry-After": str(exc.retry_after)})

    def supervisor() -> Any:
        if "supervisor" not in state:
            if supervisor_factory is None:
                from agents.chap12.factory import build_service
                state["supervisor"] = build_service()
            else:
                state["supervisor"] = supervisor_factory()
        return state["supervisor"]

    def monitor() -> Any:
        """The security monitor of the guarded service; None for a bare orchestrator (tests)."""
        return getattr(state.get("supervisor"), "monitor", None)

    def reserve(ctx: TrustedContext) -> Any:
        # Cooldown and token quota come first: they cost nothing and take no queue place.
        supervisor()
        security = monitor()
        if security is not None:
            security.admit(subject(ctx))
        return gate.reserve(subject(ctx))

    def context(authorization: Annotated[str | None, Header()] = None) -> TrustedContext:
        table = credentials if credentials is not None else load_credentials()
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(401, "missing bearer credential")
        digest = hashlib.sha256(authorization.removeprefix("Bearer ").encode()).hexdigest()
        for key, ctx in table.items():
            if hmac.compare_digest(key, digest):
                return ctx
        security = monitor()
        if security is not None:
            security.auth_failed()
        raise HTTPException(401, "unknown credential")

    @app.get("/healthz")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    def subject(ctx: TrustedContext) -> tuple[str, str]:
        return (ctx.tenant_id, ctx.subject_id)

    @app.post("/v1/chap12/analyze", response_model=FinalResponse)
    async def analyze(request: AnalysisRequest, http_request: Request,
                      ctx: Annotated[TrustedContext, Depends(context)]) -> Any:
        ticket = reserve(ctx)  # 429 / 503 at once if there is no place

        async def execute() -> FinalResponse:
            try:
                await ticket.acquire()
                result: FinalResponse = await supervisor().run(request, ctx)
                return result
            finally:
                ticket.release()  # after the Supervisor has stopped its Workers

        job = asyncio.create_task(execute())
        gone = asyncio.create_task(client_gone(http_request))
        try:
            await asyncio.wait({job, gone}, return_when=asyncio.FIRST_COMPLETED)
            if job.done():
                return job.result()  # QueueTimeout -> 503 via the handler
            # Client left while queued or running: stop the work; nobody reads the answer.
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
            return Response(status_code=499)
        finally:
            gone.cancel()
            if not job.done():
                job.cancel()  # this handler itself was cancelled; the job still cleans up

    @app.post("/v1/chap12/analyze/stream")
    async def analyze_stream(request: AnalysisRequest,
                             ctx: Annotated[TrustedContext, Depends(context)]
                             ) -> StreamingResponse:
        # A request with no place is refused before the stream starts (plain 429 / 503).
        ticket = reserve(ctx)
        must_wait = gate.inflight >= gate.limits.max_inflight
        outbox: asyncio.Queue[tuple[str, Any] | None] = asyncio.Queue()

        async def execute() -> None:
            try:
                try:
                    wait = await ticket.acquire()
                except QueueTimeout as exc:
                    outbox.put_nowait(("error", {"status": 503, "reason": exc.reason,
                                                 "retry_after": exc.retry_after}))
                    return
                outbox.put_nowait(("admitted", {"queue_wait_ms": round(wait * 1000, 1)}))
                result = await supervisor().run(
                    request, ctx,
                    on_event=lambda ev: outbox.put_nowait(("trace", ev.model_dump(mode="json"))))
                outbox.put_nowait(("result", result.model_dump(mode="json")))
            except Refused as exc:  # over quota or cooling down since it was queued
                outbox.put_nowait(("error", {"status": 429, "reason": exc.reason,
                                             "retry_after": exc.retry_after}))
            except Exception as exc:  # noqa: BLE001 - reported in the stream
                LOGGER.exception("Streamed request failed")
                outbox.put_nowait(("error", {"status": 500, "reason": "internal",
                                             "detail": type(exc).__name__}))
            finally:
                ticket.release()  # after the Supervisor has stopped its Workers
                outbox.put_nowait(None)

        job = asyncio.create_task(execute())

        async def stop_job() -> None:
            # Both the generator and the response background hook may run. Cancel only
            # once, on the event loop that owns the task, even if cleanup is still pending.
            if not job.done() and not job.cancelling():
                job.cancel()

        async def events() -> AsyncIterator[bytes]:
            try:
                if must_wait:
                    yield sse("queued", {})
                while True:
                    try:
                        item = await asyncio.wait_for(outbox.get(), timeout=HEARTBEAT_SECONDS)
                    except TimeoutError:
                        yield b": keep-alive\n\n"
                        continue
                    if item is None:
                        return
                    yield sse(*item)
            finally:
                await stop_job()

        # Also cancel if the body never started (client left at once). cancel() is harmless
        # on a finished job.
        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache",
                                          "X-Accel-Buffering": "no"},
                                 background=BackgroundTask(stop_job))

    allowed_monitors = monitors if monitors is not None else monitor_subjects()

    @app.get("/v1/chap12/stats")
    async def stats(ctx: Annotated[TrustedContext, Depends(context)]) -> JSONResponse:
        # Global, live load is operational data: only for monitoring subjects.
        if subject(ctx) not in allowed_monitors:
            raise HTTPException(403, "monitoring permission required")
        config = getattr(state.get("supervisor"), "config", {})
        security = monitor()
        extra = {} if security is None else {"security": security.stats()}
        return JSONResponse(gate.stats() | {"config": config} | extra,
                            headers={"Cache-Control": "no-store"})

    return app


app = create_app()
