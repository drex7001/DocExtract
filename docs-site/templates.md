# Templates

A template decides what is extracted from a kind of document: the **fields** (and their types), the **rules**
the values must pass, the **instructions** the model reads, the **description** automatic classification
uses, and when a document goes to **review**. Every extraction runs with one exact published version of one
template, and its result follows that template's schema.

Templates are managed on the dashboard's **Templates** page (members with the developer, admin or owner role;
reviewers can look). API clients list them with `GET /v1/templates` and choose one per upload with `template`
(and optionally `template_version`) — see [api.md](api.md).

## Built-in templates

| Key | For | Notable fields | Rules |
|---|---|---|---|
| `invoice` | Supplier invoices and bills requesting payment — the default template | number, dates, vendor, buyer, line items, subtotal, discount, tax, total | lines add up to the subtotal; subtotal − discount + tax = total; quantity × unit price per line (warning); due date not before the issue date |
| `credit_note` | Credit notes and credit memos reducing an earlier invoice | number, date, original invoice number, reason, parties, credited lines, totals | lines add up; subtotal + tax = total; quantity × unit price (warning) |
| `receipt` | Till and payment receipts — already paid | merchant (name, tax id, address, phone), receipt number, date and time, items, subtotal, tax, tip, total, payment method, card's last four digits | lines and totals only as **warnings** (receipt prices often include tax); card digits pattern (warning) |
| `purchase_order` | Purchase orders from a buyer to a supplier | PO number, order and delivery dates, buyer, vendor, ship-to address, payment terms, lines with item code and unit | lines add up; subtotal + tax = total; quantity × unit price (warning); delivery not before the order date |

Built-ins are read-only and are updated with DocExtract (`docextract migrate` publishes a new version when a
built-in changes; documents keep the version they were extracted with). To change one, **duplicate** it.

## Building a template

**New template** starts from a blank template or a copy of any published template; **Duplicate** on a built-in
copies it. Give it a name and a **key** — what API clients send as `template`: lower-case letters, digits and
`_`, starting with a letter, at most 64 characters. The key can't be changed later.

The builder has these tabs:

- **Fields** — the field tree. Each field has a key, a type, *required*, and a description that is sent to the
  model with the schema ("Invoice number or reference as printed"). Groups (objects) hold sub-fields; lists
  (arrays) hold rows of fields (line items) or single values. Fields nest at most three levels deep and a
  template has at most 80 fields in all.
- **Rules** — checks on the extracted values (below).
- **Settings** — name, document type, the **description** (which documents this template is for; automatic
  classification reads it), the **instructions** for the model (at most 2,000 characters), and when a document
  goes to review.
- **Schema** — the portable JSON Schema the models receive, compiled from what you are editing.
- **Test on sample** — run what you are editing on one of your documents (below).
- **Versions** — the published versions; open any of them, or load it back into the editor.

Everything is checked on the server as you type: problems appear above the tabs and next to the field or rule
they concern, and a template with problems can't be saved, published or tested.

### Field types

| Type | Value | Notes |
|---|---|---|
| `string` | text | |
| `number`, `integer`, `money` | numbers | Exact decimals: never rounded through floating point. Money is a plain number without symbol or separators. |
| `date`, `datetime` | `YYYY-MM-DD`, ISO 8601 date-time | Checked to be real dates. |
| `currency` | ISO 4217 code | Upper-cased, checked against ISO 4217. |
| `boolean` | `true` / `false` | |
| `enum` | one of up to 100 listed values | Matched case-insensitively and returned as listed. |
| `object` | a group of fields | |
| `array` | a list of rows (objects) or of single values | Lists of lists aren't supported. |

Every field may come back as `null`: a value that isn't on the document is never invented. A **required** field
that is `null` is reported as `missing_required` (and sends the document to review by default).

### Rules

