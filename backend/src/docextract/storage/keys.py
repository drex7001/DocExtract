"""Object key layout (ARCHITECTURE.md §8.3), identical for every backend and for BYO buckets:

    org_<orgId>/ext_<extId>/original.<ext>
    org_<orgId>/ext_<extId>/pages/p001.jpg
    org_<orgId>/ext_<extId>/text/p001.txt

IDs are the public (prefixed Crockford base32) forms, so a key names the same thing the API does.
"""

from __future__ import annotations

import uuid

from docextract.ids import encode_public_id


def extraction_prefix(org_id: uuid.UUID, extraction_id: uuid.UUID) -> str:
    return f"{encode_public_id('org', org_id)}/{encode_public_id('ext', extraction_id)}/"


def original_key(org_id: uuid.UUID, extraction_id: uuid.UUID, extension: str) -> str:
    return f"{extraction_prefix(org_id, extraction_id)}original.{extension}"


def page_image_key(org_id: uuid.UUID, extraction_id: uuid.UUID, page: int) -> str:
    return f"{extraction_prefix(org_id, extraction_id)}pages/p{page:03d}.jpg"


def page_text_key(org_id: uuid.UUID, extraction_id: uuid.UUID, page: int) -> str:
    return f"{extraction_prefix(org_id, extraction_id)}text/p{page:03d}.txt"
