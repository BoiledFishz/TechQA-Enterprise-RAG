"""Work B: admission control (bounded concurrency + queue), unit level."""

from __future__ import annotations

import asyncio

import pytest

from api.chap12_admission import AdmissionController, AdmissionLimits, Overloaded, QueueTimeout


def gate(**kw: float) -> AdmissionController:
    return AdmissionController(AdmissionLimits(**kw))  # type: ignore[arg-type]


async def hold(g: AdmissionController, subject: str, started: asyncio.Event,
               release: asyncio.Event) -> float:
    async with g.slot(subject) as wait:
        started.set()
        await release.wait()
        return wait


def test_concurrency_is_bounded_and_waiters_run_in_order() -> None:
    async def go() -> list[str]:
        g = gate(max_inflight=1, max_queue=3, queue_timeout=5, per_subject=5)
        order: list[str] = []

        async def job(name: str) -> None:
            async with g.slot(name):
                assert g.inflight == 1
                order.append(name)
                await asyncio.sleep(0.01)
        await asyncio.gather(*(job(n) for n in "abcd"))
        assert (g.inflight, g.queued) == (0, 0)
        assert g.counts["admitted"] == g.counts["finished"] == 4
        return order
    assert asyncio.run(go()) == list("abcd")


def test_full_queue_rejects_at_once() -> None:
    async def go() -> None:
        g = gate(max_inflight=1, max_queue=1, queue_timeout=5, per_subject=5)
        started, release = asyncio.Event(), asyncio.Event()
        first = asyncio.create_task(hold(g, "a", started, release))
        await started.wait()
        second = asyncio.create_task(hold(g, "b", asyncio.Event(), release))
        await asyncio.sleep(0)
        assert g.queued == 1
        with pytest.raises(Overloaded) as err:
            async with g.slot("c"):
                pass
        assert err.value.reason == "queue_full" and err.value.http_status == 503
        assert err.value.retry_after >= 1
        release.set()
        await asyncio.gather(first, second)
        assert g.counts["rejected_queue_full"] == 1 and (g.inflight, g.queued) == (0, 0)
    asyncio.run(go())


def test_one_subject_cannot_take_every_place() -> None:
    async def go() -> None:
        g = gate(max_inflight=1, max_queue=10, queue_timeout=5, per_subject=2)
        started, release = asyncio.Event(), asyncio.Event()
        tasks = [asyncio.create_task(hold(g, "greedy", started, release)) for _ in range(2)]
        await started.wait()
        with pytest.raises(Overloaded, match="subject_limit"):
            async with g.slot("greedy"):
                pass
        other = asyncio.create_task(hold(g, "polite", asyncio.Event(), release))
        await asyncio.sleep(0)
        assert g.queued == 2  # the other subject still gets a place
        release.set()
        await asyncio.gather(*tasks, other)
    asyncio.run(go())


def test_queue_timeout_releases_the_place() -> None:
    async def go() -> None:
        g = gate(max_inflight=1, max_queue=2, queue_timeout=0.05, per_subject=5)
        started, release = asyncio.Event(), asyncio.Event()
        first = asyncio.create_task(hold(g, "a", started, release))
        await started.wait()
        with pytest.raises(QueueTimeout):
            async with g.slot("b"):
                pass
        assert g.queued == 0 and g.counts["queue_timeouts"] == 1
        release.set()
        await first
    asyncio.run(go())


def test_slot_is_released_on_error_and_on_cancellation() -> None:
    async def go() -> None:
        g = gate(max_inflight=1, max_queue=2, queue_timeout=5, per_subject=5)
        with pytest.raises(RuntimeError):
            async with g.slot("a"):
                raise RuntimeError("worker crashed")
        assert (g.inflight, g.queued) == (0, 0)
        started, release = asyncio.Event(), asyncio.Event()
        first = asyncio.create_task(hold(g, "a", started, release))
        await started.wait()
        waiting = asyncio.create_task(hold(g, "b", asyncio.Event(), release))
        await asyncio.sleep(0)
        waiting.cancel()  # client gone while queued
        await asyncio.gather(waiting, return_exceptions=True)
        assert g.queued == 0
        first.cancel()  # client gone while running
        await asyncio.gather(first, return_exceptions=True)
        assert (g.inflight, g.queued) == (0, 0)
        async with g.slot("c"):  # the slot really is free again
            pass
    asyncio.run(go())


def test_ticket_release_is_idempotent() -> None:
    async def go() -> None:
        g = gate(max_inflight=1, max_queue=1, queue_timeout=5, per_subject=1)
        ticket = g.reserve("a")
        ticket.release()
        ticket.release()
        assert (g.inflight, g.queued) == (0, 0)
        held = g.reserve("a")
        await held.acquire()
        held.release()
        held.release()
        assert g.inflight == 0 and not g._slots.locked()
        assert g.stats()["counts"]["finished"] == 1  # type: ignore[index]
    asyncio.run(go())


def test_limits_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHAP12_MAX_INFLIGHT", "3")
    monkeypatch.setenv("CHAP12_MAX_QUEUE", "0")
    limits = AdmissionLimits.from_env()
    assert (limits.max_inflight, limits.max_queue) == (3, 0)
    with pytest.raises(ValueError):
        AdmissionController(AdmissionLimits(max_inflight=0))


def test_reservations_count_against_total_capacity_once() -> None:
    """Codex P2: with 2 slots and no queue, two reservations that have not acquired yet must
    both fit; the third is refused."""
    async def go() -> None:
        g = gate(max_inflight=2, max_queue=0, queue_timeout=5, per_subject=5)
        a, b = g.reserve(("t", "a")), g.reserve(("t", "b"))
        with pytest.raises(Overloaded, match="queue_full"):
            g.reserve(("t", "c"))
        await asyncio.gather(a.acquire(), b.acquire())
        assert g.inflight == 2
        a.release()
        b.release()
        assert (g.inflight, g.queued) == (0, 0)
    asyncio.run(go())


def test_subjects_are_keyed_by_tenant() -> None:
    g = gate(max_inflight=1, max_queue=5, queue_timeout=5, per_subject=1)
    first = g.reserve(("tenant-1", "ops"))
    second = g.reserve(("tenant-2", "ops"))  # same subject id, other tenant: separate limit
    with pytest.raises(Overloaded, match="subject_limit") as err:
        g.reserve(("tenant-1", "ops"))
    assert err.value.http_status == 429
    first.release()
    second.release()
