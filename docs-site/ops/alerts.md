# Alerts

Every alert of [`deploy/prometheus/alerts.yml`](../../deploy/prometheus/alerts.yml) (Prometheus; the Helm chart's
`prometheusRule`) and the CloudWatch alarms of the Terraform. Thresholds are starting points: tune them to your traffic.

| Alert | Severity | Runbook |
|---|---|---|
| DocExtractTargetDown | page | [below](#docextracttargetdown) |
| DocExtractNotReady · `<name>-api-unhealthy` | page | [below](#docextractnotready) |
| DocExtractAPIErrors · `<name>-api-5xx` | page | [below](#docextractapierrors) |
| DocExtractAPILatency · `<name>-api-latency` | ticket | [below](#docextractapilatency) |
| DocExtractProviderBreakerOpen | ticket | [provider-outage.md](provider-outage.md) |
| DocExtractExtractionStalled | page | [provider-outage.md](provider-outage.md) |
| DocExtractQueueBacklog · `<name>-queue-backlog` | ticket | [queue-backlog.md](queue-backlog.md) |
| DocExtractSchedulerSilent · `<name>-scheduler-silent` | page | [queue-backlog.md](queue-backlog.md#the-scheduler-is-down) |
| DocExtractExtractionFailures | ticket | [below](#docextractextractionfailures) |
| DocExtractWebhookFailures | ticket | [below](#docextractwebhookfailures) |
| DocExtractLLMSpendSpike | ticket | [below](#docextractllmspendspike) |
| DocExtractLedgerViolation | page | [below](#docextractledgerviolation) |
| DocExtractBillingEventsUnmatched | ticket | [below](#docextractbillingeventsunmatched) |
| `<name>-db-cpu`, `-db-memory`, `-db-storage` | ticket | [db-failover.md](db-failover.md#load) |
| `<name>-valkey-memory` | ticket | [below](#valkey) |

## DocExtractTargetDown

A process stopped answering metrics scrapes. Check whether it restarts in a loop (`kubectl get pods`, ECS service
events): an exit at start is configuration (`docextract doctor` names the variable), a database that isn't migrated
(workers and the scheduler wait for `migrate --check`), or out-of-memory (raise the memory limit; large scanned PDFs
render at up to 2,000 px per page). One target down among several replicas is a ticket; all API targets down is
[DocExtractNotReady](#docextractnotready).

## DocExtractNotReady

`/readyz` fails: the API can't reach PostgreSQL or the object store (3 s each). Uploads fail with 503
`storage_unavailable` or time out; reads may fail. The load balancer takes unready targets out of rotation.
`docextract doctor` says which: database → [db-failover.md](db-failover.md); storage →
[storage-outage.md](storage-outage.md).

## DocExtractAPIErrors

More than 2 % of requests end in 5xx for 10 minutes (the 99.9 % budget burns in hours at that rate).

1. Which routes? The dashboard's "HTTP errors by route" panel, or the access log's `status` ≥ 500 with `path`.
2. `unhandled_exception` log events carry the traceback and the `request_id`.
3. Shortly after a deployment: roll back (Helm `helm rollback`, ECS: the previous task definition revision — the
   circuit breaker usually does it by itself; migrations are forward-only, so an older image must tolerate the newer
   schema — check [upgrading.md](../upgrading.md)).
4. 503s on uploads alone: storage; 503 `read_only` are impersonating operators (harmless).

## DocExtractAPILatency

p95 above 2.5 s for reads (uploads, exports and file downloads excluded). Usually the database: CPU, slow queries
(`log_min_duration_statement` logs anything over 1 s on RDS), connection-pool waits (`DOCEXTRACT_DB_POOL_SIZE` per
process × processes must stay under `max_connections`). Scale the API out only when its own CPU is high.

## DocExtractExtractionFailures

More than 10 % of finished extractions failed for model or provider reasons (`extraction_failed`,
`provider_unavailable`) — not document problems (encrypted PDFs and the like are expected). Look at the operator
console's failures by code and the LLM calls by error class: a model change (`DOCEXTRACT_MODEL_*`), a prompt or
template change, a provider returning invalid JSON, or the cost cap (`per_document_cost_cap_usd`) on long documents.
Re-queue the failed documents once fixed (operator console → Operations → failures by code → Re-queue, last 24 h).

## DocExtractWebhookFailures

A quarter of webhook deliveries exhaust their six attempts. Mostly customers' receivers (their delivery log shows the
status and the first KB of the answer; endpoints auto-disable after 50 failed deliveries in a row, D-031). A sudden,
platform-wide rise: DNS resolution in the workers, egress (NAT gateway, security group), or the SSRF guard refusing
addresses after a customer's DNS change.

## DocExtractLLMSpendSpike

LLM spend in the last hour is more than twice the 7-day hourly average (and above $1). Find who: operator console →
Business (LLM cost margins by organization) and Operations (LLM calls and spend by model). A customer's legitimate burst
needs nothing (their plan pays for it); a retry storm or escalations on every document point at a provider or prompt
problem; a model change to a pricier tier shows in `docextract_llm_cost_usd_total` by model. The per-document cost cap
stops any single document.

## DocExtractLedgerViolation

The nightly credit-ledger check (02:15 UTC) found organizations whose ledger breaks an invariant — reservations never
settled after 25 h, negative lots, totals that don't add up. The scheduler log (`ledger_check`) names the organizations
and kinds. Customers may have been charged or granted wrongly: compare their ledger with their documents in the
operator console, correct with an `adjust` entry (the organization's page in the console → credits; the ledger is
append-only, D-038), and find the cause before the next run.

## DocExtractBillingEventsUnmatched

A Paddle event matched no organization (no subscription, no `custom_data.organization_id`, no known customer): a
payment exists that the product doesn't know about. The billing events log has the event; the nightly reconciliation
(03:45 UTC) retries by customer. Fix the mapping (operator console → organization → plan) and tell the customer.

## Valkey

Rate-limit counters only — nothing is lost if Valkey restarts, and the limiter fails open when it can't be reached
(D-027; requests then aren't rate-limited by the app — the WAF's per-IP limits still apply). Memory above 80 % means
very many distinct keys: check for a flood of unauthenticated IPs; scale the node type if it's real traffic.
