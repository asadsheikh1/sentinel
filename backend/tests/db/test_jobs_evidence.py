"""The job queue, the worker, and an investigation end to end (real Postgres).

Queue tests use their own queue name, so jobs other tests leave behind (every new
incident queues an investigation) are never claimed here.
"""

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from sentinel.config import Settings
from sentinel.db.engine import create_session_factory, session_scope
from sentinel.db.models import (
    Deployment,
    Entity,
    EntityType,
    ErrorGroup,
    Event,
    EventType,
    Evidence,
    Incident,
    IncidentEntity,
    IncidentEvent,
    IncidentStatus,
    Investigation,
    InvestigationStep,
    Job,
    Severity,
    UserRole,
)
from sentinel.incidents import investigation
from sentinel.jobs import queue
from sentinel.jobs.queue import ClaimedJob
from sentinel.jobs.worker import PermanentJobError, Worker, WorkerConfig

from ..fake_stores import FakeSpan, FakeStores, matrix, otlp, stream
from .authkit import app_with, client_for, login, make_settings, seed_user
from .conftest import Pg

pytestmark = pytest.mark.db


@pytest.fixture
def settings(migrated: Pg) -> Settings:
    return make_settings(migrated.url("sentinel_app"), investigation_delay_s=0)


def run(
    settings: Settings,
    fn: Callable[[async_sessionmaker[AsyncSession], AsyncEngine], Awaitable[Any]],
) -> Any:
    async def go() -> Any:
        engine = create_async_engine(settings.database_url.get_secret_value(), poolclass=NullPool)
        try:
            return await fn(create_session_factory(engine), engine)
        finally:
            await engine.dispose()

    return asyncio.run(go())


def qname() -> str:
    return f"test-{uuid.uuid4().hex[:8]}"


async def _enqueue(
    sessions: async_sessionmaker[AsyncSession], q: str, n: int, **kw: Any
) -> list[uuid.UUID]:
    ids = []
    async with session_scope(sessions) as db:
        for i in range(n):
            job_id = await queue.enqueue(db, q, "noop", {"i": i}, **kw)
            assert job_id is not None
            ids.append(job_id)
    return ids


async def _db_now(sessions: async_sessionmaker[AsyncSession]) -> datetime:
    async with sessions() as db:
        now: datetime = (await db.execute(select(func.now()))).scalar_one()
    return now


async def _job(sessions: async_sessionmaker[AsyncSession], job_id: uuid.UUID) -> Job:
    async with sessions() as db:
        job = await db.get(Job, job_id)
        assert job is not None
        return job


# ------------------------------------------------------------------ the queue


def test_claim_order_dedupe_and_due_time(settings: Settings) -> None:
    q = qname()

    async def go(sessions: async_sessionmaker[AsyncSession], _: AsyncEngine) -> None:
        async with session_scope(sessions) as db:
            low = await queue.enqueue(db, q, "noop", {}, priority=0)
            high = await queue.enqueue(db, q, "noop", {}, priority=5)
            later = await queue.enqueue(
                db, q, "noop", {}, run_after=datetime.now(UTC) + timedelta(hours=1)
            )
            first = await queue.enqueue(db, q, "noop", {}, dedupe_key=f"{q}:x")
            again = await queue.enqueue(db, q, "noop", {}, dedupe_key=f"{q}:x")
        assert later is not None
        assert first is not None
        assert again is None  # de-duplicated
        claimed = []
        for _attempt in range(4):
            async with session_scope(sessions) as db:
                job = await queue.claim(db, [q], "w1")
            claimed.append(job.id if job else None)
        assert claimed[0] == high  # highest priority first
        assert set(claimed[1:3]) == {low, first}
        assert claimed[3] is None  # the delayed job isn't due
        async with session_scope(sessions) as db:
            assert await queue.complete(db, high, "w1")  # type: ignore[arg-type]
            assert not await queue.complete(db, high, "w1")  # type: ignore[arg-type]
        done = await _job(sessions, high)  # type: ignore[arg-type]
        assert (done.status, done.attempts, done.locked_by) == ("succeeded", 1, None)

    run(settings, go)


