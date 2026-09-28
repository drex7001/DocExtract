"""`JobQueue` interface and the Procrastinate implementation (ARCHITECTURE.md §2, §9, §12).

`defer_in_tx` enqueues inside the caller's SQLAlchemy transaction, so a crash can never leave a
row without a job or a job without a row. It calls Procrastinate's own `procrastinate_defer_jobs_v1`
SQL function (Procrastinate has no asyncpg connector; D-005).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from procrastinate.tasks import Task
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from docextract import jsonutil


@dataclass(frozen=True)
class JobSpec:
    task_name: str
    queue: str
    args: Mapping[str, Any] = field(default_factory=dict)
    priority: int = 0
    lock: str | None = None
    queueing_lock: str | None = None
    scheduled_at: datetime | None = None


class JobQueue(Protocol):
    async def defer_in_tx(self, session: AsyncSession, job: JobSpec) -> int:
        """Enqueue `job` in the session's current transaction; returns the job id."""
        ...


def job_for(task: Task[Any, Any, Any], /, **args: Any) -> JobSpec:
    """Build a JobSpec from a declared Procrastinate task, keeping name/queue/locks in one place."""
    return JobSpec(
        task_name=task.name,
        queue=task.queue,
        args=args,
        priority=task.priority,
        lock=task.lock,
        queueing_lock=task.queueing_lock,
    )


_DEFER_SQL = text(
    """
    SELECT unnest(procrastinate_defer_jobs_v1(ARRAY[ROW(
        CAST(:queue AS varchar), CAST(:task_name AS varchar), CAST(:priority AS integer),
        CAST(:lock AS text), CAST(:queueing_lock AS text), CAST(CAST(:args AS text) AS jsonb),
        CAST(:scheduled_at AS timestamptz)
    )::procrastinate_job_to_defer_v1])) AS id
    """
)


class ProcrastinateJobQueue:
    async def defer_in_tx(self, session: AsyncSession, job: JobSpec) -> int:
        if not session.in_transaction():
            raise RuntimeError("defer_in_tx must run inside the caller's transaction")
        result = await session.execute(
            _DEFER_SQL,
            {
                "queue": job.queue,
                "task_name": job.task_name,
                "priority": job.priority,
                "lock": job.lock,
                "queueing_lock": job.queueing_lock,
                "args": jsonutil.dumps_str(dict(job.args)),
                "scheduled_at": job.scheduled_at,
            },
        )
        return int(result.scalar_one())
