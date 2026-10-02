# The dashboard

Every organization member signs in at the instance's address and works in `/o/<organization>`. What each role
may do is in [roles.md](roles.md); sections a role can't use are not shown.

| Section | What it's for |
|---|---|
| Overview | This period's documents and pages (against the plan and credits with billing), the auto-completion and failure rates, the median and 95th-percentile processing time, the 30-day trend, what is waiting for review |
| Documents | Every document from the API and the dashboard: filters, search, CSV/XLSX export |
| Review queue | Documents that need a person, oldest first |
| Upload | Try documents and watch them process |
| Templates | Built-ins and your own templates, the builder ([templates.md](templates.md)) |
| Quality | How often reviewers correct each template's fields, the most corrected fields, the daily trend |
| Usage | Documents and pages per day, by API key, template and source, with a CSV export |
| API keys | Keys for the public API (developers, admins, owners) |
| Webhooks | Endpoints, signing secrets, test events and the delivery log ([webhooks.md](webhooks.md)) |
| Settings | Organization, members and invitations, processing, retention, audit log |

A yellow banner at the top means **no LLM provider is configured**: documents are answered by the built-in Fake
provider, which knows only the sample documents in `eval/seed/` and returns empty results for anything else. Set a
provider key and restart ([llm.md](llm.md)).

## Reviewing a document

A document needs review when an `error` rule of its template fails, a required field is missing, or the
organization reviews everything (Settings → Processing). The review screen shows:

- **Pages** on the left — zoom, rotate, and thumbnails for multi-page documents.
- **Data** on the right: the template's checks (failing first) and a form generated from the template — nested
  objects as groups, line items as an editable grid (add and remove rows). Fields a failing check points at are
  outlined in red with the reason underneath. Every edit is checked on the server by the same rules engine the
  pipeline uses, a moment after you stop typing.
- **Changes**: the model's raw output, the validated result, the saved correction and your unsaved edits side by
  side; only fields that differ, unless you ask for all.
- **JSON**: the data exactly as `GET /v1/extractions/{id}` returns it (amounts are numbers with their printed digits).
- **Activity**: upload, every model call (provider, model, latency, cost, fallbacks), results, corrections,
  approvals, re-runs and webhook deliveries.

**Save** stores your data as the corrected result without approving it; the public API already returns it as
`data`. **Approve** (or **Save and approve**) finishes the document: status `approved`, the `extraction.approved`
webhook fires, and the fields you changed count towards the correction statistics. Approved documents are read
only; re-run one to process it again.

Amounts are never converted to floating point anywhere on the way: the dashboard receives and sends them as
decimal strings, so `12.50` stays `12.50`.

### Keyboard

| Key | Where | Does |
|---|---|---|
| `J` / `K` | Review queue, and a document opened from it | Next / previous |
| `Enter` | Review queue | Open the highlighted document |
| `A` | Document | Approve (with your edits), then — from the queue — go to the next one |
| `E` | Document | Jump to the first failing field |

Shortcuts don't fire while you are typing in a field: press `Esc` or click outside it first.

### Re-running

**Re-run** processes the same document again as a new *run*, optionally with another template, another
published version, or directly on the stronger `escalate` route (when one is configured). Its pages are charged
again. While it runs the document is `queued` / `processing` for the API too (`data` is `null` until the new result
is in), then its webhooks fire again. The previous run's results — and corrections made to them — stay in the
history (Changes, Activity).

A document whose files were removed by the retention period can't be re-run.

## Uploading from the dashboard

