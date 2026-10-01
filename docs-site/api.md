# Public API quick start

The full reference is served by every instance at **`/docs`** (generated from `openapi/public.json`).
This page covers the workflow and the rules that matter when you integrate.

## 1. Get an API key

Dashboard → **API keys** → create a key (owner, admin or developer role). It is shown once:

- `dx_live_…` keys are the real thing.
- `dx_test_…` keys are processed exactly the same way but are never billed, and are capped at 50 pages per
  day per organization (`403 test_key_limit_reached`).

Scopes: `extractions:write` (upload, approve, delete), `extractions:read` (get, list, usage),
`templates:read`. New keys get all three.

## 2. Upload a document

```sh
curl https://docextract.example.com/v1/extractions \
  -H "Authorization: Bearer $DOCEXTRACT_KEY" \
  -H "Idempotency-Key: erp-batch-771-doc-12" \
  -F file=@acme-0419.pdf \
  -F template=invoice \
  -F 'metadata={"erp_batch": "B-771"}'
```

```json
HTTP/1.1 202 Accepted
Location: /v1/extractions/ext_01JAB3XK9V0Q5W3N7T2H8R4M6P

{"id": "ext_01JAB3XK9V0Q5W3N7T2H8R4M6P", "status": "queued"}
```

| Field | |
|---|---|
| `file` (required) | PDF, JPEG, PNG, WEBP or HEIC; at most 20 MB and 10 pages. The type is detected from the bytes, not the file name. |
| `template` | A template key (`GET /v1/templates`) or `auto` to classify. Default: your organization's default template, initially `invoice`. |
| `template_version` | Pin a published version of `template`. |
| `metadata` | A JSON object up to 4 KB, returned with the result and in webhooks. |
| `webhook_url` | Per-request notification URL: this extraction's events go there instead of your default webhook endpoint, signed with its secret ([webhooks.md](webhooks.md)). Needs a default endpoint. |

## 3. Get the result

```sh
curl https://docextract.example.com/v1/extractions/ext_01JAB3XK9V0Q5W3N7T2H8R4M6P \
  -H "Authorization: Bearer $DOCEXTRACT_KEY"
```

While the status is `queued` or `processing`, the response carries `Retry-After: 3`: poll no faster than
that (or use [webhooks](webhooks.md)). If every LLM provider is down, the document waits in `queued` (nothing is lost) and
`Retry-After` becomes `30`. Final statuses: `completed`, `needs_review` (a human should look: see
`review.reasons`), `approved`, `failed` (see `error.code`).

Processing takes a few seconds per page: pages are rendered, born-digital PDFs are read from their text layer,
scans and photos are straightened (EXIF orientation, rotation detection) and sent as images, and the model's
answer is checked against the template's rules. `document.input_route` says how: `text`, `image` or `mixed`.
`meta.provider` / `meta.model` name the model that produced `data`, and `meta.fallback` is `true` when it
wasn't the first choice.

`review.reasons`: `validation_failed` (an `error` rule failed), `missing_required` (a required field is null),
`review_always` (your organization reviews everything).

| `error.code` of a `failed` extraction | Meaning |
|---|---|
| `pdf_encrypted` | The PDF is password-protected |
| `pdf_corrupt` | The PDF can't be read |
| `too_many_pages` | More than 10 pages |
| `image_unreadable` | The image can't be decoded, or is larger than 60 megapixels |
| `not_a_document` | `template=auto` found no matching template (when your organization chose that behaviour) |
| `extraction_failed` | No model returned a usable answer, or the per-document cost cap was reached first |
| `provider_unavailable` | No LLM provider was reachable for 24 hours |

Failed extractions are never charged.

`data` follows the template's schema. **Money is exact**: amounts are JSON numbers written exactly as
they appear on the document (`12.50` stays `12.50`). Parse them as decimals (Python
`json.loads(body, parse_float=Decimal)`, a decimal library in JavaScript), never as binary floats.

People work on documents in the dashboard too ([dashboard.md](dashboard.md)): a reviewer's saved correction is
returned as `data` as soon as it is saved (before approval), and a **re-run** processes the same extraction again —
it goes back to `queued` with `data: null` and `approved_at: null`, keeps its id and metadata, and fires its
webhooks again when it finishes.

