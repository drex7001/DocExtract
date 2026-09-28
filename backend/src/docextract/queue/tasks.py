"""Task declarations. Uploads enqueue `process_extraction` since M3 (the pipeline body lands in M4);
the webhook task (`deliver_webhook`, M5) joins these. Every task that touches tenant data takes
`org_id` in its args (D-004); account emails take `user_id` (user-owned rows)."""

from __future__ import annotations

import uuid

from procrastinate import RetryStrategy
from sqlalchemy import text

from docextract import clock, ratelimit
from docextract.auth import emails
from docextract.logs import get_logger
from docextract.queue.app import QUEUE_EMAIL, QUEUE_EXTRACT, QUEUE_MAINTENANCE, procrastinate_app
from docextract.queue.resources import resources

log = get_logger("docextract.queue")

# Email delivery: transient SMTP failures retry with backoff; each attempt mints a fresh link token.
_EMAIL_RETRY = RetryStrategy(max_attempts=8, wait=30, exponential_wait=2)


@procrastinate_app.task(name="system.ping", queue=QUEUE_MAINTENANCE)
async def ping(message: str = "pong") -> str:
    """Queue round-trip probe (tests, diagnostics)."""
    log.info("queue_ping", message=message)
    return message


@procrastinate_app.periodic(cron="* * * * *", periodic_id="scheduler-heartbeat")
@procrastinate_app.task(name="system.heartbeat", queue=QUEUE_MAINTENANCE, queueing_lock="system.heartbeat")
async def heartbeat(timestamp: int) -> None:
    """Proves the scheduler is alive; M4/M9 add queue-depth metrics and stalled-job recovery here."""
    log.info("scheduler_heartbeat", scheduled_for=timestamp)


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


@procrastinate_app.task(name="pipeline.process_extraction", queue=QUEUE_EXTRACT)
async def process_extraction(org_id: str, extraction_id: str) -> None:
    """Runs the extraction pipeline (Appendix C.1). The pipeline itself lands in M4; until then the job
    is acknowledged and the extraction stays `queued`."""
    log.info("extraction_pipeline_pending", org_id=org_id, extraction_id=extraction_id)
