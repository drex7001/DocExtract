# Runbook: queue backlog, silent scheduler

Alerts: **DocExtractQueueBacklog** / `<name>-queue-backlog` (ticket), **DocExtractSchedulerSilent** /
`<name>-scheduler-silent` (page).

The queue is PostgreSQL (Procrastinate, D-005): `procrastinate_jobs`. Worker queues: `extract` (the pipeline, template
tests), `webhooks`, `email`; the scheduler's `maintenance` queue runs the periodic tasks (heartbeat and queue depth,
stalled-job retry, retention, rollups, credit sweep, ledger check, reconciliation, purges).

## What's waiting

```sql
-- as the admin role (psql or `docker compose exec postgres psql -U docextract_admin docextract`)
SELECT queue_name, status, count(*) FROM procrastinate_jobs
WHERE status IN ('todo', 'doing') GROUP BY 1, 2 ORDER BY 1, 2;

-- the oldest waiting jobs, and whether they are scheduled for later (re-deferred) or due now
SELECT id, queue_name, task_name, scheduled_at, attempts FROM procrastinate_jobs
WHERE status = 'todo' ORDER BY coalesce(scheduled_at, '-infinity') LIMIT 20;
```

The same numbers: `docextract_queue_jobs{queue,status}` (Prometheus) or `WorkerJobs` / `Waiting` / `Running`
(CloudWatch, `DocExtract/<name>`), and the operator console's **Operations** (queue, jobs per minute).

## Why it grows

| Symptom | Cause | Action |
|---|---|---|
| Many `todo` with `scheduled_at` in the future, re-deferrals with reason `unavailable` | every provider of a route is down | [provider-outage.md](provider-outage.md) |
| Re-deferrals with reason `concurrency` | one organization uploads in bulk; its slots (10, or its plan's) are full | expected: it works through its own batch; other organizations aren't held up |
| `todo` due now, few `doing` | not enough workers, or workers down | scale out (Helm `worker.replicas` / KEDA max, ECS `worker.max_tasks`); check restarts and OOM kills |
| `doing` stays high, slow completion | slow provider answers, large scanned documents | more workers / concurrency, within the providers' rate limits |
| `doing` jobs of a dead worker | a worker was killed mid-job | the scheduler retries jobs of workers silent for 60 s, every minute (D-015); the claim rule makes a retry safe |
| everything slow | the database | [db-failover.md](db-failover.md#load) |

Workers scale automatically on queue depth: KEDA (`worker.keda`, counts waiting + running jobs) on Kubernetes, target
tracking on `WorkerJobs` per task on ECS. Their maximum is the brake on runaway spend — raise it consciously.

## The scheduler is down

Without the scheduler nothing periodic runs: stalled jobs aren't retried, retention doesn't purge, rollups and the
credit sweep stop, and the queue-depth metric disappears (which is what the alert watches). Uploads and processing
continue.

1. Is it running? `kubectl get deploy <release>-docextract-scheduler`, the ECS `scheduler` service, or — with
   `docextract all` — the API process itself (the embedded worker runs the periodic tasks).
2. Its log: a crash at start is configuration or `DOCEXTRACT_ADMIN_DATABASE_URL` (the scheduler needs the admin role for
   cross-tenant tasks); `wait-for-migrations` failing means `docextract migrate` hasn't run.
3. Restart it. Periodic tasks catch up on their next tick (Procrastinate defers missed periods once, not every missed
   occurrence); retention and rollup gaps are filled by the hourly backfill.
4. Two schedulers at once are harmless (periodic tasks take queueing locks), so a rolling restart is safe.