def test_concurrent_workers_never_claim_the_same_job(settings: Settings) -> None:
    q = qname()

    async def go(sessions: async_sessionmaker[AsyncSession], _: AsyncEngine) -> None:
        ids = await _enqueue(sessions, q, 40)
        claims: list[uuid.UUID] = []

        async def worker(name: str) -> None:
            while True:
                async with session_scope(sessions) as db:
                    job = await queue.claim(db, [q], name)
                    if job is not None:
                        await asyncio.sleep(0.01)  # hold the row lock a moment
                if job is None:
                    return
                claims.append(job.id)

        await asyncio.gather(*(worker(f"w{i}") for i in range(6)))
        assert sorted(claims) == sorted(ids)  # each exactly once
        assert len(set(claims)) == len(claims)

    run(settings, go)


def test_failures_retry_with_backoff_then_dead_letter(settings: Settings) -> None:
    q = qname()

    async def go(sessions: async_sessionmaker[AsyncSession], _: AsyncEngine) -> None:
        [job_id] = await _enqueue(sessions, q, 1, max_attempts=2)
        async with session_scope(sessions) as db:
            job = await queue.claim(db, [q], "w1")
            assert job is not None
            assert await queue.fail(db, job, "w1", "boom") == "queued"
        retried = await _job(sessions, job_id)
        assert retried.status == "queued"
        assert retried.last_error == "boom"
        # Against the database's clock, which the queue uses (the test machine's can differ).
        assert retried.run_after > await _db_now(sessions) + timedelta(seconds=5)  # backoff
        async with session_scope(sessions) as db:  # make it due now
            await db.execute(update(Job).where(Job.id == job_id).values(run_after=func.now()))
        async with session_scope(sessions) as db:
            job = await queue.claim(db, [q], "w1")
            assert job is not None
            assert job.attempts == 2
            assert await queue.fail(db, job, "w1", "boom again") == "dead"
        dead = await _job(sessions, job_id)
        assert (dead.status, dead.last_error) == ("dead", "boom again")

        [other] = await _enqueue(sessions, q, 1)
        async with session_scope(sessions) as db:
            job = await queue.claim(db, [q], "w1")
            assert job is not None
            assert await queue.fail(db, job, "w1", "bad payload", retryable=False) == "failed"
        assert (await _job(sessions, other)).status == "failed"

    run(settings, go)


def test_finished_jobs_are_pruned_after_the_retention(settings: Settings) -> None:
    q = qname()

    async def go(sessions: async_sessionmaker[AsyncSession], _: AsyncEngine) -> None:
        old, fresh, waiting = await _enqueue(sessions, q, 3)
        async with session_scope(sessions) as db:
            await db.execute(update(Job).where(Job.id.in_([old, fresh])).values(status="succeeded"))
            await db.execute(
                update(Job)
                .where(Job.id.in_([old, waiting]))
                .values(updated_at=datetime.now(UTC) - timedelta(days=30))
            )
            assert await queue.prune(db, timedelta(days=14)) >= 1
        async with sessions() as db:
            left = set((await db.scalars(select(Job.id).where(Job.queue == q))).all())
        assert left == {fresh, waiting}  # only finished *and* old jobs go

    run(settings, go)


def test_a_job_whose_worker_died_is_reaped_and_runs_again(settings: Settings) -> None:
    q = qname()

    async def go(sessions: async_sessionmaker[AsyncSession], _: AsyncEngine) -> None:
        [job_id] = await _enqueue(sessions, q, 1, max_attempts=3)
        async with session_scope(sessions) as db:
            job = await queue.claim(db, [q], "dead-worker")
        assert job is not None
        # The worker "crashes": no heartbeat for longer than stale_after.
        async with session_scope(sessions) as db:
            await db.execute(
                update(Job)
                .where(Job.id == job_id)
                .values(heartbeat_at=func.now() - timedelta(minutes=10))
            )
            assert await queue.reap_stale(db, timedelta(minutes=2)) >= 1
        reaped = await _job(sessions, job_id)
        assert reaped.status == "queued"
        assert "heartbeat" in (reaped.last_error or "")
        async with session_scope(sessions) as db:  # the old worker has lost the job
            assert not await queue.heartbeat(db, job_id, "dead-worker")

        ran: list[ClaimedJob] = []

        async def handler(j: ClaimedJob) -> None:
            ran.append(j)

        worker = Worker(sessions, {"noop": handler}, WorkerConfig(queues=[q]))
        assert await worker.run_once()
        assert [j.attempts for j in ran] == [2]
        assert (await _job(sessions, job_id)).status == "succeeded"

    run(settings, go)


