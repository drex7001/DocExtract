"""Verified domains (ee/, D-041): normalization, claims, DNS verification (resolver stubbed), one owner per verified
domain, removal, the operator's manual verification, and the pre-authentication lookup. Skipped in the community
build."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

pytest.importorskip("docextract_ee")

import dns.resolver

from docextract.db.engine import Database
from docextract.errors import APIError
from docextract.ids import encode_public_id
from docextract_ee.domains import routes as domain_routes
from docextract_ee.domains import service
from docextract_ee.domains.service import normalize_domain, owner_of

from .authutil import API, ClientFactory, signed_in
from .dashboardutil import make_world


@pytest.mark.parametrize(
    ("raw", "normalized"),
    [("Example.COM", "example.com"), ("ada@sub.example.com", "sub.example.com"), ("bücher.de.", "xn--bcher-kva.de")],
)
def test_normalization(raw: str, normalized: str) -> None:
    assert normalize_domain(raw) == normalized


@pytest.mark.parametrize("raw", ["localhost", "-bad.com", "exa mple.com", "1.2.3.4", "a" * 64 + ".com", "x..com"])
def test_invalid_domains(raw: str) -> None:
    with pytest.raises(APIError):
        normalize_domain(raw)


async def test_txt_records(monkeypatch: pytest.MonkeyPatch) -> None:
    class Record:
        def __init__(self, *parts: bytes) -> None:
            self.strings = parts

    class Resolver:
        lifetime = 0.0

        async def resolve(self, name: str, kind: str) -> list[Any]:
            if name == "missing.test":
                raise dns.resolver.NXDOMAIN
            return [Record(b"docextract-verification=", b"abc"), Record(b"v=spf1 -all")]

    monkeypatch.setattr(service.dns.asyncresolver, "Resolver", Resolver)
    assert await service.txt_records("example.test") == ["docextract-verification=abc", "v=spf1 -all"]
    assert await service.txt_records("missing.test") == []


async def test_claims_verification_and_removal(
    make_client: ClientFactory, admin_db: Database, enterprise: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    domain = f"claim-{uuid.uuid4().hex[:8]}.test"
    first = await make_world(make_client, admin_db, role="owner")
    second = await make_world(make_client, admin_db, role="owner")
    claims = {}
    for world in (first, second):  # an unverified claim belongs to nobody: both may claim
        claimed = await world.post("/org/domains", json={"domain": domain.upper()})
        assert claimed.status_code == 201, claimed.text
        claims[world.org.id] = claimed.json()
    assert (await first.post("/org/domains", json={"domain": domain})).status_code == 409

    async def published(name: str) -> list[str]:
        return [claim["record"]["value"] for claim in claims.values()]

    monkeypatch.setattr(domain_routes, "txt_records", published)
    verified = await first.post(f"/org/domains/{claims[first.org.id]['id']}/verify")
    assert verified.json()["verified"] is True
    again = await first.post(f"/org/domains/{claims[first.org.id]['id']}/verify")
    assert again.status_code == 200  # already verified: no-op
    taken = await second.post(f"/org/domains/{claims[second.org.id]['id']}/verify")
    assert taken.status_code == 409
    assert taken.json()["error"]["code"] == "domain_taken"
    async with first.app.state.db.sessionmaker() as session:
        assert await owner_of(session, domain) == first.org.id
        assert await owner_of(session, "nobody.test") is None

    listed = (await first.get("/org/domains")).json()
    assert [d["domain"] for d in listed] == [domain]
    assert (await first.client.delete(f"{API}/org/domains/dom_nope", headers=first.headers)).status_code == 404
    removed = await first.client.delete(f"{API}/org/domains/{claims[first.org.id]['id']}", headers=first.headers)
    assert removed.status_code == 200
    assert (await first.get("/org/domains")).json() == []
    # Removed from the first organization, the second can now prove it.
    assert (await second.post(f"/org/domains/{claims[second.org.id]['id']}/verify")).status_code == 200


async def test_operator_verification(make_client: ClientFactory, admin_db: Database, enterprise: object) -> None:
    world = await make_world(make_client, admin_db, role="owner")
    operator, _ = await signed_in(make_client, admin_db, platform_admin=True)
    org_id = encode_public_id("org", world.org.id)
    domain = f"corp-{uuid.uuid4().hex[:8]}.internal"
    verified = await operator.post(f"{API}/admin/orgs/{org_id}/domains", json={"domain": domain})
    assert verified.status_code == 200, verified.text
    assert (verified.json()["verified"], verified.json()["method"]) == (True, "operator")
    assert [d["domain"] for d in (await operator.get(f"{API}/admin/orgs/{org_id}/domains")).json()] == [domain]
    assert (await world.client.post(f"{API}/admin/orgs/{org_id}/domains", json={"domain": domain})).status_code == 404
    log = (await world.get("/org/audit-log")).json()["items"]
    assert log[0]["action"] == "operator.domain_verified"
