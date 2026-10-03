"""An organization's own LLM `base_url` (M10) is SSRF-checked at every connection, not only when saved (§17): a name
that later resolves to the metadata endpoint or a private network (DNS rebinding) is refused, and requests go to the
checked address by IP with the hostname kept for TLS and `Host`."""

from __future__ import annotations

import ipaddress

import httpx2
import pytest

from docextract.llm.base import ProviderSpec
from docextract.llm.byo import build_byo_provider
from docextract.llm.egress import BlockedEgressError, GuardedTransport
from docextract.webhooks import ssrf
from docextract.webhooks.sender import Resolver

from .webhookutil import Receiver, tls_for


def _resolver(*answers: str) -> Resolver:
    async def resolve(host: str, port: int) -> list[ssrf.IPAddress]:
        return [ipaddress.ip_address(answer) for answer in answers]

    return resolve


async def test_requests_are_pinned_to_the_checked_address_and_keep_the_hostname() -> None:
    tls = tls_for("gateway.test")
    receiver = await Receiver(response_body=b'{"ok": true}').start(tls.server)
    transport = GuardedTransport(allow_private=True, resolver=_resolver("127.0.0.1"), verify=tls.client)
    try:
        async with httpx2.AsyncClient(transport=transport) as client:
            response = await client.post(receiver.url("/v1/responses", scheme="https", host="gateway.test"), json={})
    finally:
        await receiver.stop()
    assert response.status_code == 200
    assert receiver.requests[0].path == "/v1/responses"
    assert receiver.requests[0].headers["host"] == f"gateway.test:{receiver.port}"  # certificate checked for the name


@pytest.mark.parametrize(
    ("allow_private", "answers", "reason"),
    [
        (True, ("169.254.169.254",), "metadata"),  # rebinding to the cloud metadata endpoint, even self-hosted
        (True, ("169.254.170.2",), "169.254.170.2"),  # ECS task credentials
        (False, ("10.0.0.5",), "10.0.0.5"),  # cloud: no private networks
        (False, ("93.184.216.34", "127.0.0.1"), "127.0.0.1"),  # one bad record refuses the whole name
    ],
)
async def test_rebinding_to_a_blocked_address_is_refused(
    allow_private: bool, answers: tuple[str, ...], reason: str
) -> None:
    receiver = await Receiver().start()
    transport = GuardedTransport(allow_private=allow_private, resolver=_resolver(*answers))
    try:
        async with httpx2.AsyncClient(transport=transport) as client:
            with pytest.raises(BlockedEgressError, match=reason):
                await client.post(receiver.url("/v1/responses", scheme="https", host="gateway.test"), json={})
    finally:
        await receiver.stop()
    assert receiver.requests == []


async def test_plain_http_only_where_private_networks_are_allowed() -> None:
    receiver = await Receiver().start()
    try:
        cloud = GuardedTransport(allow_private=False, resolver=_resolver("93.184.216.34"))
        async with httpx2.AsyncClient(transport=cloud) as client:
            with pytest.raises(BlockedEgressError, match="https"):
                await client.get("http://gateway.test/v1/models")
        lan = GuardedTransport(allow_private=True, resolver=_resolver("127.0.0.1"))
        async with httpx2.AsyncClient(transport=lan) as client:
            assert (await client.get(receiver.url("/v1/models", host="llm.lan"))).status_code == 200
    finally:
        await receiver.stop()


def _transport_of(provider: object) -> object:
    return provider.client._client._transport  # type: ignore[attr-defined]


async def test_only_an_organizations_own_base_url_goes_through_the_guard() -> None:
    spec = ProviderSpec(name="openai", type="openai", api_key=None, base_url=None, options={})
    own = build_byo_provider(spec, "sk-org", "https://gateway.example.com/v1", allow_private=False)
    official = build_byo_provider(spec, "sk-org", None)
    try:
        assert isinstance(_transport_of(own), GuardedTransport)
        assert not isinstance(_transport_of(official), GuardedTransport)
    finally:
        await own.aclose()
        await official.aclose()
