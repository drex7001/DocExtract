# Billing, plans and page credits

DocExtract Cloud sells plans with monthly page credits. The plans, the entitlements they grant and the credit
ledger live in the open-source core (`backend/src/docextract/billing/`); the payment provider adapter, Paddle
Billing, is in `ee/` (ARCHITECTURE.md §14, decisions D-018, D-037).

**A self-hosted instance has no billing**: `DOCEXTRACT_BILLING_PROVIDER=none` (the default) limits nothing —
no plans, no credits, every feature on. Nothing a single company needs to run DocExtract for itself is
paywalled.

| `DOCEXTRACT_BILLING_PROVIDER` | Where | What happens |
|---|---|---|
| `none` (default) | self-host | Unlimited. `GET /v1/usage` reports `"unlimited": true`. |
| `fake` | development, E2E | Plans, entitlements and the credit ledger exactly as in the cloud; checkouts complete on a local confirmation page and nothing is charged. Cloud mode refuses it. |
| `paddle` | cloud (`DOCEXTRACT_DEPLOYMENT_MODE=cloud`, ee/) | Paddle Billing is the merchant of record; subscriptions are mirrored from its webhooks. |

## Plans

The plans are defined in `billing/plans.yaml` (replace it with `DOCEXTRACT_PLANS_FILE`) and copied into the
`plans` table by `docextract migrate`. A plan removed from the file is deactivated, never deleted.

| Plan | Price / month | Annual | Included pages / month | Top-up pack | Limits | Features |
|---|---|---|---|---|---|---|
| Free | $0 | — | 50 | — | 1 member, built-ins only, 7-day retention, 2 at a time | — |
| Starter | $19 | $190 | 1,000 | 1,000 for $20 | 3 members, 3 custom templates, 30 days, 5 at a time | custom templates, webhooks |
| Growth | $79 | $790 | 5,000 | 5,000 for $75 | 10 members, unlimited templates, 90 days, 10 at a time | + automatic classification |
| Scale | $299 | $2,990 | 25,000 | 25,000 for $280 | 25 members, 180 days, 25 at a time | + your own storage bucket, priority processing |
| Enterprise | from $1,000 | contract | set per contract | — | set per contract | + your own LLM keys, SAML SSO, SCIM, audit-log export, custom roles |

- Every organization starts on **Free**. One person may own one Free organization; signing up is limited to
  10 accounts a day per IP address.
- **Annual plans** (two months free) get their included pages **every month**, on the subscription's monthly
  anniversary.
- **Enterprise** is set by an operator, with overrides on top of the plan (`organizations.plan_overrides`:
  `included_pages`, `limits` merged key by key — a null limit is unlimited —, `features`, `monthly_price_usd`).
- `limits` may also set `requests_per_min` / `uploads_per_min` for the `/v1` rate limits.

