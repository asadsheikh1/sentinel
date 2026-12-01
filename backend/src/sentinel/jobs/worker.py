"""The worker loop: claim a job, run its handler with a heartbeat, record the outcome.

Idle workers sleep until a ``NOTIFY`` on the jobs channel or the poll interval,
whichever comes first, so a lost notification only delays work, never loses it.
Each pass also reaps jobs whose worker died.
"""

import asyncio
import contextlib
import os
import socket
import traceback
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from sentinel.db.engine import session_scope
from sentinel.jobs import queue
from sentinel.jobs.queue import ClaimedJob

log = structlog.get_logger("sentinel.jobs")

Handler = Callable[[ClaimedJob], Awaitable[None]]


class PermanentJobError(Exception):
    """Raised by a handler when retrying can't help (bad payload, deleted target)."""


@dataclass
class WorkerConfig:
    queues: list[str]
    poll_interval_s: float = 5.0
    heartbeat_s: float = 10.0
    stale_after_s: float = 120.0
    job_timeout_s: float = 900.0
    concurrency: int = 1
    worker_id: str = field(default_factory=lambda: f"{socket.gethostname()}:{os.getpid()}")


class Worker:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        handlers: dict[str, Handler],
        config: WorkerConfig,
    ) -> None:
        self.sessions = session_factory
        self.handlers = handlers
        self.config = config
        self._wake = asyncio.Event()

    def wake(self) -> None:
        self._wake.set()

    async def run_once(self, slot: int = 0) -> bool:
        """Claim and run one job. False if there was nothing to do."""
        worker = f"{self.config.worker_id}/{slot}"
        async with session_scope(self.sessions) as db:
            job = await queue.claim(db, self.config.queues, worker)
        if job is None:
            return False
        log.info("job_started", job=str(job.id), kind=job.kind, attempt=job.attempts)
        handler = self.handlers.get(job.kind)
        if handler is None:
            await self._finish(job, worker, PermanentJobError(f"no handler for kind {job.kind!r}"))
            return True
        beat = asyncio.create_task(self._heartbeat(job, worker))
        error: BaseException | None = None
        try:
            async with asyncio.timeout(self.config.job_timeout_s):
                await handler(job)
        except asyncio.CancelledError:
            beat.cancel()
            raise
        except TimeoutError:
            error = TimeoutError(f"job ran longer than {self.config.job_timeout_s:.0f} s")
        except Exception as exc:  # the handler's failure is the job's, not the worker's
            error = exc
        finally:
            beat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await beat
        await self._finish(job, worker, error)
        return True

    async def _finish(self, job: ClaimedJob, worker: str, error: BaseException | None) -> None:
        async with session_scope(self.sessions) as db:
            if error is None:
                await queue.complete(db, job.id, worker)
                log.info("job_succeeded", job=str(job.id), kind=job.kind)
                return
            message = "".join(traceback.format_exception_only(error)).strip()
            status = await queue.fail(
                db, job, worker, message, retryable=not isinstance(error, PermanentJobError)
            )
        log.warning("job_failed", job=str(job.id), kind=job.kind, status=status, error=message)

    async def _heartbeat(self, job: ClaimedJob, worker: str) -> None:
        while True:
            await asyncio.sleep(self.config.heartbeat_s)
            try:
                async with session_scope(self.sessions) as db:
                    held = await queue.heartbeat(db, job.id, worker)
            except Exception as exc:  # a missed beat is retried; the reaper is lenient
                log.warning("job_heartbeat_failed", job=str(job.id), error=type(exc).__name__)
                continue
            if not held:
                log.warning("job_lock_lost", job=str(job.id))
                return

    async def reap(self) -> int:
        async with session_scope(self.sessions) as db:
            n = await queue.reap_stale(db, timedelta(seconds=self.config.stale_after_s))
        if n:
            log.warning("jobs_reaped", count=n)
        return n

    async def _slot(self, slot: int, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                busy = await self.run_once(slot)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # e.g. the database is restarting: back off, keep going
                log.warning("worker_pass_failed", error=type(exc).__name__)
                busy = False
            if busy:
                continue
            self._wake.clear()
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(self.config.poll_interval_s):
                    await self._wake.wait()

    async def _reaper(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.reap()
            except Exception as exc:
                log.warning("job_reap_failed", error=type(exc).__name__)
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(self.config.stale_after_s / 2):
                    await stop.wait()

    async def run(self, stop: asyncio.Event, engine: AsyncEngine | None = None) -> None:
        """Until ``stop`` is set. With ``engine``, LISTEN for new jobs."""
        listener = asyncio.create_task(self._listen(engine, stop)) if engine else None
        tasks = [asyncio.create_task(self._slot(i, stop)) for i in range(self.config.concurrency)]
        tasks.append(asyncio.create_task(self._reaper(stop)))
        log.info("worker_started", worker=self.config.worker_id, queues=self.config.queues)
        try:
            await stop.wait()
        finally:
            self.wake()
            for task in tasks:
                task.cancel()
            if listener:
                listener.cancel()
            await asyncio.gather(*tasks, *([listener] if listener else []), return_exceptions=True)
            log.info("worker_stopped", worker=self.config.worker_id)

    async def _listen(self, engine: AsyncEngine, stop: asyncio.Event) -> None:
        """Hold one connection with LISTEN; reconnect after errors."""
        while not stop.is_set():
            try:
                async with engine.connect() as conn:
                    raw: Any = (await conn.get_raw_connection()).driver_connection
                    await raw.add_listener(queue.CHANNEL, self._on_notify)
                    try:
                        await stop.wait()
                    finally:
                        await raw.remove_listener(queue.CHANNEL, self._on_notify)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("job_listen_failed", error=type(exc).__name__)
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(self.config.poll_interval_s):
                        await stop.wait()

    def _on_notify(self, *args: object) -> None:
        payload = args[-1] if args else None
        if payload is None or payload in self.config.queues:
            self.wake()
