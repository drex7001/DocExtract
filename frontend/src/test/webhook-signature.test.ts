// A second, independent implementation of the webhook signature (ARCHITECTURE.md Appendix A.4), in Node:
// the receiver code published in docs-site/webhooks.md. The backend test test_webhook_signing.py checks
// the Python signer against the same vector, so both sides agree byte for byte.
import { createHmac, timingSafeEqual } from "node:crypto";
import { describe, expect, it } from "vitest";

const secret = "whsec_docextract_reference_vector_0001";
const timestamp = "1790000000";
const body =
  '{"id":"evt_01M3P1004NEXSRHHS0E2WC7HDA","type":"extraction.completed","created_at":"2026-09-22T12:53:20Z",' +
  '"data":{"extraction_id":"ext_01M3P1004NEXSRHHS0E2WC7HDA","status":"completed","metadata":{"erp_batch":"B-771","amount":12.50}}}';
const expected = "ebfc843e232285c588c552299f74fa8f5079da4c1010854340179580d2538a2a";

function verify(
  headerSecret: string,
  ts: string,
  header: string,
  rawBody: string,
  now: number,
): boolean {
  if (Math.abs(now - Number(ts)) > 300) return false;
  const mine = createHmac("sha256", headerSecret).update(`${ts}.${rawBody}`).digest();
  return header
    .split(",")
    .map((part) => part.trim())
    .filter((part) => part.startsWith("v1="))
    .some((part) => {
      const theirs = Buffer.from(part.slice(3), "hex");
      return theirs.length === mine.length && timingSafeEqual(theirs, mine);
    });
}

describe("webhook signature reference vector", () => {
  it("matches the backend signer", () => {
    const signature = createHmac("sha256", secret).update(`${timestamp}.${body}`).digest("hex");
    expect(signature).toBe(expected);
  });

  it("verifies like a receiver: any v1 signature, fresh timestamp, exact body", () => {
    const now = Number(timestamp) + 60;
    expect(verify(secret, timestamp, `v1=${expected}`, body, now)).toBe(true);
    expect(verify(secret, timestamp, `v1=${"0".repeat(64)},v1=${expected}`, body, now)).toBe(true); // rotation overlap
    expect(verify(secret, timestamp, `v1=${expected}`, body.replace("12.50", "12.5"), now)).toBe(
      false,
    );
    expect(verify(secret, timestamp, `v1=${expected}`, body, Number(timestamp) + 301)).toBe(false);
    expect(verify("whsec_other", timestamp, `v1=${expected}`, body, now)).toBe(false);
  });
});
