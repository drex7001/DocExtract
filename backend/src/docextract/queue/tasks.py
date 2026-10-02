"""Task declarations. Uploads enqueue `process_extraction` (the pipeline, M4); the webhook task
(`webhooks.deliver`, M5) joins these. Every task that touches tenant data takes `org_id` in its args
(D-004); account emails take `user_id` (user-owned rows)."""

from __future__ import annotations

import uuid

from procrastinate import JobContext, RetryStrategy
from sqlalchemy import text

from docextract import clock, ratelimit
from docextract.analytics import backfill as rollup_backfill
from docextract.auth import emails
from docextract.billing import maintenance as billing_maintenance
from docextract.extractions import retention
from docextract.logs import get_logger
from docextract.observability import metrics
from docextract.observability.cloudwatch import publish_queue_depth
from docextract.pipeline import sweep
from docextract.pipeline import worker as pipeline_worker
from docextract.queue.app import (
    QUEUE_EMAIL,
    QUEUE_EXTRACT,
    QUEUE_MAINTENANCE,
    QUEUE_WEBHOOKS,
    WORKER_QUEUES,
    procrastinate_app,
)
from docextract.queue.resources import resources
from docextract.templates import testing as template_testing
from docextract.webhooks import delivery as webhook_delivery
from docextract.webhooks import service as webhook_service

log = get_logger("docextract.queue")

# Email delivery: transient SMTP failures retry with backoff; each attempt mints a fresh link token.
_EMAIL_RETRY = RetryStrategy(max_attempts=8, wait=30, exponential_wait=2)
# The pipeline: infrastructure errors (database, storage) get 3 runs in all, 5 s and 25 s apart (§12.1);
# document problems and provider outages are handled inside the task and never raise.
EXTRACT_RETRY = RetryStrategy(max_attempts=2, exponential_wait=5)
# Jobs of a worker silent for this long are retried (Procrastinate's worker heartbeat is every 10 s).
STALLED_AFTER_S = 60


@procrastinate_app.task(name="system.ping", queue=QUEUE_MAINTENANCE)
async def ping(message: str = "pong") -> str:
    """Queue round-trip probe (tests, diagnostics)."""
    log.info("queue_ping", message=message)
    return message


@procrastinate_app.periodic(cron="* * * * *", periodic_id="scheduler-heartbeat")
@procrastinate_app.task(name="system.heartbeat", queue=QUEUE_MAINTENANCE, queueing_lock="system.heartbeat")
async def heartbeat(timestamp: int) -> None:
    """Proves the scheduler is alive and publishes queue depth (the worker autoscaling signal, §3.2)."""
    async with resources().db.engine.connect() as connection:
        rows = (
            await connection.execute(
                text(
                    "SELECT queue_name, status::text, count(*) FROM procrastinate_jobs "
                    "WHERE status IN ('todo', 'doing') GROUP BY queue_name, status"
                )
            )
        ).all()
    depth = {(str(queue), str(status)): int(count) for queue, status, count in rows}
    for queue in WORKER_QUEUES:
        for status in ("todo", "doing"):
            metrics.QUEUE_JOBS.labels(queue, status).set(depth.get((queue, status), 0))
    namespace = resources().settings.cloudwatch_metrics_namespace
    if namespace:  # ECS workers scale on it (§3.3)
        publish_queue_depth(namespace, depth, WORKER_QUEUES)
    log.info("scheduler_heartbeat", scheduled_for=timestamp, queue_depth={f"{q}.{s}": n for (q, s), n in depth.items()})


@procrastinate_app.periodic(cron="* * * * *", periodic_id="retry-stalled-jobs")
@procrastinate_app.task(
    name="system.retry_stalled_jobs", queue=QUEUE_MAINTENANCE, queueing_lock="retry-stalled-jobs", pass_context=True
)
async def retry_stalled_jobs(context: JobContext, timestamp: int) -> int:
    """Jobs whose worker stopped heartbeating (killed, OOM, lost node) are put back in the queue
    (D-015). The pipeline's claim rule makes a retried job safe even if the old worker lives on."""
    stalled = await context.app.job_manager.get_stalled_jobs(seconds_since_heartbeat=STALLED_AFTER_S)
    retried = 0
    for job in stalled:
        if job.queue in WORKER_QUEUES:
            await context.app.job_manager.retry_job(job)
            retried += 1
    if retried:
        log.warning("stalled_jobs_retried", count=retried)
    return retried


