"""SG-11 — backoff that doesn't burn retries, and real per-repo ordering.

These run the Worker against a real (in-memory) EventQueue, so they test the
behaviour the docstring promises rather than mock call shapes.
"""

from __future__ import annotations

import asyncio
import time

import pytest
import pytest_asyncio

from verdity.event_queue import EventQueue
from verdity.schemas import QueueEnvelope, RepoRef, TriggerType, VerdityEvent
from verdity.worker import Worker


def _env(delivery_id: str, repo: str) -> QueueEnvelope:
    owner, name = repo.split("/")
    return QueueEnvelope(
        event=VerdityEvent(
            delivery_id=delivery_id,
            trigger_type=TriggerType.PR_SYNCHRONIZE,
            repo=RepoRef(owner=owner, name=name, id=1),
        )
    )


class FakeOrchestrator:
    """Records processing order and per-repo overlap; fails on demand."""

    def __init__(self, fail: dict[str, int] | None = None, delay: float = 0.0) -> None:
        self.fail = dict(fail or {})  # delivery_id → remaining failures (-1 = always)
        self.delay = delay
        self.order: list[str] = []
        self.active: dict[str, int] = {}
        self.max_active_per_repo = 0
        self.max_active_total = 0
        self.attempts: dict[str, int] = {}

    async def process_event(self, envelope: QueueEnvelope) -> str:
        did = envelope.event.delivery_id
        repo = f"{envelope.event.repo.owner}/{envelope.event.repo.name}"
        self.attempts[did] = self.attempts.get(did, 0) + 1
        self.active[repo] = self.active.get(repo, 0) + 1
        self.max_active_per_repo = max(self.max_active_per_repo, self.active[repo])
        self.max_active_total = max(self.max_active_total, sum(self.active.values()))
        try:
            await asyncio.sleep(self.delay)
            left = self.fail.get(did, 0)
            if left:
                self.fail[did] = left - 1 if left > 0 else -1
                raise RuntimeError(f"boom {did}")
            self.order.append(did)
            return did
        finally:
            self.active[repo] -= 1


@pytest_asyncio.fixture
async def queue():
    q = EventQueue()
    await q.connect()
    yield q
    await q.close()


async def _drive(worker: Worker, until, timeout: float = 5.0) -> None:
    """Run drain cycles until ``until()`` is true (or fail on timeout)."""
    worker._running = True
    deadline = time.monotonic() + timeout
    while not until():
        assert time.monotonic() < deadline, "worker did not reach the expected state"
        await worker._drain_one()
        await asyncio.sleep(0)
    if worker._tasks:
        await asyncio.gather(*worker._tasks, return_exceptions=True)


async def _rows(queue: EventQueue) -> dict[str, dict]:
    return {r["message_id"]: r for r in await queue.get_events()}


# ── 1. Backoff never burns a healthy message's retry budget ──────────


@pytest.mark.asyncio
async def test_backoff_does_not_burn_retries_of_other_messages(queue):
    await queue.publish(_env("a1", "acme/api"))
    await queue.publish(_env("a2", "acme/api"))
    orch = FakeOrchestrator(fail={"a1": 1})
    worker = Worker(queue, orch, backoff_initial=60.0)

    # a1 fails → repo in backoff for 60s; keep polling well past old 3-poll limit.
    await _drive(worker, lambda: orch.attempts.get("a1") == 1)
    for _ in range(10):
        await worker._drain_one()

    rows = await _rows(queue)
    assert rows["a2"]["retry_count"] == 0
    assert rows["a2"]["state"] == "pending"
    assert rows["a1"]["retry_count"] == 1
    assert "a2" not in orch.attempts  # not even picked up during backoff


# ── 2. One message at a time per repo, in publish order ──────────────


@pytest.mark.asyncio
async def test_same_repo_never_runs_concurrently_and_keeps_order(queue):
    for i in range(4):
        await queue.publish(_env(f"m{i}", "acme/api"))
    orch = FakeOrchestrator(delay=0.02)
    worker = Worker(queue, orch, max_concurrent=4)

    await _drive(worker, lambda: len(orch.order) == 4)

    assert orch.max_active_per_repo == 1
    assert orch.order == ["m0", "m1", "m2", "m3"]


