"""Webhook endpoints (ARCHITECTURE.md §13) arrive in M5. An upload's per-request `webhook_url` is signed
with the organization's default endpoint secret (Appendix A.4), so it is refused while the org has no
default endpoint (D-016) — which, until M5, is every org.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession


async def has_default_endpoint(session: AsyncSession) -> bool:
    return False