@procrastinate_app.periodic(cron="*/10 * * * *", periodic_id="purge-rate-limits")
@procrastinate_app.task(name="system.purge_rate_limits", queue=QUEUE_MAINTENANCE, queueing_lock="purge-rate-limits")
async def purge_rate_limits(timestamp: int) -> None:
    purged = await ratelimit.purge_expired(resources().db)
    log.info("rate_limits_purged", count=purged)


@procrastinate_app.task(name="email.verify_email", queue=QUEUE_EMAIL, retry=_EMAIL_RETRY)
async def send_verification_email(user_id: str) -> None:
    await emails.send_verification(resources(), uuid.UUID(user_id))


@procrastinate_app.task(name="email.password_reset", queue=QUEUE_EMAIL, retry=_EMAIL_RETRY)
async def send_password_reset_email(user_id: str) -> None:
    await emails.send_password_reset(resources(), uuid.UUID(user_id))


@procrastinate_app.task(name="email.account_exists", queue=QUEUE_EMAIL, retry=_EMAIL_RETRY)
async def send_account_exists_email(user_id: str) -> None:
    await emails.send_account_exists(resources(), uuid.UUID(user_id))


@procrastinate_app.task(name="email.invitation", queue=QUEUE_EMAIL, retry=_EMAIL_RETRY)
async def send_invitation_email(org_id: str, invitation_id: str) -> None:
    await emails.send_invitation(resources(), uuid.UUID(org_id), uuid.UUID(invitation_id))


@procrastinate_app.periodic(cron="*/10 * * * *", periodic_id="purge-idempotency-keys")
@procrastinate_app.task(
    name="system.purge_idempotency_keys", queue=QUEUE_MAINTENANCE, queueing_lock="purge-idempotency-keys"
)
async def purge_idempotency_keys(timestamp: int) -> None:
    """Idempotency keys live 24 h (D-014); a SECURITY DEFINER function deletes expired ones across
    organizations without the admin role (migration 0003)."""
    async with resources().db.sessionmaker() as session, session.begin():
        purged: int = (
            await session.execute(text("SELECT purge_expired_idempotency_keys(:now)"), {"now": clock.utcnow()})
        ).scalar_one()
    log.info("idempotency_keys_purged", count=purged)


@procrastinate_app.task(name=pipeline_worker.TASK_NAME, queue=QUEUE_EXTRACT, retry=EXTRACT_RETRY, pass_context=True)
async def process_extraction(context: JobContext, org_id: str, extraction_id: str) -> None:
    """Runs the extraction pipeline (Appendix C.1, `pipeline/worker.py`)."""
    assert EXTRACT_RETRY.max_attempts is not None
    final = context.job.attempts >= EXTRACT_RETRY.max_attempts
    await pipeline_worker.process_extraction(
        resources(), uuid.UUID(org_id), uuid.UUID(extraction_id), final_attempt=final
    )


@procrastinate_app.periodic(cron="23 * * * *", periodic_id="purge-retention")
@procrastinate_app.task(name="system.purge_retention", queue=QUEUE_MAINTENANCE, queueing_lock="purge-retention")
async def purge_retention(timestamp: int) -> int:
    """Files and result data past each organization's retention period are purged (§8.3, D-033)."""
    res = resources()
    return await retention.purge_expired(
        res.db, res.stores, now=clock.utcnow(), apply_plans=res.settings.billing_enabled
    )


@procrastinate_app.periodic(cron="17 * * * *", periodic_id="sweep-orphan-blobs")
@procrastinate_app.task(name="system.sweep_orphan_blobs", queue=QUEUE_MAINTENANCE, queueing_lock="sweep-orphan-blobs")
async def sweep_orphan_blobs(timestamp: int) -> int:
    """Storage folders of extractions that don't exist (a failed upload whose cleanup also failed, pages
    written after a delete) are removed once older than an hour (D-020)."""
    res = resources()
    return await sweep.sweep_orphans(res.db, res.blob_store, now=clock.utcnow())


# Infrastructure errors (database) get two more runs; HTTP failures are retried on the webhook schedule instead.
_WEBHOOK_RETRY = RetryStrategy(max_attempts=2, exponential_wait=5)


