"""Work B: admission control for the Chap12 API (bounded concurrency + bounded queue).

On this project's hardware one request at a time already saturates the GPU (qwen2.5:14b runs ~60%
on CPU on a 6 GB card), so letting every request in only makes all of them slower until they hit
the 150 s budget deadline. The controller admits at most `max_inflight` requests, lets at most
`max_queue` wait, and turns everything else away at once:

  * subject already at its limit  -> Overloaded("subject_limit")  -> HTTP 429 (the caller sends
                                     too much; RFC 6585)
  * service full (all slots and queue places taken)
                                  -> Overloaded("queue_full")     -> HTTP 503 (temporary overload
                                     of the service as a whole; RFC 9110)
  * waited `queue_timeout` s      -> QueueTimeout ("queue_timeout") -> HTTP 503
All carry Retry-After and a stable `reason` field. Subjects are keyed by (tenant, subject).

The place is released however the request ends; callers release only after the work they
started has stopped (see api.chap12_main). Counters feed /v1/chap12/stats (monitoring only).
Single event loop only (one uvicorn worker process), which is how this service is run.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections import Counter, deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass


class Overloaded(Exception):
    def __init__(self, reason: str, retry_after: int) -> None:
        super().__init__(reason)
        self.reason, self.retry_after = reason, retry_after
        self.http_status = 429 if reason == "subject_limit" else 503


class QueueTimeout(Exception):
    reason = "queue_timeout"
    http_status = 503

    def __init__(self, retry_after: int) -> None:
        super().__init__("queue wait timeout")
        self.retry_after = retry_after


@dataclass(frozen=True)
class AdmissionLimits:
    max_inflight: int = 1
    max_queue: int = 4
    queue_timeout: float = 30.0
    per_subject: int = 2  # in flight + queued, per subject

    @classmethod
    def from_env(cls) -> AdmissionLimits:
        return cls(max_inflight=int(os.getenv("CHAP12_MAX_INFLIGHT", "1")),
                   max_queue=int(os.getenv("CHAP12_MAX_QUEUE", "4")),
                   queue_timeout=float(os.getenv("CHAP12_QUEUE_TIMEOUT_SECONDS", "30")),
                   per_subject=int(os.getenv("CHAP12_MAX_PER_SUBJECT", "2")))


class AdmissionController:
    def __init__(self, limits: AdmissionLimits | None = None) -> None:
        self.limits = limits or AdmissionLimits()
        if self.limits.max_inflight < 1 or self.limits.max_queue < 0:
            raise ValueError("max_inflight >= 1 and max_queue >= 0 required")
        self._slots = asyncio.Semaphore(self.limits.max_inflight)
        self.inflight = 0
        self.queued = 0
        self._per_subject: Counter[tuple[str, str]] = Counter()
        self.counts: Counter[str] = Counter()
        self._waits: deque[float] = deque(maxlen=1000)  # recent queue waits, seconds

    def retry_after(self) -> int:
        """A rough hint: one queue-timeout's worth of time, at least 1 s."""
        return max(1, round(self.limits.queue_timeout))

    def reserve(self, subject: tuple[str, str]) -> Ticket:
        """Decide at once whether the request may wait for a slot (raises Overloaded if not).
        `subject` is (tenant_id, subject_id). Capacity is checked on total occupancy, so
        reservations that have not acquired yet never count against free slots twice."""
        limits = self.limits
        if self._per_subject[subject] >= limits.per_subject:
            self.counts["rejected_subject"] += 1
            raise Overloaded("subject_limit", self.retry_after())
        if self.inflight + self.queued >= limits.max_inflight + limits.max_queue:
            self.counts["rejected_queue_full"] += 1
            raise Overloaded("queue_full", self.retry_after())
        self._per_subject[subject] += 1
        self.queued += 1
        return Ticket(self, subject)

    @asynccontextmanager
    async def slot(self, subject: tuple[str, str]) -> AsyncIterator[float]:
        """Reserve, wait for a slot and hold it for the block; yields the queue wait (s)."""
        ticket = self.reserve(subject)
        try:
            yield await ticket.acquire()
        finally:
            ticket.release()

    def stats(self) -> dict[str, object]:
        waits = sorted(self._waits)
        p95 = waits[max(0, int(0.95 * len(waits)) - 1)] if waits else None
        return {"limits": {"max_inflight": self.limits.max_inflight,
                           "max_queue": self.limits.max_queue,
                           "queue_timeout_seconds": self.limits.queue_timeout,
                           "per_subject": self.limits.per_subject},
                "inflight": self.inflight, "queued": self.queued,
                "counts": {k: self.counts.get(k, 0) for k in (
                    "admitted", "finished", "rejected_queue_full", "rejected_subject",
                    "queue_timeouts")},
                "queue_wait_seconds_p95_recent": None if p95 is None else round(p95, 3)}


class Ticket:
    """One reserved place: queued -> (acquire) in flight -> (release) gone. release() is
    idempotent and correct in every state, so callers can always call it in `finally`."""

    def __init__(self, gate: AdmissionController, subject: tuple[str, str]) -> None:
        self.gate, self.subject = gate, subject
        self.state = "queued"
        self.started = time.monotonic()

    async def acquire(self) -> float:
        gate = self.gate
        try:
            await asyncio.wait_for(gate._slots.acquire(), timeout=gate.limits.queue_timeout)
        except TimeoutError:
            gate.counts["queue_timeouts"] += 1
            self.release()
            raise QueueTimeout(gate.retry_after()) from None
        except BaseException:
            self.release()  # cancelled while waiting (client gone)
            raise
        wait = time.monotonic() - self.started
        gate._waits.append(wait)
        gate.queued -= 1
        gate.inflight += 1
        gate.counts["admitted"] += 1
        self.state = "inflight"
        return wait

    def release(self) -> None:
        gate = self.gate
        if self.state == "released":
            return
        if self.state == "queued":
            gate.queued -= 1
        else:
            gate.inflight -= 1
            gate._slots.release()
            gate.counts["finished"] += 1
        self.state = "released"
        gate._per_subject[self.subject] -= 1
        if gate._per_subject[self.subject] <= 0:
            del gate._per_subject[self.subject]
