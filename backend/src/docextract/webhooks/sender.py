"""One webhook HTTP attempt, SSRF-safe (ARCHITECTURE.md §13, Appendix A.4).

The URL is checked (`ssrf.parse_target`), its host resolved, every address checked, and the request is sent to
the first checked address **by IP**: TLS still verifies the certificate against the hostname (SNI via httpx's
`sni_hostname`) and the receiver sees its hostname in `Host`. There is no second DNS lookup to rebind, no
connection reuse (a pooled connection is keyed by IP and could belong to another hostname on the same host), no
redirect following (a 3xx is a failure), and no proxy from the environment. Timeout 10 s; success = any 2xx.
The first 1 KB of the response body is kept for the delivery log.
"""

from __future__ import annotations

import asyncio
import ipaddress
import ssl
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx

from docextract.webhooks import ssrf

TIMEOUT_S = 10.0
SNIPPET_BYTES = 1024

Resolver = Callable[[str, int], Awaitable[list[ssrf.IPAddress]]]


@dataclass(frozen=True)
class SendResult:
    ok: bool
    status_code: int | None = None
    error: str | None = None
    snippet: str | None = None
    elapsed_ms: int = 0


def _pinned_url(target: ssrf.Target, address: ssrf.IPAddress) -> str:
    host = f"[{address}]" if isinstance(address, ipaddress.IPv6Address) else str(address)
    return f"{target.scheme}://{host}:{target.port}{target.path}"


async def post(
    url: str,
    body: bytes,
    headers: dict[str, str],
    *,
    allow_private: bool,
    timeout_s: float = TIMEOUT_S,
    resolver: Resolver = ssrf.resolve,
    verify: ssl.SSLContext | bool = True,
    transport: httpx.AsyncBaseTransport | None = None,
) -> SendResult:
    started = time.monotonic()

    def done(ok: bool, **fields: object) -> SendResult:
        return SendResult(ok, elapsed_ms=int((time.monotonic() - started) * 1000), **fields)  # type: ignore[arg-type]

    try:
        target = ssrf.parse_target(url, allow_private=allow_private)
        addresses = ssrf.checked_addresses(
            target.host, await resolver(target.host, target.port), allow_private=allow_private
        )
    except ssrf.BlockedTargetError as exc:
        return done(False, error=f"blocked: {exc}")
    extensions = {"sni_hostname": target.host} if target.scheme == "https" and not target.is_ip_literal else {}
    request_headers = {**headers, "Host": target.host_header}
    try:
        async with (
            asyncio.timeout(timeout_s + 1),
            httpx.AsyncClient(
                transport=transport,
                verify=verify,
                trust_env=False,
                follow_redirects=False,
                timeout=httpx.Timeout(timeout_s),
                limits=httpx.Limits(max_keepalive_connections=0),
            ) as client,
        ):
            request = client.build_request(
                "POST", _pinned_url(target, addresses[0]), content=body, headers=request_headers, extensions=extensions
            )
            response = await client.send(request, stream=True)
            try:
                chunks = bytearray()
                async for chunk in response.aiter_bytes():
                    chunks += chunk
                    if len(chunks) >= SNIPPET_BYTES:
                        break
            finally:
                await response.aclose()
    except (TimeoutError, httpx.TimeoutException):
        return done(False, error=f"timed out after {timeout_s:.0f} s")
    except httpx.HTTPError as exc:
        return done(False, error=f"{type(exc).__name__}: {str(exc)[:300] or 'request failed'}")
    snippet = bytes(chunks[:SNIPPET_BYTES]).decode("utf-8", errors="replace")
    status = response.status_code
    if 200 <= status < 300:
        return done(True, status_code=status, snippet=snippet)
    if 300 <= status < 400:
        location = response.headers.get("location", "")
        return done(False, status_code=status, snippet=snippet, error=f"redirect to {location[:200]!r} not followed")
    return done(False, status_code=status, snippet=snippet, error=f"HTTP {status}")