def test_the_worker_records_handler_errors_and_unknown_kinds(settings: Settings) -> None:
    q = qname()

    async def go(sessions: async_sessionmaker[AsyncSession], _: AsyncEngine) -> None:
        async with session_scope(sessions) as db:
            crash = await queue.enqueue(db, q, "crash", {})
            bad = await queue.enqueue(db, q, "permanent", {})
            unknown = await queue.enqueue(db, q, "nobody-handles-this", {})
            slow = await queue.enqueue(db, q, "slow", {})

        async def crash_h(j: ClaimedJob) -> None:
            raise RuntimeError("store unreachable")

        async def bad_h(j: ClaimedJob) -> None:
            raise PermanentJobError("incident deleted")

        async def slow_h(j: ClaimedJob) -> None:
            await asyncio.sleep(5)

        worker = Worker(
            sessions,
            {"crash": crash_h, "permanent": bad_h, "slow": slow_h},
            WorkerConfig(queues=[q], job_timeout_s=0.2, heartbeat_s=0.05),
        )
        for _attempt in range(4):
            assert await worker.run_once()
        assert not await worker.run_once()  # crash is backing off
        ids = {"crash": crash, "bad": bad, "unknown": unknown, "slow": slow}
        states = {k: await _job(sessions, v) for k, v in ids.items() if v is not None}
        assert states["crash"].status == "queued"
        assert "store unreachable" in (states["crash"].last_error or "")
        assert states["bad"].status == "failed"
        assert states["unknown"].status == "failed"
        assert "no handler" in (states["unknown"].last_error or "")
        assert states["slow"].status == "queued"
        assert "longer than" in (states["slow"].last_error or "")

    run(settings, go)


def test_a_notify_wakes_an_idle_worker(settings: Settings) -> None:
    q = qname()

    async def go(sessions: async_sessionmaker[AsyncSession], engine: AsyncEngine) -> None:
        done = asyncio.Event()

        async def handler(j: ClaimedJob) -> None:
            done.set()

        # Polls only every 60 s: finishing within seconds proves the NOTIFY woke it.
        worker = Worker(sessions, {"noop": handler}, WorkerConfig(queues=[q], poll_interval_s=60))
        stop = asyncio.Event()
        task = asyncio.create_task(worker.run(stop, engine))
        await asyncio.sleep(1.0)  # let it LISTEN and go idle
        await _enqueue(sessions, q, 1)
        try:
            async with asyncio.timeout(10):
                await done.wait()
        finally:
            stop.set()
            await task

    run(settings, go)


# ------------------------------------------------------------------ an investigation


