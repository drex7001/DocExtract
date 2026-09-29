"""Object storage (ARCHITECTURE.md §8): the `BlobStore` interface, the local and obstore backends,
the key layout, and `/files/<token>` for signed local downloads.

`open_blob_store(settings)` returns the platform store selected by `DOCEXTRACT_STORAGE_URL`.
Per-organization BYO buckets (§8.3) arrive in M10 behind the same interface.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

from docextract.config import Settings
from docextract.security.tokens import Signer
from docextract.storage.base import BlobStore
from docextract.storage.local_store import LocalBlobStore
from docextract.storage.obstore_store import OBJECT_STORE_SCHEMES, ObjectBlobStore, endpoint_option

__all__ = ["BlobStore", "files_signer", "open_blob_store", "storage_image_origins"]

# Where presigned URLs point when no endpoint is configured (CSP img-src for the review UI).
_DEFAULT_ORIGINS = {
    "s3": "https://*.amazonaws.com",
    "gs": "https://storage.googleapis.com",
    "az": "https://*.blob.core.windows.net",
}


def files_signer(settings: Settings) -> Signer:
    return Signer(settings.secret_key.get_secret_value(), "files")


def open_blob_store(settings: Settings) -> BlobStore:
    parts = urlsplit(settings.storage_url)
    if parts.scheme == "file":
        return LocalBlobStore(Path(parts.path), signer=files_signer(settings), public_origin=settings.public_origin)
    if parts.scheme in OBJECT_STORE_SCHEMES:
        return ObjectBlobStore(
            settings.storage_url, settings.storage_options_json, public_endpoint=settings.storage_public_endpoint
        )
    raise ValueError(f"unsupported storage URL scheme {parts.scheme!r}")  # Settings validation prevents this


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def storage_image_origins(settings: Settings) -> list[str]:
    """Origins the SPA loads signed page images from, for the CSP `img-src` directive. Local storage
    serves them from `/files` on the app's own origin."""
    scheme = urlsplit(settings.storage_url).scheme
    if scheme not in OBJECT_STORE_SCHEMES:
        return []
    endpoint = settings.storage_public_endpoint or endpoint_option(scheme, settings.storage_options_json)
    return [_origin(endpoint)] if endpoint else [_DEFAULT_ORIGINS[scheme]]
