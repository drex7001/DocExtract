"""The SSRF guard (§13, §17; D-031): every blocked range, IPv4 embedded in IPv6, mixed DNS answers, the
private-network opt-in, URL rules, and the sender's pinning (IP + SNI + Host), redirects and timeouts."""

from __future__ import annotations

import asyncio
import ipaddress

import httpx
import pytest

from docextract.webhooks import sender, ssrf

BLOCKED_ALWAYS = [
    ("169.254.169.254", "cloud metadata"),
    ("169.254.170.2", "cloud metadata"),
    ("100.100.100.200", "cloud metadata"),
    ("fd00:ec2::254", "cloud metadata"),
    ("169.254.1.1", "link-local"),
    ("fe80::1", "link-local"),
    ("0.0.0.0", "unspecified"),
    ("::", "unspecified"),
    ("224.0.0.1", "multicast"),
    ("ff02::1", "multicast"),
    ("240.0.0.1", "reserved"),
    ("255.255.255.255", "broadcast"),
    ("::ffff:169.254.169.254", "cloud metadata"),
]
BLOCKED_UNLESS_OPTED_IN = [
    "10.0.0.1",
    "172.16.5.4",
    "192.168.1.10",
    "127.0.0.1",
    "127.8.8.8",
    "100.64.0.1",  # CGNAT / shared address space
    "192.0.2.10",  # documentation
    "198.18.0.1",  # benchmarking
    "::1",
    "fc00::1",  # unique local
    "fd12:3456::1",
    "::ffff:10.0.0.1",  # IPv4-mapped
    "::ffff:127.0.0.1",
    "2002:0a00:0001::1",  # 6to4 of 10.0.0.1
    "64:ff9b::a00:1",  # NAT64 of 10.0.0.1
    "2001:0:4136:e378:8000:63bf:f5ff:fffe",  # Teredo, client 10.0.0.1
]
PUBLIC = ["93.184.216.34", "8.8.8.8", "2606:4700:4700::1111", "::ffff:93.184.216.34"]


@pytest.mark.parametrize(("address", "why"), BLOCKED_ALWAYS)
@pytest.mark.parametrize("allow_private", [False, True])
def test_always_blocked(address: str, why: str, allow_private: bool) -> None:
    reason = ssrf.blocked_reason(address, allow_private=allow_private)
    assert reason is not None
    assert why.split()[0] in reason


@pytest.mark.parametrize("address", BLOCKED_UNLESS_OPTED_IN)
def test_private_ranges_are_blocked_unless_opted_in(address: str) -> None:
    reason = ssrf.blocked_reason(address, allow_private=False)
    assert reason is not None
    assert "private, loopback or shared" in reason
    assert "DOCEXTRACT_WEBHOOK_ALLOW_PRIVATE_NETWORKS" in reason
    assert ssrf.blocked_reason(address, allow_private=True) is None


@pytest.mark.parametrize("address", PUBLIC)
def test_public_addresses_are_allowed(address: str) -> None:
    assert ssrf.blocked_reason(address, allow_private=False) is None


def test_one_bad_record_refuses_the_whole_host() -> None:
    mixed = [ipaddress.ip_address("93.184.216.34"), ipaddress.ip_address("10.0.0.1")]
    with pytest.raises(ssrf.BlockedTargetError, match=r"hooks\.example resolves to 10\.0\.0\.1"):
        ssrf.checked_addresses("hooks.example", mixed, allow_private=False)
    with pytest.raises(ssrf.BlockedTargetError, match="does not resolve"):
        ssrf.checked_addresses("hooks.example", [], allow_private=False)


@pytest.mark.parametrize(
    ("url", "allow_private", "message"),
    [
        ("http://hooks.example/x", False, "must be an https:// URL"),
        ("ftp://hooks.example/x", True, "https:// or http://"),
        ("https://user:pw@hooks.example/x", False, "credentials"),
        ("https:///x", False, "no host"),
        ("https://10.1.2.3/x", False, "private"),
        ("https://[::1]:8443/x", False, "private"),
        ("https://169.254.169.254/latest", True, "metadata"),
        ("https://hooks.example:99999/x", False, "not a valid URL"),
    ],
)
def test_url_rules(url: str, allow_private: bool, message: str) -> None:
    with pytest.raises(ssrf.BlockedTargetError, match=message):
        ssrf.parse_target(url, allow_private=allow_private)


