# Runbook: LLM provider outage

Alerts: **DocExtractProviderBreakerOpen** (ticket), **DocExtractExtractionStalled** (page). The public `/status` page
shows extraction *degraded* once every entry of the `extract` route is unavailable.

## How DocExtract behaves (ARCHITECTURE.md §10.4–10.5, D-015, D-029)

- Each route (`classify`, `extract`, `escalate` in `llm.yaml`) is an ordered list of provider/model entries. A
  retryable error is retried on the same entry (1 s, then 3 s); an unavailable entry is skipped for the next one.
- Each entry has a **circuit breaker** shared by all workers (`provider_health`): it opens on an error-rate spike (half of
  at least 10 calls in 60 s) for 60 s, doubling up to 10 minutes while probes keep failing; a half-open breaker lets one
  probe call through.
- When **every** entry is unavailable, the document isn't failed: its job is re-deferred with backoff (30 s … 15 min)
  and its status stays `queued` (`Retry-After: 30` on polls). After 24 hours of waiting it fails with
  `provider_unavailable` and its pages are released. Uploads keep being accepted the whole time.
- Organizations using their own keys (BYO LLM) skip the shared breakers; "keys only" organizations without a working
  key fail at once with `provider_unavailable`.

Rehearsed in CI by `scripts/load-test.sh` ([load-testing.md](load-testing.md)).

## Respond

1. **Which entries?** Operator console → **Operations**: breakers (state, last error class), calls by provider and
   outcome, fallbacks. Grafana: "Circuit breakers", "Errors by class", "Fallbacks". `docextract doctor` pings every
   configured model.
2. **Whose problem?** The provider's status page; error classes: `auth` (our key revoked or out of credit — the
   provider's console), `rate_limited` (our quota — raise it, or spread load across entries), `unavailable` /
   `timeout` (theirs).
3. **One entry down, the fallback serving** (breaker alert only): nothing urgent — results come from the next entry.
   Watch cost (fallbacks may be pricier) and quality (the dashboards' review rate).
4. **Every entry down** (stalled): documents wait, nothing is lost. Communicate (the status page already says it).
   Options while waiting:
   - add or reorder an entry: edit `llm.yaml` (or the `DOCEXTRACT_MODEL_*` variables) and restart workers; an
     `openai_compat` entry can point at any compatible gateway;
   - set a provider's key if one is missing (Cloud: the `operator` secret, then redeploy the services).
5. **A model misbehaves without failing** (wrong JSON, nonsense values, cost explosion): **kill-switch** it in
   Operations — the breaker stays open, skipped in every route, synced to all workers within 5 s, until released
   (D-040). Logged in the operator log.
6. **After recovery**: breakers close on their next successful probe; queued documents resume by themselves (watch the
   queue drain: "Queue depth"). Documents that failed with `provider_unavailable` (outage longer than 24 h) can be
   re-queued: Operations → failures by code → Re-queue (last 24 h; charged like a re-run).

## Afterwards

Note the duration, documents delayed (`docextract_extractions_deferred_total{reason="unavailable"}`) and failed, and
whether a second provider in the route would have avoided it — the shipped routes have three providers each for that
reason.