Upload takes the same files as the API (PDF, JPEG, PNG, WEBP, HEIC; up to 20 MB and 10 pages), with a template
(or the organization's default, or automatic classification) and optional metadata. Dashboard uploads are live
uploads — charged like API uploads and counted against the organization's upload rate limit — and show `source`
`dashboard` in the documents list.

## Exporting

**CSV** or **XLSX** from the documents page: the selected documents, or every document matching the filters
(at most 10,000 per export — narrow the filters for more). One row per document: id, status, template and version,
file name, source, pages, review reasons, failure code and the timestamps (UTC), then the data flattened to dotted
columns (`vendor.name`). The columns are the union of the fields of every template in the export.

- **CSV** (UTF-8 with a byte-order mark, so spreadsheet apps detect the encoding): arrays such as line items are a
  JSON cell. Amounts are written exactly as stored. Text that starts with `=`, `+`, `-`, `@`, a tab or a carriage
  return gets a leading `'` so spreadsheet apps don't run it as a formula.
- **XLSX**: a *Documents* sheet plus one sheet per array of objects (`line_items`: one row per item with the
  document id and position). Amounts are spreadsheet numbers — Excel stores numbers as binary floating point,
  exact for amounts up to 15 significant digits; use the CSV (or the API) when you need every digit of larger
  values. Text is always stored as text, never as a formula.

Exports are recorded in the audit log.

## Quality and usage

**Quality** shows how often reviewers correct what was extracted: per template, the values extracted (one per
field per finished run) and how many approvals changed them, with each field on request; the ten most corrected
fields (with at least five extractions) — where a template's descriptions or rules deserve work —; and the share
corrected per day. Over the last 7, 30 or 90 days.

**Usage** shows documents and pages processed per day and by API key (dashboard uploads have none), template and
source (API, dashboard, template tests), over the last 7 to 365 days; **CSV** downloads it, one row per day and
key / template / source. A re-run counts again. Pages billed against credits are on the Billing page.

The overview's **processing time** is the time from upload (or re-run) to the result, as the median and the 95th
percentile of the period, rounded up to the next step of 2, 4 … 60, 90 s, 2, 3, 5, 10, 30 and 60 minutes.

These pages read daily rollups written when each document finishes; an hourly task fills in any day that has none
(for example documents finished before an upgrade), from the documents themselves.

## Templates

The **Templates** page lists your organization's templates and the built-in gallery (invoice, credit note,
receipt, purchase order). Developers, admins and owners create templates, duplicate built-ins, edit fields and
rules in the builder, test a draft on one of your documents, and publish versions; reviewers can look. Owners
and admins can make a published template the default. See [templates.md](templates.md).

## Settings

**Processing** (owners and admins):

| Setting | |
|---|---|
| Default template | Used when an upload names no template (`auto`: classify) |
| Review | When validation fails or a required field is missing (default), always, or never |
| Escalation | Retry on the `escalate` route when an `error` rule fails, keeping the better answer (not charged) |
| Automatic classification picks from | Every published template, or only the ones you tick ([templates.md](templates.md#automatic-classification)) |
| Automatic classification finds no template | Use the default template, or fail with `not_a_document` |

**Retention**: the uploaded file, page images and extracted data are deleted this many days after upload —
30 by default, 1 to 3,650 (with billing, at most the plan's retention: Free 7 days … Scale 180). Self-hosted
instances without billing may keep documents forever. A purge runs every hour; the
document's status, dates, metadata and usage stay, and the API reports `purged_at`
([api.md](api.md#retention)).

**Members**: owners and admins invite people by email with a role, change roles and remove members (only owners
grant or remove the owner role; an organization always keeps one owner). Everyone can leave.

**Roles**: the permission matrix; with Enterprise, the organization's custom roles ([roles.md](roles.md)).

**Security** (owners and admins): require two-factor authentication for every member; with Enterprise, verified
email domains, SAML single sign-on ([sso.md](sso.md)) and SCIM provisioning ([scim.md](scim.md)).

**Storage** (owners and admins): keep new documents in your own S3, GCS or Azure bucket — tested (write, read back,
delete) before it is saved ([storage.md](storage.md#your-organizations-own-bucket)).

**LLM keys** (owners and admins): your own OpenAI, Anthropic or Gemini keys, each tested before it is saved, and
"use only our keys" ([llm.md](llm.md#your-organizations-own-keys)).

**Audit log** (owners and admins): changes to members, invitations, roles, API keys, webhooks, settings, storage,
LLM keys and SSO; approvals, corrections, re-runs, deletions and exports; webhook secret reveals. With Enterprise,
**Export** downloads a date range as CSV or JSON Lines.

## Billing

On instances with billing (DocExtract Cloud; `DOCEXTRACT_BILLING_PROVIDER=fake` to try it), **Billing** shows
owners and admins the plan and its renewal date, the page credits left with what they are made of (the plan's
included pages, top-ups, adjustments, each with its expiry), the pages used this credit period, the plans for
sale (monthly or annually) and the credit history — every reservation, charge, release, grant and expiry, linked
to its document. Owners subscribe, buy top-up packs, upgrade (at once, prorated) or downgrade (at the next
renewal), cancel or keep the plan, and open the payment provider's portal for the payment method and invoices.

**Add-ons**: the BYO-LLM add-on — documents are processed only with the organization's own LLM keys, and the plan
and its top-ups cost 40 % less from the next renewal ([billing.md](billing.md#the-byo-llm-add-on)).

When something isn't in the plan, its button is greyed out with a link to Billing; uploads, re-runs and template
tests refused for lack of credits (`402`) link there too. Reviewers and developers are asked to contact an
owner. See [billing.md](billing.md).