What a plan doesn't include is refused with `403 feature_not_in_plan` (`feature`, `plan`); a limit with `403
plan_limit_reached` (`limit_name`, `limit`, `used`, `plan`). In the dashboard the matching buttons are greyed out
with a link to Billing. Concretely:

| Feature / limit | Checked when |
|---|---|
| `custom_templates`, `custom_templates` limit | creating, duplicating or restoring a template (archived ones don't count) |
| `webhooks` | adding or re-enabling an endpoint; `webhook_url` on an upload. Existing endpoints keep delivering after a downgrade. |
| `auto_classify` | `template=auto` on an upload or re-run; `auto` as the default template; choosing classification candidates. An `auto` default kept from a bigger plan falls back to the built-in default. |
| `members` | inviting (members + pending invitations) and accepting an invitation |
| `retention_days` | choosing a retention period; the hourly purge uses the shorter of the chosen period and the plan's |
| `concurrency` | the pipeline's per-organization slots |
| `priority_queue` | uploads and re-runs are queued with a higher priority |
| `byo_storage` | saving an organization's own bucket (Settings → Storage) |
| `byo_llm` | using the organization's own LLM keys (keys can be saved on any plan, ready for the add-on) |
| `sso`, `scim`, `audit_export`, `custom_roles` | the Enterprise features (cloud mode with `ee/`) |

## The BYO-LLM add-on

`addons.byo_llm` in `plans.yaml`: an organization on a paid self-serve plan that brings its own LLM keys (Settings →
LLM keys) pays `discount_percent` (40 %) less for the plan and its top-ups — it pays the provider for the tokens
instead. Turning it on (Billing → Add-ons, owners) needs at least one saved key; from then on the organization has
`byo_llm` and its documents use **only** its own keys (a route none of them covers fails with
`provider_unavailable`). The feature applies at once; the price from the next renewal.

With Paddle the add-on is a discount on the subscription: create a percentage discount in Paddle (recurring, for
subscriptions and transactions) and set its id as `DOCEXTRACT_PADDLE_DISCOUNT_BYO_LLM` where the API runs. The
subscription's discount is mirrored from Paddle's webhooks (`subscriptions.addons`), so turning it off in Paddle
turns the add-on off here too. The operator console counts it in MRR (Growth $79 → $47.40).

## Page credits

Credits are kept in an append-only ledger (`credit_ledger`; the app's database role can't update or delete
rows). They arrive in *lots*:

- **Included pages** — granted at the start of each credit period (a monthly subscription's billing period, else
  monthly from the subscription start or the organization's creation). They don't roll over: a new period's
  grant expires what the previous one left. They stay usable one day past the period end, in case the renewal
  arrives late.
- **Top-ups** — bought on a paid plan; valid 12 months.
- **Adjustments** — by an operator; never expire.

Reservations take pages from the lot that expires first. Per document (§14.4):

1. Upload → `reserve` the page count (images: 1). Not enough → `402 insufficient_credits` with
   `pages_required` and `pages_remaining`; nothing is stored.
2. Finished (`completed` / `needs_review`) → `commit`.
3. Failed (any failure code), or deleted before it finished → `release`: **failures are never charged**.
4. A re-run reserves again for its own run; a template test run reserves against the test. Escalation and
   provider fallback are never charged.

Reservations of one organization are serialized by locking its `org_credit_locks` row, so concurrent uploads
can't overdraw. `GET /v1/usage` reports the current credit period, the pages charged in it, the plan's
included pages and the remaining balance.

### Scheduled checks

| Task | When | |
|---|---|---|
| `billing.sweep_credits` | hourly at :07 | grants each organization's current period (Free's monthly pages), expires what expired |
| `billing.check_ledger` | daily 02:15 UTC | reports negative balances without an adjustment and reservations neither committed nor released within 25 h (log `credit_ledger_violation`, metric `docextract_credit_ledger_violations{kind}`) |
| `billing.reconcile` | daily 03:45 UTC | re-reads the provider's subscriptions and fixes drift |

## Changing plans

- **Upgrades apply at once**: Paddle charges the prorated difference (`prorated_immediately`; refused if the
  payment fails), and the extra included pages for the rest of the period are granted, prorated. Upgrading,
  downgrading and upgrading again in one period doesn't grant twice.
- **Downgrades apply at the next renewal**: Paddle bills the smaller plan from the next period
  (`full_next_billing_period`); until then the current plan, its limits and its pages stay (shown as a
  scheduled change). Nothing is refunded.
- **Cancellation** takes effect at the end of the period; the organization then returns to Free and what is
  left of the plan's pages expires. Top-up pages stay valid. "Keep my plan" undoes a scheduled cancellation.

## Paddle (cloud)

Settings (cloud mode only; `docextract doctor` checks them):

| Variable | |
|---|---|
| `DOCEXTRACT_BILLING_PROVIDER=paddle` | |
| `DOCEXTRACT_PADDLE_ENVIRONMENT` | `sandbox` (default) or `production` |
| `DOCEXTRACT_PADDLE_API_KEY` | server-side API key |
| `DOCEXTRACT_PADDLE_WEBHOOK_SECRET` | the notification destination's secret key |
| `DOCEXTRACT_PADDLE_CLIENT_TOKEN` | the client-side token Paddle.js uses (public) |
| `DOCEXTRACT_PADDLE_PRICE_<PLAN>_MONTHLY` / `_ANNUAL` / `_TOPUP` | price ids (`pri_…`) for STARTER, GROWTH, SCALE — set them where `docextract migrate` runs, then migrate again |

In Paddle:

1. Create a product per plan with a monthly and an annual recurring price, and a one-time price for each
   top-up pack.
2. **Checkout settings → default payment link**: `https://<your host>/billing/checkout`, and approve the domain.
   That page (served by ee/) loads Paddle.js under its own Content-Security-Policy and opens the payment form
   for the transaction in `_ptxn`; the dashboard's strict CSP is unchanged.
3. **Notifications**: a destination at `https://<your host>/billing/webhooks/paddle` for `subscription.*` and
   `transaction.completed`; put its secret in `DOCEXTRACT_PADDLE_WEBHOOK_SECRET`.

How it fits together: a checkout creates a Paddle transaction with the organization in `custom_data`
(`organization_id: org_…`); Paddle copies it to the subscription. Webhooks are verified (`Paddle-Signature:
ts=…;h1=…`, HMAC-SHA256 of `ts:body`, ±5 minutes, any `h1` of a secret rotation), stored once in
`billing_events` (the event id is unique; duplicates and concurrent deliveries are applied once) and mirrored
into `subscriptions`, the organization's plan and the ledger in the same transaction. Older subscription
snapshots than the stored one are ignored, so out-of-order deliveries are harmless. The app never trusts the
checkout's redirect: the Billing page waits for the webhook.

Reference signature vector (Python):

```python
import hashlib, hmac
secret, ts, body = "pdl_ntfset_01h_test_secret", 1700000000, b'{"event_id":"evt_1"}'
print(f"ts={ts};h1=" + hmac.new(secret.encode(), f"{ts}:".encode() + body, hashlib.sha256).hexdigest())
```

## The fake provider

`DOCEXTRACT_BILLING_PROVIDER=fake` makes the whole flow testable without a payment account: the Billing page's
checkout and top-up buttons lead to `/billing/fake/checkout`, a local page whose **Pay** button feeds the same
event path as a Paddle webhook. Plan changes and cancellations answer at once. Try it on the dev stack:

```sh
DOCEXTRACT_BILLING_PROVIDER=fake docker compose up -d --wait app
```

The Playwright suite runs a second server with it (`frontend/e2e/billing.spec.ts`).