def _incident(settings: Settings, t0: datetime) -> dict[str, Any]:
    async def go(sessions: async_sessionmaker[AsyncSession], _: AsyncEngine) -> dict[str, Any]:
        tag = uuid.uuid4().hex[:6]
        async with session_scope(sessions) as db:
            orders = Entity(
                type=EntityType.SERVICE,
                key=f"aviro/orders-{tag}@dev",
                display_name=f"orders-{tag}",
                attributes={"service.name": f"orders-{tag}", "service.namespace": "aviro"},
            )
            db.add(orders)
            await db.flush()
            event = Event(
                type=EventType.DEPLOYMENT,
                occurred_at=t0 - timedelta(minutes=2),
                dedupe_key=f"deploy:{tag}",
                payload={},
            )
            db.add(event)
            await db.flush()
            dep = Deployment(
                event_id=event.id,
                entity_id=orders.id,
                service_name=f"orders-{tag}",
                version="v2",
                commit_sha="abc1234",
                previous_commit_sha="0123abc",
                deployed_at=t0 - timedelta(minutes=2),
                source="ci",
                status="succeeded",
            )
            db.add(dep)
            await db.flush()
            minute = int(t0.timestamp() // 60)
            db.add(
                ErrorGroup(
                    scope_key=f"service:aviro/orders-{tag}@dev",
                    entity_id=orders.id,
                    service_name=f"orders-{tag}",
                    fingerprint=tag,
                    exception_type="KeyError",
                    normalized_message="'currency'",
                    top_frame="orders.py:42",
                    first_seen=t0,
                    last_seen=t0,
                    total_count=10,
                    minute_counts={str(minute): 10},
                )
            )
            inc = Incident(
                title=f"orders-{tag} fails",
                status=IncidentStatus.OPEN,
                severity=Severity.SEV2,
                started_at=t0,
                detected_at=t0,
                last_signal_at=t0,
                primary_entity_id=orders.id,
                service_name=f"orders-{tag}",
                suspected_deployment_id=dep.id,
            )
            db.add(inc)
            await db.flush()
            db.add(IncidentEntity(incident_id=inc.id, entity_id=orders.id, role="origin"))
            await investigation.enqueue(db, inc.id)
            job_id = await db.scalar(
                select(Job.id).where(Job.dedupe_key == f"investigate:{inc.id}:auto")
            )
        return {"incident": inc.id, "service": f"orders-{tag}", "job": job_id}

    result: dict[str, Any] = run(settings, go)
    return result


def _stores(service: str, t0: datetime) -> FakeStores:
    pts = [(t0 + timedelta(minutes=m), 0.0 if m < -2 else 0.5) for m in range(-30, 3)]
    return FakeStores(
        prometheus=[('http_response_status_code=~"5.."', [matrix({"service_name": service}, pts)])],
        loki=[
            (
                f'service_name="{service}"',
                [stream({"service_name": service}, [(t0, "KeyError: 'currency'")])],
            )
        ],
        jaeger={
            (service, True): otlp(
                "t9", [FakeSpan("a", None, service, "create_order", t0, 50, True, "KeyError")]
            )
        },
    )


def _claimed(job_id: uuid.UUID, incident_id: uuid.UUID, attempt: int = 1) -> ClaimedJob:
    return ClaimedJob(
        job_id,
        investigation.QUEUE,
        investigation.KIND,
        {"incident_id": str(incident_id), "trigger": "auto"},
        attempt,
        3,
    )


def test_an_investigation_collects_numbered_immutable_evidence(settings: Settings) -> None:
    t0 = datetime.now(UTC) - timedelta(minutes=3)
    seeded = _incident(settings, t0)
    stores = _stores(seeded["service"], t0)

    async def go(sessions: async_sessionmaker[AsyncSession], _: AsyncEngine) -> dict[str, Any]:
        clients = stores.clients()
        job = _claimed(seeded["job"], seeded["incident"])
        await investigation.handle(job, sessions=sessions, settings=settings, clients=clients)
        # Re-investigating continues the numbering.
        await investigation.handle(job, sessions=sessions, settings=settings, clients=clients)
        async with sessions() as db:
            invs = (
                await db.scalars(
                    select(Investigation).where(Investigation.incident_id == seeded["incident"])
                )
            ).all()
            steps = (
                await db.scalars(
                    select(InvestigationStep)
                    .where(InvestigationStep.investigation_id == invs[0].id)
                    .order_by(InvestigationStep.seq)
                )
            ).all()
            ev = (
                await db.scalars(
                    select(Evidence)
                    .where(Evidence.incident_id == seeded["incident"])
                    .order_by(Evidence.seq)
                )
            ).all()
            timeline = (
                await db.scalars(
                    select(IncidentEvent.type).where(
                        IncidentEvent.incident_id == seeded["incident"]
                    )
                )
            ).all()
        return {"invs": invs, "steps": steps, "evidence": ev, "timeline": timeline}

    out = run(settings, go)
    [inv] = out["invs"]  # the retry reused the job's investigation
    assert inv.status == "succeeded"
    assert inv.stats["collectors_failed"] == 0
    assert [s.node for s in out["steps"]] == [
        "load_context",
        "collect_evidence",
        "save_evidence",
        "load_context",
        "collect_evidence",
        "save_evidence",
    ]
    assert all(s.status == "succeeded" for s in out["steps"])
    ev = out["evidence"]
    kinds = {e.kind for e in ev}
    assert {
        "deployment",
        "error_group",
        "log_excerpt",
        "metric_series",
        "metric_comparison",
        "trace",
        "affected_entities",
    } <= kinds
    half = len(ev) // 2
    assert [e.seq for e in ev] == list(range(1, len(ev) + 1))  # E-1 … E-n, no gaps
    assert [e.kind for e in ev[:half]] == [e.kind for e in ev[half:]]
    assert ev[0].short_id == "E-1"
    assert out["timeline"].count("investigation_started") == 2
    assert out["timeline"].count("investigation_finished") == 2

    async def tamper(sessions: async_sessionmaker[AsyncSession], _: AsyncEngine) -> None:
        for stmt in (
            "UPDATE evidence SET summary = 'edited' WHERE id = :id",
            "DELETE FROM evidence WHERE id = :id",
        ):
            with pytest.raises(DBAPIError):
                async with session_scope(sessions) as db:
                    await db.execute(text(stmt), {"id": ev[0].id})

    run(settings, tamper)

    viewer = seed_user(settings, role=UserRole.VIEWER)
    with client_for(app_with(settings)) as client:
        login(client, viewer)
        r = client.get(f"/api/v1/incidents/{seeded['incident']}/evidence")
        assert r.status_code == 200
        body = r.json()
        assert [e["short_id"] for e in body][:2] == ["E-1", "E-2"]
        only = client.get(
            f"/api/v1/incidents/{seeded['incident']}/evidence", params={"kind": "deployment"}
        ).json()
        assert only
        assert {e["kind"] for e in only} == {"deployment"}
        invs = client.get(f"/api/v1/incidents/{seeded['incident']}/investigations").json()
        assert invs[0]["status"] == "succeeded"
        assert len(invs[0]["steps"]) == 6
        detail = client.get(f"/api/v1/incidents/{seeded['incident']}").json()
        assert detail["investigation"]["status"] == "succeeded"
        assert client.get(f"/api/v1/incidents/{uuid.uuid4()}/evidence").status_code == 404


def test_an_investigation_fails_when_every_store_is_down(settings: Settings) -> None:
    t0 = datetime.now(UTC) - timedelta(minutes=3)
    seeded = _incident(settings, t0)
    stores = _stores(seeded["service"], t0)
    stores.fail = {"prometheus", "loki", "jaeger"}

    async def go(sessions: async_sessionmaker[AsyncSession], _: AsyncEngine) -> Investigation:
        job = _claimed(seeded["job"], seeded["incident"])
        # Records (deployments, gaps) still work, so it succeeds with what it has.
        await investigation.handle(
            job, sessions=sessions, settings=settings, clients=stores.clients()
        )
        async with sessions() as db:
            inv = await db.scalar(
                select(Investigation).where(Investigation.incident_id == seeded["incident"])
            )
            assert inv is not None
            return inv

    inv = run(settings, go)
    assert inv.status == "succeeded"
    assert inv.stats["collectors_failed"] >= 1
    assert inv.stats["kinds"].get("deployment") == 1


def test_a_missing_incident_is_a_permanent_failure(settings: Settings) -> None:
    async def go(sessions: async_sessionmaker[AsyncSession], _: AsyncEngine) -> None:
        with pytest.raises(PermanentJobError):
            await investigation.handle(
                _claimed(uuid.uuid4(), uuid.uuid4()),
                sessions=sessions,
                settings=settings,
                clients=FakeStores().clients(),
            )

    run(settings, go)


def test_the_worker_process_runs_a_queued_investigation(migrated: Pg) -> None:
    """``sentinel worker`` end to end: LISTEN, claim, investigate, record, stop."""
    dead = "http://127.0.0.1:9"  # every store refuses: only the records collector has data
    settings = make_settings(
        migrated.url("sentinel_app"), investigation_delay_s=0, prometheus_url=dead,
        loki_url=dead, jaeger_url=dead, telemetry_timeout_s=2, worker_poll_interval_s=1,
    )  # fmt: skip
    t0 = datetime.now(UTC) - timedelta(minutes=3)
    seeded = _incident(settings, t0)

    async def go(sessions: async_sessionmaker[AsyncSession], _: AsyncEngine) -> Investigation:
        from sentinel.incidents.worker import serve

        stop = asyncio.Event()
        task = asyncio.create_task(serve(settings, stop))
        try:
            async with asyncio.timeout(60):
                while True:
                    async with sessions() as db:
                        inv = await db.scalar(
                            select(Investigation).where(
                                Investigation.incident_id == seeded["incident"],
                                Investigation.status == "succeeded",
                            )
                        )
                    if inv is not None:
                        return inv
                    await asyncio.sleep(0.5)
        finally:
            stop.set()
            await task

    inv = run(settings, go)
    assert inv.stats["kinds"].get("deployment") == 1
    assert inv.stats["collectors_failed"] >= 1
