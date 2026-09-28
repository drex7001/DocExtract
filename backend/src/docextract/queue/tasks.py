"""Task declarations. Pipeline (`process_extraction`, M4) and webhook (`deliver_webhook`, M5) tasks
join these. Every task that touches tenant data takes `org_id` in its args (D-004)."""

from __future__ import annotations

from docextract.logs import get_logger
from docextract.queue.app import QUEUE_MAINTENANCE, procrastinate_app

log = get_logger("docextract.queue")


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
