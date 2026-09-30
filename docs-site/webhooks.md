# Webhooks

DocExtract can call your server when an extraction finishes, instead of you polling
`GET /v1/extractions/{id}`. Every request is signed so you can check it came from DocExtract.

## Set up an endpoint

Dashboard → **Webhooks** (M6; until then the internal API `POST /api/internal/org/webhooks`) → add your URL and
pick the events. The response shows the endpoint's **signing secret** (`whsec_…`); you can reveal it again later
(owner, admin or developer; every reveal is in the audit log). Your first endpoint becomes the organization's
**default** endpoint.

Events:

| Event | When |
|---|---|
| `extraction.completed` | Processed, every check passed |
| `extraction.needs_review` | Processed, a person should look (see `review.reasons` when you fetch it) |
| `extraction.failed` | Processing failed (see `error.code` when you fetch it) |
| `extraction.approved` | Approved through the API or the dashboard |
| `webhook.test` | Sent by **Send test event**, whatever the endpoint subscribes to |

## What we send

```http
POST /your/hook HTTP/1.1
Content-Type: application/json
User-Agent: DocExtract-Webhooks/0.1.0
X-DocExtract-Event: extraction.completed
X-DocExtract-Delivery: whd_01M3P1004NEXSRHHS0E2WC7HDA
X-DocExtract-Timestamp: 1790000000
X-DocExtract-Signature: v1=ebfc843e232285c588c552299f74fa8f5079da4c1010854340179580d2538a2a

{"id":"evt_01M3P1004NEXSRHHS0E2WC7HDA","type":"extraction.completed","created_at":"2026-09-22T12:53:20Z",
 "data":{"extraction_id":"ext_01M3P1004NEXSRHHS0E2WC7HDA","status":"completed","metadata":{"erp_batch":"B-771"}}}
```

The event says *what happened*; fetch `GET /v1/extractions/{extraction_id}` for the data. `metadata` is what you
sent with the upload.

Answer with any **2xx** within **10 seconds**. Anything else — another status, a redirect (never followed), a
timeout — is a failure and is retried.

## Verify the signature

`X-DocExtract-Signature` is `v1=` + the hex HMAC-SHA256 of `<timestamp>.<raw body>` with your secret (the whole
`whsec_…` string) as the key. Verify it on the **raw** request body, before parsing it, and reject timestamps more
than 5 minutes from your clock. For 24 hours after you rotate the secret the header carries two signatures,
`v1=<new>,v1=<old>`: accept the request when any of them matches.

**Python**

```python
import hashlib, hmac, time

def verify(secret: str, timestamp: str, signature_header: str, raw_body: bytes) -> bool:
    if abs(time.time() - int(timestamp)) > 300:
        return False
    expected = hmac.new(secret.encode(), timestamp.encode() + b"." + raw_body, hashlib.sha256).hexdigest()
    return any(
        hmac.compare_digest(expected, part.strip()[3:])
        for part in signature_header.split(",")
        if part.strip().startswith("v1=")
    )
```

**Node.js**

```js
import { createHmac, timingSafeEqual } from "node:crypto";

export function verify(secret, timestamp, signatureHeader, rawBody) {
  if (Math.abs(Date.now() / 1000 - Number(timestamp)) > 300) return false;
  const expected = createHmac("sha256", secret).update(`${timestamp}.${rawBody}`).digest();
  return signatureHeader
    .split(",")
    .map((part) => part.trim())
    .filter((part) => part.startsWith("v1="))
    .some((part) => {
      const given = Buffer.from(part.slice(3), "hex");
      return given.length === expected.length && timingSafeEqual(given, expected);
    });
}
```

**PHP**

```php
function verify(string $secret, string $timestamp, string $signatureHeader, string $rawBody): bool {
    if (abs(time() - (int) $timestamp) > 300) return false;
    $expected = hash_hmac('sha256', $timestamp . '.' . $rawBody, $secret);
    foreach (explode(',', $signatureHeader) as $part) {
        $part = trim($part);
        if (str_starts_with($part, 'v1=') && hash_equals($expected, substr($part, 3))) return true;
    }
    return false;
}
```

Test vector — secret `whsec_docextract_reference_vector_0001`, timestamp `1790000000`, and this body (one line,
no trailing newline):

```
{"id":"evt_01M3P1004NEXSRHHS0E2WC7HDA","type":"extraction.completed","created_at":"2026-09-22T12:53:20Z","data":{"extraction_id":"ext_01M3P1004NEXSRHHS0E2WC7HDA","status":"completed","metadata":{"erp_batch":"B-771","amount":12.50}}}
```

→ signature `ebfc843e232285c588c552299f74fa8f5079da4c1010854340179580d2538a2a`. Our Python signer and the Node
code above are both tested against it (`frontend/src/test/webhook-signature.test.ts`). Note `12.50`: sign and
verify the bytes as received; re-serializing parsed JSON changes them.

## Retries and duplicates

A failed attempt is retried after **1 minute, 5 minutes, 30 minutes, 2 hours and 6 hours** (six attempts in all,
about 8.5 hours); after the last one the delivery is marked failed. Delivery is **at least once**: you may see the
same event twice (a retry after a slow 2xx, a resend). Deduplicate on the payload's `id` (`evt_…`), which stays
the same across retries and resends; `X-DocExtract-Delivery` identifies the individual delivery.

An endpoint whose deliveries fail **50 times in a row** (each after all its retries) is disabled, and the audit log
records it. New events are not sent to a disabled endpoint; enable it again in the dashboard (this resets the
count), then resend what you missed from the delivery log.

The delivery log keeps every delivery for 30 days: status, attempts, the last HTTP status and error, the first
1 KB of your response, and the payload. **Resend** sends the same event again.

## Rotating the secret

**Rotate secret** creates a new secret right away. For the next 24 hours requests are signed with both the new and
the previous secret, so you can switch your receiver without rejecting anything.

## Per-upload webhook URL

An upload may carry `webhook_url`: for that extraction, the events your **default endpoint** would receive go to
that URL instead, signed with the default endpoint's secret. Your other endpoints receive their events as usual.
The organization needs a default endpoint first (`400 invalid_webhook_url` otherwise).

## Where we can send (SSRF protection)

Webhook URLs must be `https://`, without credentials. Before every request DocExtract resolves the host and refuses
it if **any** of its addresses is private (10/8, 172.16/12, 192.168/16, unique-local IPv6), loopback, link-local,
shared/CGNAT (100.64/10), multicast, reserved, or a cloud metadata address; IPv4 wrapped in IPv6 counts as IPv4. It
then connects to the address it checked (no second lookup), with the certificate verified for your hostname, and
never follows redirects.

**Self-hosted, receiver on your own network?** Set `DOCEXTRACT_WEBHOOK_ALLOW_PRIVATE_NETWORKS=true` to allow
private and loopback addresses and plain `http://` (for example an ERP at `http://10.0.0.5/hooks`). Cloud metadata
and link-local addresses stay blocked. DocExtract Cloud never allows it.
