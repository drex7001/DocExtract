"""SSRF guard for webhook targets (ARCHITECTURE.md §13, §17; D-031).

A target URL must be `https://` without credentials. Its host is resolved and **every** address it resolves to
must be allowed — a mixed answer (one public, one private record) is refused — and the sender then connects to
that checked address itself (no second lookup, so DNS rebinding can't swap it).

Never allowed: cloud-metadata addresses (AWS/GCP/Azure IMDS, ECS task metadata, Alibaba), link-local,
unspecified, multicast, broadcast and reserved addresses. Allowed only with `DOCEXTRACT_WEBHOOK_ALLOW_PRIVATE_NETWORKS`
(self-host; cloud refuses it): private (RFC 1918, unique-local), loopback, CGNAT / shared (100.64.0.0/10) and other
non-global addresses, and plain `http://`. IPv4 embedded in IPv6 (mapped, 6to4, Teredo, NAT64) is checked as IPv4.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urlsplit

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

METADATA_NETWORKS = tuple(
    ipaddress.ip_network(network)
    for network in (
        "169.254.169.254/32",  # AWS, GCP, Azure, OpenStack instance metadata
        "169.254.170.2/32",  # AWS ECS task metadata
        "100.100.100.200/32",  # Alibaba Cloud metadata
        "fd00:ec2::254/128",  # AWS IMDS over IPv6
    )
)
NAT64 = ipaddress.ip_network("64:ff9b::/96")
RESOLVE_TIMEOUT_S = 5.0
PRIVATE_HINT = (
    "set DOCEXTRACT_WEBHOOK_ALLOW_PRIVATE_NETWORKS=true to allow internal receivers on a self-hosted instance"
)


class BlockedTargetError(ValueError):
    """The URL or an address it resolves to may not receive webhooks."""


@dataclass(frozen=True)
class Target:
    scheme: str
    host: str  # hostname or IP literal, without brackets
    port: int
    path: str  # path + query, as sent
    host_header: str  # what the receiver sees in `Host`
    is_ip_literal: bool


def _embedded_ipv4(ip: IPAddress) -> ipaddress.IPv4Address | None:
    if not isinstance(ip, ipaddress.IPv6Address):
        return None
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip.sixtofour is not None:
        return ip.sixtofour
    if ip.teredo is not None:
        return ip.teredo[1]  # the client address
    if ip in NAT64:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return None


def blocked_reason(address: str | IPAddress, *, allow_private: bool) -> str | None:
    """Why this address may not receive webhooks, or None when it may."""
    ip = ipaddress.ip_address(address) if isinstance(address, str) else address
    # An IPv6 wrapper around an IPv4 address (mapped, 6to4, Teredo, NAT64) is judged by the address inside:
    # that is where the packets go, and the wrapper ranges themselves are classed as reserved.
    candidate: IPAddress = _embedded_ipv4(ip) or ip
    if any(candidate in network for network in METADATA_NETWORKS):
        return "a cloud metadata address"
    if candidate.is_link_local:
        return "a link-local address"
    if candidate.is_unspecified or candidate.is_multicast:
        return "an unspecified or multicast address"
    if isinstance(candidate, ipaddress.IPv4Address) and candidate == ipaddress.IPv4Address("255.255.255.255"):
        return "the broadcast address"
    if candidate.is_reserved and not candidate.is_loopback:  # (::1 sits in the reserved ::/8)
        return "a reserved address"
    if not allow_private and not candidate.is_global:
        return f"a private, loopback or shared address ({PRIVATE_HINT})"
    return None


def _ip_literal(host: str) -> IPAddress | None:
    try:
        return ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return None


def parse_target(url: str, *, allow_private: bool) -> Target:
    """Syntax and literal-address checks, without DNS (upload and endpoint validation use this too)."""
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        raise BlockedTargetError("not a valid URL") from None
    allowed_schemes = ("https", "http") if allow_private else ("https",)
    if parts.scheme not in allowed_schemes:
        raise BlockedTargetError(
            "must be an https:// URL" if not allow_private else "must be an https:// or http:// URL"
        )
    if parts.username is not None or parts.password is not None:
        raise BlockedTargetError("must not contain credentials")
    host = parts.hostname
    if not host:
        raise BlockedTargetError("has no host")
    port = port or (443 if parts.scheme == "https" else 80)
    literal = _ip_literal(host)
    if literal is not None and (reason := blocked_reason(literal, allow_private=allow_private)):
        raise BlockedTargetError(f"points at {reason}")
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    default_port = port == (443 if parts.scheme == "https" else 80)
    bracketed = f"[{host}]" if isinstance(literal, ipaddress.IPv6Address) else host
    return Target(
        scheme=parts.scheme,
        host=host,
        port=port,
        path=path,
        host_header=bracketed if default_port else f"{bracketed}:{port}",
        is_ip_literal=literal is not None,
    )


async def resolve(host: str, port: int) -> list[IPAddress]:
    """Every address `host` resolves to (the literal itself for an IP)."""
    literal = _ip_literal(host)
    if literal is not None:
        return [literal]
    loop = asyncio.get_running_loop()
    try:
        async with asyncio.timeout(RESOLVE_TIMEOUT_S):
            infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, TimeoutError) as exc:
        raise BlockedTargetError(f"{host} does not resolve ({exc.__class__.__name__})") from None
    addresses: list[IPAddress] = []
    for info in infos:
        address = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        if address not in addresses:
            addresses.append(address)
    return addresses


def checked_addresses(host: str, addresses: list[IPAddress], *, allow_private: bool) -> list[IPAddress]:
    """All addresses must be allowed; one bad record refuses the whole target."""
    if not addresses:
        raise BlockedTargetError(f"{host} does not resolve")
    for address in addresses:
        if reason := blocked_reason(address, allow_private=allow_private):
            raise BlockedTargetError(f"{host} resolves to {address}, {reason}")
    return addresses
