# Runbook: database failover, load and storage

Alerts: **DocExtractNotReady** / `<name>-api-unhealthy` (page) when the database is unreachable; `<name>-db-cpu`,
`<name>-db-memory`, `<name>-db-storage` (ticket).

PostgreSQL holds everything except the files: data, the job queue, rate limits (unless Valkey), breaker state. When it
is down, uploads and reads fail (503 / 500), workers stop claiming jobs, nothing is lost that was committed —
transactional enqueue means a document and its job are written together (D-005).

## The database is unreachable

1. `docextract doctor` (`database.app`, `database.admin`) says whether it's the network, credentials or the server.
2. **RDS Multi-AZ** fails over by itself (one to two minutes, the same endpoint name): connections drop, the pools'
   pre-ping replaces them, API requests in flight fail and are retried by clients, workers' interrupted jobs are retried
   (Procrastinate, then the stalled-job sweep). Nothing to do but watch; `aws rds describe-events --source-identifier
   <name> --source-type db-instance` shows the failover. To test it (staging):
   `aws rds reboot-db-instance --db-instance-identifier <name> --force-failover`.
3. **RDS single-AZ** (the default until revenue justifies Multi-AZ, §3.3): an instance failure is recovered by RDS on
   new hardware (minutes to tens of minutes). If the instance or its storage is lost, restore to a point in time —
   [backup-restore.md](backup-restore.md#aws-rds-and-s3) — and point the URLs at the new endpoint (RTO target: 4 h).
4. **Self-hosted PostgreSQL** (Compose): `docker compose ps postgres`, its log; disk full is the usual cause (below).
   Restore from the last dump if the data directory is damaged.
5. **TLS errors after maintenance** (`certificate verify failed`): RDS rotated its certificate authority — refresh
   `DOCEXTRACT_DATABASE_CA_CERT_PEM` (the Terraform reads the regional bundle on apply).

After recovery: the queue drains on its own; check `docextract doctor` (migrations, RLS) and that the scheduler is
running ([queue-backlog.md](queue-backlog.md#the-scheduler-is-down)).

## Load

CPU, memory, or slow queries (`log_min_duration_statement` = 1 s on RDS, Performance Insights):

- **Connections**: each process holds `DOCEXTRACT_DB_POOL_SIZE` + `DOCEXTRACT_DB_MAX_OVERFLOW` (10 + 10) on the app role,
  plus the worker's Procrastinate pool. API tasks × 20 + workers × (20 + concurrency) must stay below
  `max_connections` (RDS: derived from the instance memory). Lower the pool size before scaling out further.
- **Dashboards** read rollups, never scans of `extractions` (M9 rule) — a slow overview means a missing index or a
  rollup gap, not "more CPU".
- **Retention purge** (hourly at :23) and the **orphan sweep** are batched (≤ 2,000 documents per run); they show in
  the scheduler's log.
- Scale the instance class (a reboot; with Multi-AZ, a failover) when the load is real.

## Storage

`FreeStorageSpace` below 10 GB. RDS storage autoscaling grows the volume up to `db_max_allocated_storage_gb`: if the
alarm fires anyway, the ceiling is reached — raise it (Terraform variable) or find what grew:

```sql
SELECT relname, pg_size_pretty(pg_total_relation_size(oid)) FROM pg_class
WHERE relkind = 'r' ORDER BY pg_total_relation_size(oid) DESC LIMIT 10;
```

`llm_calls` and `procrastinate_events` grow fastest. Finished Procrastinate jobs are kept — prune old ones if the
table dominates (`DELETE FROM procrastinate_jobs WHERE status IN ('succeeded', 'cancelled') AND id < …`, during a
quiet hour). Documents' data are nulled by retention; files are in object storage, not here.
