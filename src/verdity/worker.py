"""
Worker — background event processor for Verdity.

Consumes messages from the durable EventQueue and runs the Orchestrator
for each one. This is the entry point for production deployment.

Usage:
    python -m verdity.worker --queue redis://... --audit audit.db ...

Or programmatically:
    from verdity.worker import Worker
    async with Worker(queue, orchestrator) as w:
        await w.run_forever()
"""

from __future__ import annotations

import asyncio
import logging
import signal
import time
from contextlib import suppress
from typing import TYPE_CHECKING, Any, Self

from verdity.event_queue import EventQueue
from verdity.orchestrator import Orchestrator
from verdity.schemas import QueueEnvelope

if TYPE_CHECKING:  # TYPE_CHECKING
    from verdity.approval_queue import ApprovalQueueStore

logger = logging.getLogger(__name__)

# Backoff settings for transient errors
_INITIAL_BACKOFF = 1.0  # seconds
_MAX_BACKOFF = 60.0  # cap exponential backoff
_BACKOFF_FACTOR = 2.0  # double each retry


class Worker:
    """
    Background worker that dequeues events and runs the orchestrator.

    Handles graceful shutdown on SIGINT/SIGTERM, exponential backoff on
    transient errors, and per-repo ordering (one message at a time per repo).
    Also runs periodic SLA escalation checks for the approval queue.

    Per-repo ordering and backoff both work by *not consuming*: each cycle asks
    the queue for the oldest message whose repo is neither in flight nor
    backing off. A repo in backoff therefore never has messages pulled and put
    back (which used to burn their retry budget), and other repos keep moving.
    A failing message is nacked, so after ``max_retries`` it is dead-lettered.
    """

    def __init__(
        self,
        queue: EventQueue,
        orchestrator: Orchestrator,
        *,
        max_concurrent: int = 4,
        backoff_initial: float = _INITIAL_BACKOFF,
        backoff_max: float = _MAX_BACKOFF,
        backoff_factor: float = _BACKOFF_FACTOR,
        sla_check_interval: float = 3600.0,  # 1 hour
        approval_queue: ApprovalQueueStore | None = None,
    ) -> None:
        self._queue = queue
        self._orchestrator = orchestrator
        self._max_concurrent = max_concurrent
        self._backoff_initial = backoff_initial
        self._backoff_max = backoff_max
        self._backoff_factor = backoff_factor
        self._running = False
        self._tasks: set[asyncio.Task] = set()
        self._failures: dict[str, int] = {}  # repo_id → consecutive failures
        self._backoff_until: dict[str, float] = {}  # repo_id → monotonic expiry
        self._in_flight_repos: set[str] = set()
        self._sla_check_interval = sla_check_interval
        self._sla_task: asyncio.Task | None = None
        self._approval_queue = approval_queue

    async def run_forever(self) -> None:
        """Main loop: dequeue and process events until shutdown."""
        self._running = True
        logger.info("Worker started, draining queue…")

        # Start SLA escalation background task if approval queue is configured
        if self._approval_queue:
            self._sla_task = asyncio.create_task(
                self._sla_escalation_loop(),
                name="sla-escalation-loop",
            )

        while self._running:
            await self._drain_one()

    async def _sla_escalation_loop(self) -> None:
        """Periodically check for approval items past their SLA."""
        while self._running:
            try:
                await asyncio.sleep(self._sla_check_interval)
                if self._running and self._approval_queue:
                    escalated = await self._approval_queue.check_sla_escalations()
                    if escalated:
                        logger.info("SLA escalation: %d items escalated", len(escalated))
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("SLA escalation check failed")

    async def check_sla_escalations(self) -> list[dict[str, Any]]:
        """
        Manually trigger SLA escalation check.

        Returns:
            List of escalated items
        """
        if self._approval_queue:
            return await self._approval_queue.check_sla_escalations()
        return []

    def _next_backoff(self, repo_id: str) -> float:
        """Record one more failure for ``repo_id`` and return how long to wait.

        The first failure waits ``backoff_initial``; each further consecutive
        failure multiplies it by ``backoff_factor``, capped at ``backoff_max``.
        """
        failures = self._failures.get(repo_id, 0) + 1
        self._failures[repo_id] = failures
        delay = self._backoff_initial * self._backoff_factor ** (failures - 1)
        return min(delay, self._backoff_max)

    async def _drain_one(self) -> None:
        """Process a single queue cycle: wait for a slot, consume, dispatch."""
        # Limit concurrency before taking a message, so none sits claimed
        # while we wait for a free slot.
        while len(self._tasks) >= self._max_concurrent:
            done, _ = await asyncio.wait(
                self._tasks,
                return_when=asyncio.FIRST_COMPLETED,
            )
            self._tasks -= done
            for t in done:
                try:
                    t.result()
                except Exception as exc:
                    logger.error("Background task errored: %s", exc)

        now = time.monotonic()
        for repo, until in list(self._backoff_until.items()):
            if until <= now:
                del self._backoff_until[repo]

        envelope = await self._queue.consume(
            timeout_ms=500,
            exclude_repos=self._in_flight_repos | self._backoff_until.keys(),
        )
        if envelope is None:
            # Nothing eligible — sleep briefly to avoid busy-waiting
            await asyncio.sleep(0.1)
            return

        repo_id = f"{envelope.event.repo.owner}/{envelope.event.repo.name}"
        self._in_flight_repos.add(repo_id)
        task = asyncio.create_task(self._process_one(envelope))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _process_one(self, envelope: QueueEnvelope) -> None:
        """Process a single envelope with error handling and backoff."""
        msg_id = envelope.event.delivery_id
        repo_id = f"{envelope.event.repo.owner}/{envelope.event.repo.name}"
        try:
            run_id = await self._orchestrator.process_event(envelope)
            logger.info("Processed delivery %s → run %s", msg_id, run_id)
            self._failures.pop(repo_id, None)
            self._backoff_until.pop(repo_id, None)
            await self._queue.acknowledge(msg_id)
        except Exception as exc:
            logger.exception("Failed to process delivery %s", msg_id)
            delay = self._next_backoff(repo_id)
            self._backoff_until[repo_id] = time.monotonic() + delay
            # A real failure counts against the retry budget (dead-letters at max).
            await self._queue.nack(msg_id, error_msg=str(exc))
        finally:
            self._in_flight_repos.discard(repo_id)

    async def shutdown(self, signum: int | None = None, frame: Any = None) -> None:
        """Graceful shutdown: stop accepting new work, drain in-flight tasks."""
        logger.info("Shutdown signal received (%s), draining in-flight tasks…", signum)
        self._running = False
        # Cancel SLA escalation task
        if self._sla_task:
            self._sla_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._sla_task
        if self._tasks:
            logger.info("Waiting for %d in-flight tasks…", len(self._tasks))
            await asyncio.gather(*self._tasks, return_exceptions=True)
        logger.info("Worker shut down cleanly.")

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:  # type: ignore[override]
        await self.shutdown()


