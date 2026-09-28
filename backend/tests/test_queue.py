"""Transactional enqueue (ARCHITECTURE.md §9, D-005): a job exists if and only if the transaction
that created it committed, and jobs deferred through SQL are executed by a real worker."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from docextract.db.engine import Database
from docextract.queue.jobqueue import JobSpec, ProcrastinateJobQueue, job_for
from docextract.queue.runner import run_worker
from docextract.queue.tasks import heartbeat, ping

from .conftest import make_settings


async def _job(admin_db: Database, job_id: int) -> tuple[str, str, dict[str, object]] | None:
    async with admin_db.engine.connect() as connection:
        row = (
            await connection.execute(
                text("SELECT task_name, status::text, args FROM procrastinate_jobs WHERE id = :id"), {"id": job_id}
            )
        ).one_or_none()
    return None if row is None else (row[0], row[1], row[2])


async def test_rolled_back_transaction_leaves_no_job(app_db: Database, admin_db: Database) -> None:
    job_ids: list[int] = []

    async def write_then_crash() -> None:
        async with app_db.sessionmaker() as session, session.begin():
            job_ids.append(await ProcrastinateJobQueue().defer_in_tx(session, job_for(ping, message="lost")))
            raise RuntimeError("simulated crash after the row write")

    with pytest.raises(RuntimeError, match="simulated crash"):
        await write_then_crash()
    assert await _job(admin_db, job_ids[0]) is None


async def test_committed_job_is_executed_by_a_worker(app_db: Database, admin_db: Database) -> None:
    async with app_db.sessionmaker() as session, session.begin():
        job_id = await ProcrastinateJobQueue().defer_in_tx(session, job_for(ping, message="hello"))
    assert await _job(admin_db, job_id) == ("system.ping", "todo", {"message": "hello"})

    # The worker connects as the app role through psycopg (Procrastinate's connector).
    await run_worker(
        make_settings(), name="test", queues=None, concurrency=1, wait=False, install_signal_handlers=False
    )

    job = await _job(admin_db, job_id)
    assert job is not None
    assert job[1] == "succeeded"


async def test_defer_requires_an_open_transaction(app_db: Database) -> None:
    async with app_db.sessionmaker() as session:
        with pytest.raises(RuntimeError, match="inside the caller's transaction"):
            await ProcrastinateJobQueue().defer_in_tx(session, JobSpec(task_name="system.ping", queue="maintenance"))


def test_job_spec_mirrors_task_declaration() -> None:
    spec = job_for(heartbeat, timestamp=1)
    assert (spec.task_name, spec.queue, spec.queueing_lock) == ("system.heartbeat", "maintenance", "system.heartbeat")
    assert dict(spec.args) == {"timestamp": 1}


async def test_queue_can_be_reopened_in_the_same_process(app_db: Database, admin_db: Database) -> None:
    settings = make_settings()
    for message in ("first", "second"):
        async with app_db.sessionmaker() as session, session.begin():
            job_id = await ProcrastinateJobQueue().defer_in_tx(session, job_for(ping, message=message))
        await run_worker(
            settings, name="test", queues=["maintenance"], concurrency=1, wait=False, install_signal_handlers=False
        )
        job = await _job(admin_db, job_id)
        assert job is not None
        assert job[1] == "succeeded"