## Other endpoints

| | |
|---|---|
| `GET /v1/extractions` | Newest first; `limit` (≤ 100), `cursor` (the previous page's `next_cursor`), filters `status`, `template`, `created_after`, `created_before`. |
| `POST /v1/extractions/{id}/approve` | Approve a `completed` or `needs_review` extraction, optionally with corrected `{"data": {…}}` (validated against the template; stored as the corrected result). |
| `DELETE /v1/extractions/{id}` | Delete the stored file and results now. |
| `GET /v1/extractions/{id}/pages/{n}` | `302` to a five-minute URL of page `n` as a JPEG (long edge at most 2,000 px), once processing has rendered it; `404` before that. |
| `GET /v1/templates`, `GET /v1/templates/{key}` | Available templates — the built-ins and your organization's published ones ([templates.md](templates.md)); the detail includes the JSON Schema the result matches. |
| `GET /v1/usage` | The current credit period, pages charged in it, the plan's included pages and the remaining balance (`unlimited: true` without billing), and test-key pages today ([billing.md](billing.md)). |

## Retention

Your organization keeps documents for a number of days after upload (Settings → Processing → Retention; 30 by
default, or forever on self-hosted instances). After that the stored file, page images and `data` are deleted:
`GET /v1/extractions/{id}` still answers with the status, template, timestamps and `metadata`, `data` is `null`,
and `purged_at` says when the purge happened (`null` while everything is kept). Page images return `404`.

## Retries and idempotency

Send an `Idempotency-Key` header (any printable ASCII, up to 255 characters) with every upload you might
retry. Within 24 hours:

- the same key with the same file returns the original `202` again (header `Idempotent-Replayed: true`),
  and nothing is uploaded twice;
- the same key with a different file is `409 idempotency_conflict`.

Keys are per organization.

## Rate limits

Per organization, per minute: 120 requests in total, of which at most 30 uploads, plus a separate
600 for `GET /v1/extractions/{id}` so polling never starves your other calls. Requests without a valid
key: 20 per minute per IP address. Every response reports the tightest applicable bucket:

```
RateLimit-Limit: 120
RateLimit-Remaining: 117
RateLimit-Reset: 42        # seconds until the window resets
```

Over the limit: `429 rate_limited` with `Retry-After`. Self-hosters can change the limits
(`DOCEXTRACT_RATE_LIMIT_*_PER_MIN`).

## Errors

Every error has the same shape, and every response carries `X-Request-Id`:

```json
{"error": {"code": "file_too_large", "message": "File exceeds 20 MB.", "request_id": "req_01JAB…"}}
```

| HTTP | Codes |
|---|---|
| 400 | `invalid_request`, `invalid_metadata`, `invalid_webhook_url` |
| 401 | `invalid_api_key` |
| 402 | `insufficient_credits` (Cloud) |
| 403 | `key_revoked`, `insufficient_scope`, `feature_not_in_plan`, `test_key_limit_reached` |
| 404 | `not_found`, `template_not_found` |
| 409 | `idempotency_conflict` |
| 413 | `file_too_large` |
| 415 | `unsupported_file_type` |
| 422 | `too_many_pages` |
| 429 | `rate_limited` |
| 503 | `storage_unavailable` |

Password-protected or damaged PDFs are accepted at upload (with one page reserved) and then fail with
`pdf_encrypted` / `pdf_corrupt` as the extraction's `error.code`; you are not charged for failures.

With billing (DocExtract Cloud, [billing.md](billing.md)): `402 insufficient_credits` carries `pages_required`
and `pages_remaining`; `403 feature_not_in_plan` (`feature`, `plan`) answers `template=auto` without automatic
classification and `webhook_url` without webhooks in the organization's plan. Plans may also set the
organization's rate limits.

## Versioning

The API is versioned in the path (`/v1`). Within v1, changes are additive only: new endpoints, optional
fields, new response fields. Ignore fields you don't know. Breaking changes get a new version, and v1
stays supported for at least 12 months after it.