def _setup_logging(level: str = "INFO") -> None:
    """Configure root logging for the worker process."""
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%SZ",
    )


def parse_args(argv: list[str] | None = None) -> Any:
    """Parse CLI arguments. Separated from main() for testability."""
    import argparse

    parser = argparse.ArgumentParser(description="Verdity background worker")
    parser.add_argument(
        "--queue-dsn",
        default="sqlite:///verdity_queue.db",
        help="Queue backend DSN (sqlite:///path or redis://host)",
    )
    parser.add_argument(
        "--audit-path", default="verdity_audit.db", help="Path to audit SQLite database"
    )
    parser.add_argument(
        "--max-concurrent", type=int, default=4, help="Max parallel processing tasks"
    )
    parser.add_argument("--log-level", default="INFO", help="Logging level")
    return parser.parse_args(argv)


async def _run_worker(args: Any) -> None:
    """Initialize and run the worker loop. Exported for testability."""
    # Initialize queue and orchestrator
    from verdity.audit_store import AuditStore
    from verdity.semantic_index import SemanticIndex
    from verdity.token_economics import TokenEconomicsService

    db_path = (
        args.queue_dsn.split("///")[-1] if args.queue_dsn.startswith("sqlite:///") else ":memory:"
    )
    queue = EventQueue(db_path=db_path)
    await queue.connect()

    audit = AuditStore(db_path=args.audit_path)
    await audit.connect()

    te = TokenEconomicsService(db_path=args.audit_path)
    await te.connect()

    index = SemanticIndex(db_path=args.audit_path)
    await index.connect()

    # Initialize multi-model fallback for agent reliability
    from verdity.model_fallback import MultiModelFallback

    fallback = MultiModelFallback()

    orch = Orchestrator(
        queue=queue,
        semantic_index=index,
        token_economics=te,
        audit_store=audit,
    )

    # Register all specialist agents
    from verdity.agents import (
        CodeQualityAgent,
        DocumentationAgent,
        SecurityAgent,
        TestingAgent,
    )

    orch.register_specialist("security", SecurityAgent(fallback=fallback).run)
    orch.register_specialist("code_quality", CodeQualityAgent(fallback=fallback).run)
    orch.register_specialist("testing", TestingAgent(fallback=fallback).run)
    orch.register_specialist("documentation", DocumentationAgent(fallback=fallback).run)

    worker = Worker(
        queue=queue,
        orchestrator=orch,
        max_concurrent=args.max_concurrent,
    )

    # Register signal handlers. asyncio.add_signal_handler is only
    # supported on Unix; on Windows it raises NotImplementedError, so
    # we suppress the exception. Workers on Windows will fall back to
    # SIGINT/SIGTERM being delivered to the default Python handler
    # (which interrupts the run loop) — they still terminate, just
    # without the cooperative drain-and-shutdown path.
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError):
            loop.add_signal_handler(sig, lambda s=sig: asyncio.create_task(worker.shutdown(s)))

    await worker.run_forever()

    # Cleanup
    await queue.close()
    await audit.close()
    await te.close()
    await index.close()


def main(argv: list[str] | None = None) -> None:
    """CLI entry point for standalone worker deployment."""
    args = parse_args(argv)
    _setup_logging(args.log_level)
    asyncio.run(_run_worker(args))


def run_entrypoint(argv: list[str] | None = None) -> None:
    """Public entrypoint wrapping main; exported for testability."""
    main(argv)


if __name__ == "__main__":  # pragma: no cover - module entry point
    main()