@procrastinate_app.task(name=webhook_service.TASK_NAME, queue=QUEUE_WEBHOOKS, retry=_WEBHOOK_RETRY)
async def deliver_webhook(org_id: str, delivery_id: str) -> None:
    """One attempt of one webhook delivery (`webhooks/delivery.py`)."""
    await webhook_delivery.deliver(resources(), uuid.UUID(org_id), uuid.UUID(delivery_id))


@procrastinate_app.periodic(cron="40 3 * * *", periodic_id="purge-webhook-deliveries")
@procrastinate_app.task(
    name="system.purge_webhook_deliveries", queue=QUEUE_MAINTENANCE, queueing_lock="purge-webhook-deliveries"
)
async def purge_webhook_deliveries(timestamp: int) -> int:
    """The delivery log is kept 30 days (finished deliveries only; SECURITY DEFINER, migration 0005)."""
    before = clock.utcnow() - webhook_service.DELIVERY_RETENTION
    async with resources().db.sessionmaker() as session, session.begin():
        purged: int = (
            await session.execute(text("SELECT purge_old_webhook_deliveries(:before)"), {"before": before})
        ).scalar_one()
    log.info("webhook_deliveries_purged", count=purged)
    return purged


@procrastinate_app.task(name=template_testing.TASK_NAME, queue=QUEUE_EXTRACT, retry=EXTRACT_RETRY)
async def run_template_test(org_id: str, test_id: str) -> None:
    """Test on sample: a template draft run on one of the organization's documents (D-035)."""
    await template_testing.run_test(resources(), uuid.UUID(org_id), uuid.UUID(test_id))


@procrastinate_app.periodic(cron="31 * * * *", periodic_id="purge-template-tests")
@procrastinate_app.task(
    name="system.purge_template_tests", queue=QUEUE_MAINTENANCE, queueing_lock="purge-template-tests"
)
async def purge_template_tests(timestamp: int) -> int:
    """Test-run data is kept 24 h; runs abandoned by their worker are failed and their credits released
    (SECURITY DEFINER, migrations 0007/0008)."""
    res = resources()
    now = clock.utcnow()
    await template_testing.fail_abandoned(res.db, res.credits, now)
    async with res.db.sessionmaker() as session, session.begin():
        purged = await template_testing.purge_old(session, now)
    log.info("template_tests_purged", count=purged)
    return purged


@procrastinate_app.periodic(cron="7 * * * *", periodic_id="sweep-credits")
@procrastinate_app.task(name="billing.sweep_credits", queue=QUEUE_MAINTENANCE, queueing_lock="sweep-credits")
async def sweep_credits(timestamp: int) -> int:
    """Grant each organization's current credit period (Free's monthly pages on the signup anniversary, D-018;
    annual plans' monthly pages) and write off expired credits. Nothing without billing."""
    res = resources()
    if not res.settings.billing_enabled:
        return 0
    return (await billing_maintenance.sweep_credits(res.db, clock.utcnow())).organizations


@procrastinate_app.periodic(cron="15 2 * * *", periodic_id="check-credit-ledger")
@procrastinate_app.task(name="billing.check_ledger", queue=QUEUE_MAINTENANCE, queueing_lock="check-credit-ledger")
async def check_credit_ledger(timestamp: int) -> int:
    """The nightly ledger invariant check (§14.4): returns the number of organizations with a violation."""
    res = resources()
    if not res.settings.billing_enabled:
        return 0
    return len((await billing_maintenance.check_ledger(res.db, clock.utcnow())).organizations)


@procrastinate_app.periodic(cron="45 3 * * *", periodic_id="reconcile-billing")
@procrastinate_app.task(name="billing.reconcile", queue=QUEUE_MAINTENANCE, queueing_lock="reconcile-billing")
async def reconcile_billing(timestamp: int) -> int:
    """Re-read the payment provider's subscriptions and fix drift (§14.1); returns how many changed."""
    res = resources()
    if not res.billing.enabled:
        return 0
    return (await res.billing.reconcile(res.db, clock.utcnow())).changed


@procrastinate_app.periodic(cron="52 * * * *", periodic_id="backfill-rollups")
@procrastinate_app.task(name="analytics.backfill_rollups", queue=QUEUE_MAINTENANCE, queueing_lock="backfill-rollups")
async def backfill_rollups(timestamp: int) -> int:
    """Fill rollup days that have none from the extractions (§15.1, `analytics/backfill.py`)."""
    return await rollup_backfill.backfill(resources().db, clock.utcnow())