| Rule | Checks |
|---|---|
| Sum of a list column (`sum_equals`) | A column of a list adds up to a field (line amounts = subtotal), within a tolerance |
| Fields add up (`add_equals`) | Fields add up to another; prefix a field with `−` to subtract. A missing operand counts as 0 |
| Product (`multiply_equals`) | Factors multiply to a target, per row of a list (quantity × unit price = amount) or on top-level fields |
| Date order (`date_order`) | One date is not after another (optionally: not the same day either) |
| Pattern (`regex`) | A text field matches a regular expression |
| Range (`range`) | A number lies between a minimum and/or a maximum |
| Required if (`required_if`) | A field must be present when another one is (optionally: has a given value) |
| One of present (`one_of_present`) | At least one of the fields is present |
| ISO currency (`iso_currency`) | A text field holds an ISO 4217 code |

A rule's **severity** is `error` (the default) or `warning`. Failed errors send the document to review and
trigger escalation to the stronger `escalate` route ([llm.md](llm.md)); warnings are only shown. A rule whose
inputs are missing is skipped. Tolerances and bounds are exact decimals.

**Patterns use RE2 syntax** — the regular-expression engine that matches in time proportional to the text, so no
pattern can make validation hang. RE2 supports the usual classes, groups, alternation, repetition, `(?i)` for
case-insensitive matching and Unicode classes such as `\p{L}`; it has **no backreferences (`\1`) and no
lookarounds (`(?=…)`, `(?<!…)`)**, and `\d` means ASCII digits. A pattern matches anywhere in the value: anchor
it with `^…$` to match the whole value. Patterns are at most 200 characters.

## Drafts, publishing and versions

Edits are saved as a **draft** — one per template, numbered one above the latest version. Nothing uses a draft
except test runs. **Publish** turns the draft into the next version: uploads naming the template use it from
then on, and published versions never change. Each document keeps the exact version it was extracted with,
and API clients can pin one with `template_version`.

If someone else saves, publishes or discards the draft while you are editing, saving tells you so instead of
overwriting their work; reload to continue from theirs. **Discard draft** drops unpublished changes.

**Archive** a template you no longer use: uploads naming it are refused (or go back to the built-in with the
same key, below), it disappears from pickers, and it becomes read-only until restored. Documents already
extracted keep their results. The organization's default template can't be archived — choose another default
first. Templates are never deleted, because documents refer to their versions.

### Replacing a built-in

A template of your organization whose key is a built-in's key — create one by duplicating `invoice` and keeping
the key `invoice` — **replaces** that built-in for your organization once it is published: uploads naming
`invoice` (and the default template, if it is `invoice`) use yours, without changing any integration. Archive
it to go back to the built-in.

## Test on sample

The **Test on sample** tab runs the definition in the editor — saved or not — on one of your organization's
documents (upload a sample on the Upload page first). The run goes through the same steps as an extraction
(page rendering, extraction, validation, escalation) in the background; the result appears in the builder with
its checks and data.

- The document itself is not changed: its results, status, activity and webhooks stay as they were.
- A test is **charged like a re-run**: the document's pages count against your usage (nothing is charged
  when the test fails). The LLM calls are recorded against the test.
- Results are kept for 24 hours, and are deleted at once when the document is deleted or purged by retention.

## Automatic classification

An upload with `template=auto` (or an organization whose default template is *Classify automatically*) is
classified on its first page: the cheap `classify` route chooses among your templates, using each one's name,
document type and **description**. Write descriptions that tell your templates apart — "A purchase order from a
buyer, ordering goods; not an invoice". Templates without a description are described by their instructions.

By default every published template is a candidate. **Settings → Processing → Automatic classification picks
from** narrows that to the templates you choose. When no template fits with enough confidence (60 %), the
document uses the default template, or fails as `not_a_document` — also a processing setting.

## Limits

| | |
|---|---|
| Fields | 80 per template, nested at most 3 levels |
| Enum values | 100 per field, 100 characters each |
| Descriptions | 300 characters (fields, rules, the template) |
| Instructions | 2,000 characters |
| Rules | 50 per template; patterns at most 200 characters |
| Templates | 200 per organization (archived ones included) |

The definition format is JSON Schema-described in `templates/template.schema.json` (Appendix B of the
architecture); built-in definitions live in `templates/builtin/`, and contributions of new built-ins are
welcome ([templates/README.md](../templates/README.md)).