def test_targets_keep_host_port_and_path() -> None:
    target = ssrf.parse_target("https://Hooks.Example:8443/in?x=1#frag", allow_private=False)
    assert (target.host, target.port, target.path, target.host_header) == (
        "hooks.example",
        8443,
        "/in?x=1",
        "hooks.example:8443",
    )
    assert not target.is_ip_literal
    local = ssrf.parse_target("http://127.0.0.1/", allow_private=True)
    assert (local.port, local.host_header, local.is_ip_literal) == (80, "127.0.0.1", True)
    v6 = ssrf.parse_target("https://[2606:4700:4700::1111]/", allow_private=False)
    assert v6.host_header == "[2606:4700:4700::1111]"


async def test_resolution_of_literals_and_failures() -> None:
    assert await ssrf.resolve("127.0.0.1", 80) == [ipaddress.ip_address("127.0.0.1")]
    assert ipaddress.ip_address("127.0.0.1") in await ssrf.resolve("localhost", 80)
    with pytest.raises(ssrf.BlockedTargetError, match="does not resolve"):
        await ssrf.resolve("no-such-host.invalid", 443)


def _resolver(*addresses: str) -> sender.Resolver:
    async def resolve(host: str, port: int) -> list[ssrf.IPAddress]:
        return [ipaddress.ip_address(address) for address in addresses]

    return resolve


async def test_the_request_is_pinned_to_the_checked_address() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(204)

    result = await sender.post(
        "https://hooks.example/in?x=1",
        b"{}",
        {"X-Test": "1"},
        allow_private=False,
        resolver=_resolver("93.184.216.34"),
        transport=httpx.MockTransport(handler),
    )
    assert result.ok
    assert result.status_code == 204
    request = seen[0]
    assert str(request.url) == "https://93.184.216.34/in?x=1"  # the checked address: no second DNS lookup
    assert request.headers["host"] == "hooks.example"
    assert request.extensions["sni_hostname"] == "hooks.example"  # TLS checks the certificate of the hostname
    assert request.headers["x-test"] == "1"


async def test_blocked_targets_are_never_contacted() -> None:
    contacted: list[httpx.Request] = []
    result = await sender.post(
        "https://rebind.example/in",
        b"{}",
        {},
        allow_private=False,
        resolver=_resolver("93.184.216.34", "127.0.0.1"),
        transport=httpx.MockTransport(lambda request: contacted.append(request) or httpx.Response(200)),
    )
    assert not result.ok
    assert result.error is not None
    assert result.error.startswith("blocked: rebind.example resolves to 127.0.0.1")
    assert contacted == []


async def test_redirects_are_failures_and_not_followed() -> None:
    contacted: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        contacted.append(str(request.url))
        return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data"})

    result = await sender.post(
        "https://hooks.example/in",
        b"{}",
        {},
        allow_private=False,
        resolver=_resolver("93.184.216.34"),
        transport=httpx.MockTransport(handler),
    )
    assert not result.ok
    assert result.status_code == 302
    assert result.error is not None
    assert "not followed" in result.error
    assert len(contacted) == 1


async def test_non_2xx_timeouts_and_the_response_snippet() -> None:
    long_body = b"x" * 5000
    result = await sender.post(
        "https://hooks.example/in",
        b"{}",
        {},
        allow_private=False,
        resolver=_resolver("93.184.216.34"),
        transport=httpx.MockTransport(lambda request: httpx.Response(500, content=long_body)),
    )
    assert (result.ok, result.status_code, result.error) == (False, 500, "HTTP 500")
    assert result.snippet == "x" * sender.SNIPPET_BYTES

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(2)
        return httpx.Response(200)

    result = await sender.post(
        "https://hooks.example/in",
        b"{}",
        {},
        allow_private=False,
        timeout_s=0.2,
        resolver=_resolver("93.184.216.34"),
        transport=httpx.MockTransport(slow),
    )
    assert not result.ok
    assert result.error == "timed out after 0 s"
