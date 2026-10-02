"""Public keys whose signatures this build accepts on licence keys (key id → raw Ed25519 public key, base64).

Rotation: generate a new pair (`python -m docextract_ee.licensing keygen`), add its line here, issue new licences
with it, and remove the old line once every licence signed with it has expired.
"""

from __future__ import annotations

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from docextract_ee.licensing.token import public_key_from_b64

TRUSTED_PUBLIC_KEYS: dict[str, str] = {
    # Created 2026-10-02; the private key is held by the maintainers, never in the repository.
    "0b5650bf6ff0e14f": "0NlCgWB1+R1tg8sLQF1YCIW3Bd8oCsOg4IPccO8/dio=",
}


def trusted_keys() -> dict[str, Ed25519PublicKey]:
    return {kid: public_key_from_b64(value) for kid, value in TRUSTED_PUBLIC_KEYS.items()}
