# The operator console

`/admin` is for the people who run a DocExtract instance — the platform admins (`docextract create-admin`
creates one; `users.is_platform_admin`). Everyone else gets "not found", in the dashboard and from the API
(`/api/internal/admin/*`). A platform admin has **no implicit access** to any organization: what they see here
is aggregated, and looking inside an organization is an explicit, audited, read-only visit (ARCHITECTURE.md
§15.2, decisions D-039, D-040).

The console reads across organizations with the admin database role, so the API process needs
`DOCEXTRACT_ADMIN_DATABASE_URL` (the Compose files set it); without it the console answers `503
admin_database_unavailable`. Every change it makes goes through the normal app role, inside the organization's
own tenant transaction, exactly like the product's own code.

A platform admin who belongs to no organization lands on the console after signing in; the header links to it
otherwise.

## Edition and licence

The top of the console shows the edition (community, enterprise, cloud) and, with an Enterprise licence, its holder,
seats used against seats, expiry and warnings ([licensing.md](licensing.md)).

## Business

| Figure | How it is computed |
|---|---|
| MRR | Every organization's plan at its monthly value: a monthly subscription at its price, an annual one at the annual price ÷ 12, a plan set by an operator at its `monthly_price_usd` override (else its list price). Free counts 0. |
| Organizations by plan | Organizations without a plan are on Free. |
| Active subscriptions | Subscriptions that are active, trialing or past due. |
| Churn, 30 days | Subscriptions canceled in the last 30 days ÷ (active + those canceled). |
| Free → paid, 30 days | Of the organizations created in the last 30 days, how many subscribed (there are no trials: Free is the trial). |
| Top organizations by pages | Pages processed in the last 30 days (`usage_daily`). |
| Margin per organization | 30 days: the plan's monthly value plus top-ups bought, against LLM cost (`usage_daily.llm_cost_usd`). **Check** when the cost passes half the revenue, or there is cost without revenue (Free). |

## Operations

Refreshed every 15 seconds.

| Figure | |
|---|---|
| Queue | Per queue: jobs ready now, scheduled for later (retries, provider waits), running, and how long the oldest ready job has waited. |
| Jobs | Jobs finished per minute over the last 10 minutes. |
| LLM spend today | Against the average of the previous 7 days; **Spike** above twice it. |
| Webhooks, 24 h | Delivered, failed (every retry exhausted), still retrying. |
| Providers | The last hour of LLM calls per model (calls, errors, fallbacks, p50 / p95 latency), the 24-hour fallback rate, and every circuit breaker that has opened or been forced. |
| Failures, 24 h | Failed documents by failure code. |

## Tools

Every tool is audited twice over: in the **organization's own audit log** (its owners and admins see that an
operator looked or changed something, with the operator's email) and in the console's **operator log**, which
lists every `operator.*` action. The kill-switch concerns no organization and is in the operator log only.

| Tool | |
|---|---|
| **View as operator** | Opens the organization's dashboard read-only from this browser for one hour: everything can be looked at, every change is refused (`403 read_only`), a banner says so, and **Stop viewing** ends it early. Audited when it starts and when it is stopped. |
| **Adjust credits** | Adds or takes page credits with a note the organization sees in its credit history (an `adjust` ledger entry; added pages never expire). Only with billing. |
| **Plan** | Sets the organization's plan — any plan, also Enterprise — and its overrides: `included_pages`, `limits` (members, custom_templates, retention_days, concurrency, requests_per_min, uploads_per_min; null = unlimited), `features` (replaces the plan's), `monthly_price_usd` (for MRR). A paying organization's next subscription event sets the plan it pays for again; the overrides stay. |
| **Re-queue** | Processes failed documents again — one organization's (last 7 days) or, after an outage, every organization's with one failure code (last 24 hours) — each as a new run with the same template and route. Pages are reserved like a re-run and released if it fails again; documents whose file is gone are skipped. |
| **Verified domains** | Verifies an email domain for the organization by hand — for internal domains without public DNS on a self-hosted instance (Enterprise; [sso.md](sso.md)). Audited as `operator.domain_verified`. |
| **Force open** | The provider kill-switch: every worker skips that model in every route within 5 seconds, until **Release**. Documents fall back to the next route entry, or wait for a provider like during an outage. |

## For customers

What the customer's dashboard shows from this: in **Settings → Audit log**, entries such as
`operator.impersonation_started` (with the operator's email and until when), `operator.credits_adjusted`,
`operator.plan_changed`, `operator.extraction_requeued`; and adjustments in **Billing → Credit history** with
their note.
