"""Webhook signing (Appendix A.4) against a fixed vector that the Node reference implementation
(frontend/src/test/webhook-signature.test.ts) and an independent HMAC computation also check."""

from __future__ import annotations

import hashlib
import hmac

from docextract.webhooks.signing import SECRET_PREFIX, new_secret, signature, signature_header, verify

SECRET = "whsec_docextract_reference_vector_0001"
TIMESTAMP = 1790000000
BODY = (
    b'{"id":"evt_01M3P1004NEXSRHHS0E2WC7HDA","type":"extraction.completed","created_at":"2026-09-22T12:53:20Z",'
    b'"data":{"extraction_id":"ext_01M3P1004NEXSRHHS0E2WC7HDA","status":"completed",'
    b'"metadata":{"erp_batch":"B-771","amount":12.50}}}'
)
EXPECTED = "ebfc843e232285c588c552299f74fa8f5079da4c1010854340179580d2538a2a"


def test_the_signer_matches_the_reference_vector() -> None:
    assert signature(SECRET, TIMESTAMP, BODY) == EXPECTED
    independent = hmac.new(SECRET.encode(), f"{TIMESTAMP}.".encode() + BODY, hashlib.sha256).hexdigest()
    assert independent == EXPECTED
    assert signature_header([SECRET], TIMESTAMP, BODY) == f"v1={EXPECTED}"


def test_rotation_overlap_sends_both_signatures() -> None:
    header = signature_header([SECRET, "whsec_old"], TIMESTAMP, BODY)
    assert header == f"v1={EXPECTED},v1={signature('whsec_old', TIMESTAMP, BODY)}"
    now = TIMESTAMP + 10
    assert verify(SECRET, timestamp=str(TIMESTAMP), signatures=header, body=BODY, now=now)
    assert verify("whsec_old", timestamp=str(TIMESTAMP), signatures=header, body=BODY, now=now)


def test_the_reference_receiver_rejects_tampering_and_stale_requests() -> None:
    header = f"v1={EXPECTED}"
    assert verify(SECRET, timestamp=str(TIMESTAMP), signatures=header, body=BODY, now=TIMESTAMP + 300)
    assert not verify(SECRET, timestamp=str(TIMESTAMP), signatures=header, body=BODY, now=TIMESTAMP + 301)
    assert not verify(SECRET, timestamp=str(TIMESTAMP), signatures=header, body=BODY + b" ", now=TIMESTAMP)
    assert not verify("whsec_wrong", timestamp=str(TIMESTAMP), signatures=header, body=BODY, now=TIMESTAMP)
    assert not verify(SECRET, timestamp="yesterday", signatures=header, body=BODY, now=TIMESTAMP)
    assert not verify(SECRET, timestamp=str(TIMESTAMP), signatures=EXPECTED, body=BODY, now=TIMESTAMP)  # no v1=
    # The timestamp is signed: moving it invalidates the signature.
    assert not verify(SECRET, timestamp=str(TIMESTAMP + 1), signatures=header, body=BODY, now=TIMESTAMP)


def test_secrets_are_random_and_prefixed() -> None:
    first, second = new_secret(), new_secret()
    assert first != second
    assert first.startswith(SECRET_PREFIX)
    assert len(first) == len(SECRET_PREFIX) + 43  # 32 random bytes, base64url without padding
