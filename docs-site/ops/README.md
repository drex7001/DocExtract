# Operations

Runbooks for running DocExtract in production — the Cloud on AWS ([deploy/terraform/aws](../../deploy/terraform/aws/README.md))
and larger self-hosted installations (Compose, [Helm](../self-hosting.md)). Targets (ARCHITECTURE.md §18): API
availability 99.9 % a month, extraction p95 < 60 s for documents of up to three pages, RPO 5 minutes, RTO 4 hours.

| When | Runbook |
|---|---|
| An alert fired | [alerts.md](alerts.md) — every alert, what it means, first steps |
| LLM providers fail, documents wait | [provider-outage.md](provider-outage.md) |
| Documents queue up, the scheduler is silent | [queue-backlog.md](queue-backlog.md) |
| The database is down, slow or full | [db-failover.md](db-failover.md) |
| Object storage fails | [storage-outage.md](storage-outage.md) |
| A secret leaked or is due | [credential-rotation.md](credential-rotation.md) |
| Restore, or the monthly drill | [backup-restore.md](backup-restore.md) |
| Shipping a version | [releasing.md](releasing.md) |
| Capacity, the outage drill | [load-testing.md](load-testing.md) |
| What was reviewed, what is open | [security-review.md](security-review.md) |

## First five minutes of any incident

1. **Is it real and how wide?** `https://<host>/status` (public: API, extraction), the Grafana dashboard
   (`deploy/grafana/docextract.json`) or CloudWatch, the operator console's **Operations** tab (queue, failures,
   breakers, LLM calls, webhooks — platform admins).
2. **What changed?** The last deployment (image tag), `llm.yaml` / environment changes, a provider's status page.
3. **Ask the instance**: `docextract doctor` checks configuration, database, migrations, RLS, encryption (and the KMS
   round trip), storage, email, Tesseract and pings every configured model — run it where the app runs:
   - Compose: `docker compose exec app docextract doctor`
   - Kubernetes: `kubectl exec deploy/<release>-docextract-api -- docextract doctor`
   - ECS: the `run_task` output of the Terraform with the command `["doctor"]`, or `aws ecs execute-command`.
   (`doctor` makes 1-token calls to every configured model: it costs a fraction of a cent.)
4. **Logs** are JSON, one event per line, with `request_id` (also in every response's `X-Request-Id`): filter on it to
   follow one request through the API; the worker logs `extraction_id`.
5. **Communicate** early: degraded extraction never loses documents (they are queued); say so.

## Severities

`page` alerts mean customers are affected now (uploads fail, nothing is processed, money is wrong): respond at once.
`ticket` alerts are handled in working hours. Both link here through `runbook_url` (Prometheus) or the alarm
description (CloudWatch).

## Before launch (Cloud)

- SES out of the sandbox; the alarm topic subscribed and confirmed; a staging stack applied from the same module.
- `docextract bootstrap-db` run once; `doctor` green; the first platform admin created.
- The backup drill run against a restored RDS snapshot ([backup-restore.md](backup-restore.md)).
- The outage drill run on staging ([load-testing.md](load-testing.md#outage-drill-on-a-real-deployment)).
- GHCR packages made public (first release only, [releasing.md](releasing.md)).
