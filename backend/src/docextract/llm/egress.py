"""Outbound HTTP to URLs an organization chose for its own LLM key (a `base_url` gateway, M10) — SSRF-safe at every
connection, not only when the URL was saved (§17).

The URL passed the SSRF guard when it was saved, but the SDK would resolve its host again on every call: a name that
later resolves to an internal address (DNS rebinding) would reach the cloud metadata endpoint or the private network.
`GuardedTransport` resolves the host itself for each request, refuses it unless every address passes
`webhooks.ssrf.blocked_reason`, and connects to the first checked address by IP; TLS still verifies the certificate
against the hostname (`sni_hostname`) and the server sees its name in `Host` — the webhook sender's rules (D-032).
No keep-alive (a pooled connection is keyed by IP), no proxy from the environment, no redirects (the SDKs don't follow
them).
"""

from __future__ import annotations

import ipaddress
import ssl

import httpx2

from docextract.webhooks import ssrf
from docextract.webhooks.sender import Resolver


class BlockedEgressError(httpx2.ConnectError):
    """The URL's host resolves to an address organizations may not reach."""


class GuardedTransport(httpx2.AsyncBaseTransport):
    def __init__(
        self,
        *,
        allow_private: bool,
        resolver: Resolver = ssrf.resolve,
        verify: ssl.SSLContext | bool = True,
        inner: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._allow_private = allow_private
        self._resolver = resolver
        self._inner = inner or httpx2.AsyncHTTPTransport(
            verify=verify, trust_env=False, limits=httpx2.Limits(max_keepalive_connections=0)
        )

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        url = request.url
        host = url.host
        port = url.port or (443 if url.scheme == "https" else 80)
        try:
            if url.scheme not in ("https", "http") or (url.scheme == "http" and not self._allow_private):
                raise ssrf.BlockedTargetError(f"{url.scheme}:// isn't allowed; use https://")
            addresses = ssrf.checked_addresses(
                host, await self._resolver(host, port), allow_private=self._allow_private
            )
        except ssrf.BlockedTargetError as exc:
            raise BlockedEgressError(f"blocked: {exc}", request=request) from None
        address = addresses[0]
        literal = _is_ip(host)
        if not literal:
            pinned = f"[{address}]" if isinstance(address, ipaddress.IPv6Address) else str(address)
            request.url = url.copy_with(host=pinned)
            if url.scheme == "https":
                request.extensions = {**request.extensions, "sni_hostname": host}
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


def guarded_client(*, allow_private: bool, resolver: Resolver = ssrf.resolve) -> httpx2.AsyncClient:
    """An httpx2 client for an SDK (`http_client=`) whose every connection goes through `GuardedTransport`."""
    return httpx2.AsyncClient(
        transport=GuardedTransport(allow_private=allow_private, resolver=resolver),
        trust_env=False,
        follow_redirects=False,
        timeout=httpx2.Timeout(60.0, connect=10.0),
    )
