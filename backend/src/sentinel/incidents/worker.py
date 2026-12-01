"""``sentinel worker``: the process that runs queued jobs (investigations, for now).

It holds the telemetry clients for its lifetime, LISTENs for new jobs, and stops
cleanly on SIGTERM or SIGINT (the running job finishes or is re-queued by the
reaper after a crash).
"""

import asyncio
import contextlib
import signal
from datetime import timedelta

import structlog

from sentinel.config import Settings
from sentinel.db.engine import create_engine, create_session_factory, session_scope
from sentinel.evidence.collectors.base import Clients
from sentinel.incidents import investigation
from sentinel.jobs import queue
from sentinel.jobs.queue import ClaimedJob
from sentinel.jobs.worker import Worker, WorkerConfig
from sentinel.telemetry import JaegerClient, Limits, LokiClient, PrometheusClient

log = structlog.get_logger("sentinel.worker")


async def _prune_forever(worker: Worker, settings: Settings, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            async with session_scope(worker.sessions) as db:
                n = await queue.prune(db, timedelta(days=settings.jobs_retention_days))
            if n:
                log.info("jobs_pruned", count=n)
        except Exception as exc:
            log.warning("job_prune_failed", error=type(exc).__name__)
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(3600):
                await stop.wait()


async def serve(settings: Settings, stop: asyncio.Event) -> None:
    engine = create_engine(settings)
    sessions = create_session_factory(engine)
    limits = Limits(timeout_s=settings.telemetry_timeout_s)
    async with (
        PrometheusClient(settings.prometheus_url, limits) as prometheus,
        LokiClient(settings.loki_url, limits) as loki,
        JaegerClient(settings.jaeger_url, limits) as jaeger,
    ):
        clients = Clients(prometheus=prometheus, loki=loki, jaeger=jaeger)

        async def investigate(job: ClaimedJob) -> None:
            await investigation.handle(job, sessions=sessions, settings=settings, clients=clients)

        worker = Worker(
            sessions,
            {investigation.KIND: investigate},
            WorkerConfig(
                queues=[investigation.QUEUE],
                poll_interval_s=settings.worker_poll_interval_s,
                heartbeat_s=settings.worker_heartbeat_s,
                stale_after_s=settings.worker_stale_after_s,
                job_timeout_s=settings.worker_job_timeout_s,
                concurrency=settings.worker_concurrency,
            ),
        )
        pruner = asyncio.create_task(_prune_forever(worker, settings, stop))
        try:
            await worker.run(stop, engine)
        finally:
            pruner.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await pruner
            await engine.dispose()


def main(settings: Settings) -> int:
    async def run() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        await serve(settings, stop)

    asyncio.run(run())
    return 0