@pytest.mark.asyncio
async def test_different_repos_still_run_in_parallel(queue):
    for repo in ("a/one", "b/two", "c/three"):
        await queue.publish(_env(repo, repo))
    # Long enough that all three start before the first finishes, even when
    # each consume() is slowed by a loaded CI runner.
    orch = FakeOrchestrator(delay=0.5)
    worker = Worker(queue, orch, max_concurrent=4)

    await _drive(worker, lambda: len(orch.order) == 3)

    assert orch.max_active_total == 3


# ── 3. Other repos make progress while one is backing off ────────────


@pytest.mark.asyncio
async def test_other_repo_processed_while_one_backs_off(queue):
    await queue.publish(_env("a1", "acme/api"))
    await queue.publish(_env("b1", "acme/web"))
    orch = FakeOrchestrator(fail={"a1": -1})
    worker = Worker(queue, orch, backoff_initial=60.0)

    await _drive(worker, lambda: "b1" in orch.order)

    assert orch.attempts["a1"] == 1  # not retried while backing off


# ── 4. Backoff curve: first wait is backoff_initial, then grows, capped ─


@pytest.mark.asyncio
async def test_backoff_curve(queue):
    worker = Worker(
        queue, FakeOrchestrator(), backoff_initial=1.0, backoff_factor=2.0, backoff_max=5.0
    )
    delays = [worker._next_backoff("r/x") for _ in range(5)]
    assert delays == [1.0, 2.0, 4.0, 5.0, 5.0]


@pytest.mark.asyncio
async def test_first_failure_waits_backoff_initial(queue):
    await queue.publish(_env("a1", "acme/api"))
    worker = Worker(queue, FakeOrchestrator(fail={"a1": 1}), backoff_initial=30.0)

    before = time.monotonic()
    await _drive(worker, lambda: "acme/api" in worker._backoff_until)

    wait = worker._backoff_until["acme/api"] - before
    assert 29.0 < wait <= 30.5


@pytest.mark.asyncio
async def test_success_resets_backoff_and_expired_entries_are_pruned(queue):
    await queue.publish(_env("a1", "acme/api"))
    orch = FakeOrchestrator(fail={"a1": 1})
    worker = Worker(queue, orch, backoff_initial=0.01)

    await _drive(worker, lambda: "a1" in orch.order)  # fail, wait 10ms, succeed

    assert worker._failures == {}
    await asyncio.sleep(0.02)
    await worker._drain_one()
    assert worker._backoff_until == {}


# ── 5. A message that always fails still dead-letters ────────────────


@pytest.mark.asyncio
async def test_poison_message_dead_letters_after_max_retries(queue):
    await queue.publish(_env("poison", "acme/api"))
    orch = FakeOrchestrator(fail={"poison": -1})
    worker = Worker(queue, orch, backoff_initial=0.001, backoff_max=0.002)

    deadline = time.monotonic() + 3
    worker._running = True
    while (await queue.count_by_state())["dead"] == 0:
        assert time.monotonic() < deadline, f"never dead-lettered: {orch.attempts}"
        await worker._drain_one()
        if worker._tasks:
            await asyncio.gather(*worker._tasks, return_exceptions=True)

    assert orch.attempts["poison"] == 3


# ── Queue support ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_consume_excludes_repos(queue):
    await queue.publish(_env("a1", "acme/api"))
    await queue.publish(_env("b1", "acme/web"))

    got = await queue.consume(exclude_repos={"acme/api"})

    assert got.event.delivery_id == "b1"
    assert await queue.consume(exclude_repos={"acme/api"}) is None


@pytest.mark.asyncio
async def test_same_second_messages_come_back_in_publish_order(queue):
    for i in range(5):
        await queue.publish(_env(f"m{i}", "acme/api"))

    got = []
    while (env := await queue.consume()) is not None:
        got.append(env.event.delivery_id)

    assert got == ["m0", "m1", "m2", "m3", "m4"]
