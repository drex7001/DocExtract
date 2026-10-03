# Load testing and the provider-outage drill

`scripts/load-test.sh` (CI job `load` on every pull request) answers two questions of ARCHITECTURE.md §18 / §20 M11:
does a burst of **100 concurrent uploads** get through, and does a **primary-provider outage** fall back without losing
a document?

## The scenario

- The production process split: one `docextract api`, two `docextract worker` (concurrency 8 each), one
  `docextract scheduler`, on a fresh database; five organizations with a live API key each.
- Two mock OpenAI-compatible providers (`scripts/loadtest.py mock-llm`) — real HTTP through the real adapter, router,
  breakers and pricing — answering any template's schema in 1–2.5 s, like a real model. The route is
  `extract: [primary, secondary]`.
- 100 uploads at once (the seed invoice PDF, `template=invoice`), spread over the organizations. Platform limits are
  under test, so the per-organization upload bucket is raised for the run.
- Once the primary has answered a quarter of the documents it starts answering **503** to everything.
- Then the primary recovers; after the breaker's first open window (60 s) ten more documents are uploaded.

Checks (the script exits 1 when one fails): every upload accepted (202), no 5xx or transport error, every document
finished, none failed for provider reasons, the primary failed, the fallback answered, results came from a fallback
entry (`docextract_llm_fallbacks_total`), the primary's breaker opened (`provider_health`), and after recovery the
primary answers again.

```sh
make test-db
bash scripts/load-test.sh                                # LOAD_UPLOADS, LOAD_ORGS, LOAD_WORKERS, LOAD_WORKER_CONCURRENCY
```

## Results (2026-10-02, Apple M4 / 10 cores, all processes and PostgreSQL on one machine)

| | |
|---|---|
| Uploads (concurrent) | 100 over 5 organizations |
| Accepted (202) | 100 |
| Upload errors | none |
| Upload latency p50 / p95 / max | 724 ms / 893 ms / 897 ms |
| Final statuses | 100 `needs_review` (the mock's answers are schema-valid placeholders; the invoice rules flag them) |
| All finished after | 16.3 s |
| Outage started after | the primary had answered 25 calls |
| Primary calls | 25 ok, 32 errors (retries until its breaker opened) |
| Fallback calls | 75 ok |
| Results from a fallback entry | 75 |
| Primary breaker | opened during the outage; closed after recovery |
| After recovery | 10 documents finished; the half-open probe went to the primary, the concurrent rest to the fallback |

Reading it:

- **Nothing was lost**: every document finished although a third of the run had no primary. Documents caught mid-call
  were retried on the primary (1 s, then 3 s) until the breaker opened, then went straight to the fallback.
- **Uploads stay fast under load**: the upload path streams to storage and enqueues in one transaction; the API's p95
  was under a second while the workers were busy.
- **Throughput is the providers'**: ~6 documents/s here with 16 parallel jobs and ~1.7 s per answer. Real models take
  3–15 s per document — scale workers (`worker_concurrency`, replicas / KEDA / ECS autoscaling on `WorkerJobs`) and
  mind the providers' rate limits; per-organization concurrency (10 by default, the plan's in the Cloud) keeps one
  tenant from taking every slot.
- **Recovery is gradual by design**: a half-open breaker lets one probe through; the other calls keep using the
  fallback until the probe succeeds.

## Outage drill on a real deployment

The same drill, by hand, in a staging environment: kill-switch the primary model in the operator console
(**Operations**, the breakers table, D-040) while uploading, watch the breakers, fallbacks and the `/status` page,
then release it. With *every* `extract` entry kill-switched, `/status` reports extraction *degraded*, uploads keep being
accepted and queued, and they finish once a provider is back ([provider-outage.md](provider-outage.md)).
