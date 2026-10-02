"""SAML SSO (ee/, D-041). Protocol: only the signed element is read (wrapping attacks fail), every condition is
checked (issuer, audience, recipient, InResponseTo, time window, status), SHA-1 and unsigned or encrypted assertions
are refused, metadata is parsed safely. Skipped in the community build."""

from __future__ import annotations

import base64
import uuid
import zlib
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy import select

pytest.importorskip("docextract_ee")

from lxml import etree

from docextract.db.engine import Database
from docextract.orgs.models import Membership
from docextract_ee.domains import routes as domain_routes
from docextract_ee.sso_saml import protocol
from docextract_ee.sso_saml.protocol import SamlError, parse_idp_metadata, parse_response

from .authutil import API, ClientFactory, browser, create_user, login
from .dashboardutil import World, make_world
from .samlutil import SamlIdP, wrap_attack

SP = "https://app.example.com/saml/sso_test/metadata"
ACS = "https://app.example.com/saml/sso_test/acs"
RID = "_req123"
IDP = SamlIdP()


def _parse(
    response: str, *, idp: SamlIdP = IDP, request_id: str = RID, now: datetime | None = None
) -> protocol.Assertion:
    return parse_response(
        response,
        idp_entity_id=idp.entity_id,
        certificates=(idp.cert_pem,),
        sp_entity_id=SP,
        acs_url=ACS,
        request_id=request_id,
        now=now or datetime.now(UTC),
    )


def _response(**changes: object) -> str:
    values: dict[str, object] = {"email": "ada@acme.test", "audience": SP, "acs_url": ACS, "in_response_to": RID}
    values.update(changes)
    return IDP.response(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize("sign", ["assertion", "response"])
def test_a_signed_response_is_accepted(sign: str) -> None:
    assertion = _parse(_response(sign=sign))
    assert assertion.email == "ada@acme.test"
    assert assertion.name == "Ada Lovelace"
    assert assertion.name_id == "ada@acme.test"
    assert assertion.expires_at is not None


def test_metadata_round_trip() -> None:
    metadata = parse_idp_metadata(IDP.metadata().encode())
    assert (metadata.entity_id, metadata.sso_url) == (IDP.entity_id, IDP.sso_url)
    assert metadata.certificates == (protocol.pem(IDP.cert_b64),)
    with pytest.raises(SamlError):
        parse_idp_metadata(b"<x/>")
    with pytest.raises(SamlError, match="DOCTYPE"):
        parse_idp_metadata(b'<!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><x>&e;</x>')
    sp = etree.fromstring(protocol.sp_metadata(SP, ACS).encode())
    assert sp.get("entityID") == SP


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"sign": "none"}, "saml_unsigned"),
        ({"audience": "https://other.example.com"}, "saml_invalid"),
        ({"acs_url": "https://evil.example.com/acs"}, "saml_invalid"),
        ({"in_response_to": "_another_request"}, "saml_invalid"),
        ({"issuer": "https://evil-idp.example.com"}, "saml_invalid"),
        ({"now": datetime.now(UTC) - timedelta(hours=1)}, "saml_expired"),
        ({"status": "urn:oasis:names:tc:SAML:2.0:status:Responder"}, "saml_denied"),
    ],
)
def test_conditions_are_enforced(changes: dict[str, object], code: str) -> None:
    with pytest.raises(SamlError) as caught:
        _parse(_response(**changes))
    assert caught.value.code == code


def test_another_idps_signature_is_refused() -> None:
    other = SamlIdP(entity_id=IDP.entity_id)  # same name, different key
    with pytest.raises(SamlError) as caught:
        _parse(other.response(email="ada@acme.test", audience=SP, acs_url=ACS, in_response_to=RID))
    assert caught.value.code == "saml_bad_signature"


def test_signature_wrapping_is_refused() -> None:
    attack = wrap_attack(_response(), "mallory@acme.test")
    try:
        assertion = _parse(attack)
    except SamlError:
        return
    assert assertion.email != "mallory@acme.test"


def test_tampered_signed_content_is_refused() -> None:
    xml = base64.b64decode(_response()).replace(b"ada@acme.test", b"eve@acme.test")
    with pytest.raises(SamlError) as caught:
        _parse(base64.b64encode(xml).decode())
    assert caught.value.code == "saml_bad_signature"


def test_encrypted_and_doubled_assertions_are_refused() -> None:
    root = etree.fromstring(base64.b64decode(_response()))
    root.append(etree.Element(f"{{{protocol.SAML}}}EncryptedAssertion"))
    with pytest.raises(SamlError, match="encrypted"):
        _parse(base64.b64encode(etree.tostring(root)).decode())
    doubled = etree.fromstring(base64.b64decode(_response()))
    assertion = doubled.find(f"{{{protocol.SAML}}}Assertion")
    assert assertion is not None
    doubled.append(etree.fromstring(etree.tostring(assertion)))
    with pytest.raises(SamlError, match="exactly one"):
        _parse(base64.b64encode(etree.tostring(doubled)).decode())


def test_redirect_binding_request() -> None:
    xml = protocol.authn_request(
        request_id=RID, sp_entity_id=SP, acs_url=ACS, destination=IDP.sso_url, now=datetime.now(UTC)
    )
    url = protocol.redirect_url(IDP.sso_url, xml, "state")
    assert url.startswith(f"{IDP.sso_url}?SAMLRequest=")
    assert "RelayState=state" in url


# ---- the whole flow through the app --------------------------------------------------------------------------


async def _verified_domain(world: World, monkeypatch: pytest.MonkeyPatch) -> str:
    domain = f"acme-{uuid.uuid4().hex[:8]}.test"
    claimed = await world.post("/org/domains", json={"domain": domain})
    assert claimed.status_code == 201, claimed.text
    record = claimed.json()["record"]["value"]

    async def no_record(name: str) -> list[str]:
        return ["v=spf1 -all"]

    monkeypatch.setattr(domain_routes, "txt_records", no_record)
    missing = await world.post(f"/org/domains/{claimed.json()['id']}/verify")
    assert missing.status_code == 400
    assert missing.json()["error"]["code"] == "domain_not_verified"

    async def published(name: str) -> list[str]:
        assert name == domain
        return ["v=spf1 -all", record]

    monkeypatch.setattr(domain_routes, "txt_records", published)
    verified = await world.post(f"/org/domains/{claimed.json()['id']}/verify")
    assert verified.status_code == 200, verified.text
    assert verified.json()["verified"] is True
    return domain


async def _configure(world: World, idp: SamlIdP, **extra: object) -> dict[str, object]:
    configured = await world.client.put(
        f"{API}/org/sso", json={"metadata_xml": idp.metadata(), "saml_enabled": True, **extra}, headers=world.headers
    )
    assert configured.status_code == 200, configured.text
    body: dict[str, object] = configured.json()
    return body


async def _saml_sign_in(
    client: httpx.AsyncClient, idp: SamlIdP, sp: dict[str, str], email: str, **response: object
) -> httpx.Response:
    started = await client.get(urlsplit(sp["login_url"]).path)
    assert started.status_code == 302, started.text
    location = urlsplit(started.headers["location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == idp.sso_url
    request_xml = zlib.decompress(
        __import__("base64").b64decode(parse_qs(location.query)["SAMLRequest"][0]), -15
    ).decode()
    request_id = request_xml.split(' ID="', 1)[1].split('"', 1)[0]
    answer = idp.response(
        email=email,
        audience=sp["entity_id"],
        acs_url=sp["acs_url"],
        in_response_to=request_id,
        **response,  # type: ignore[arg-type]
    )
    return await client.post(urlsplit(sp["acs_url"]).path, data={"SAMLResponse": answer})


async def test_saml_sign_in_end_to_end(
    make_client: ClientFactory, admin_db: Database, enterprise: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await make_world(make_client, admin_db, role="owner")
    idp = SamlIdP()
    incomplete = await world.client.put(f"{API}/org/sso", json={"saml_enabled": True}, headers=world.headers)
    assert incomplete.status_code == 409
    no_domain = await world.client.put(
        f"{API}/org/sso", json={"metadata_xml": idp.metadata(), "saml_enabled": True}, headers=world.headers
    )
    assert no_domain.status_code == 409
    assert no_domain.json()["error"]["code"] == "domain_required"
    domain = await _verified_domain(world, monkeypatch)
    settings = await _configure(world, idp)
    sp: dict[str, str] = settings["service_provider"]  # type: ignore[assignment]
    assert settings["idp_entity_id"] == idp.entity_id
    assert settings["verified_domains"] == [domain]
    metadata = await (await make_client(app=world.app)).get(urlsplit(sp["metadata_url"]).path)
    assert sp["acs_url"] in metadata.text

    anonymous = await browser(make_client, app=world.app)
    discovered = await anonymous.post(f"{API}/auth/sso/discover", json={"email": f"ada@{domain}"})
    assert discovered.status_code == 200, discovered.text
    assert discovered.json()["redirect"] == urlsplit(sp["login_url"]).path
    unknown = await anonymous.post(f"{API}/auth/sso/discover", json={"email": "ada@nowhere.test"})
    assert unknown.status_code == 404

    # A new person: account created (verified, no password), member with the default role, signed in.
    signed = await _saml_sign_in(anonymous, idp, sp, f"ada@{domain}")
    assert signed.status_code == 303, signed.text
    assert signed.headers["location"] == f"/o/{world.org.slug}"
    me = (await anonymous.get(f"{API}/auth/session")).json()
    assert me["user"]["email"] == f"ada@{domain}"
    async with admin_db.sessionmaker() as session:
        roles = list(
            (await session.execute(select(Membership.role).where(Membership.organization_id == world.org.id))).scalars()
        )
    assert sorted(roles) == ["owner", "reviewer"]

    # The same assertion again: refused (one-time use), even with its request's cookie.
    replay_client = await browser(make_client, app=world.app)
    started = await replay_client.get(urlsplit(sp["login_url"]).path)
    request_xml = zlib.decompress(
        __import__("base64").b64decode(parse_qs(urlsplit(started.headers["location"]).query)["SAMLRequest"][0]), -15
    ).decode()
    request_id = request_xml.split(' ID="', 1)[1].split('"', 1)[0]
    answer = idp.response(
        email=f"bob@{domain}", audience=sp["entity_id"], acs_url=sp["acs_url"], in_response_to=request_id
    )
    first = await replay_client.post(urlsplit(sp["acs_url"]).path, data={"SAMLResponse": answer})
    assert first.status_code == 303
    replay_client.cookies.set("__Host-dx_saml", started.cookies["__Host-dx_saml"])
    replayed = await replay_client.post(urlsplit(sp["acs_url"]).path, data={"SAMLResponse": answer})
    assert replayed.headers["location"] == "/login#error=saml_replayed"

    # Another company's address: refused, nobody created.
    foreign = await _saml_sign_in(await browser(make_client, app=world.app), idp, sp, "mallory@other-company.test")
    assert foreign.headers["location"] == "/login#error=sso_domain_not_verified"
    # A forged response (another key): refused.
    forged = await _saml_sign_in(
        await browser(make_client, app=world.app), SamlIdP(entity_id=idp.entity_id), sp, f"eve@{domain}"
    )
    assert forged.headers["location"] == "/login#error=saml_bad_signature"
    # No request cookie (IdP-initiated or a stolen response): refused.
    cookieless = await (await make_client(app=world.app)).post(
        urlsplit(sp["acs_url"]).path, data={"SAMLResponse": answer}
    )
    assert cookieless.headers["location"] == "/login#error=saml_state"


async def test_existing_accounts_are_linked_and_sso_can_be_enforced(
    make_client: ClientFactory, admin_db: Database, enterprise: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await make_world(make_client, admin_db, role="owner")
    idp = SamlIdP()
    domain = await _verified_domain(world, monkeypatch)
    existing = await create_user(admin_db, email=f"grace@{domain}")
    async with admin_db.sessionmaker() as session, session.begin():
        session.add(Membership(organization_id=world.org.id, user_id=existing.id, role="developer"))
    settings = await _configure(world, idp, enforce_sso=True)
    sp: dict[str, str] = settings["service_provider"]  # type: ignore[assignment]

    client = await browser(make_client, app=world.app)
    refused = await login(client, existing.email)
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "sso_required"
    assert refused.json()["error"]["sso_url"] == urlsplit(sp["login_url"]).path
    # The owner keeps a password (break-glass), even on an enforced domain.
    owner_on_domain = await create_user(admin_db, email=f"owner@{domain}")
    async with admin_db.sessionmaker() as session, session.begin():
        session.add(Membership(organization_id=world.org.id, user_id=owner_on_domain.id, role="owner"))
    assert (await login(await browser(make_client, app=world.app), owner_on_domain.email)).status_code == 200

    signed = await _saml_sign_in(client, idp, sp, existing.email)
    assert signed.status_code == 303
    me = (await client.get(f"{API}/auth/session")).json()
    assert me["user"]["id"].endswith(existing.id.hex[-4:]) or me["user"]["email"] == existing.email
    async with admin_db.sessionmaker() as session:
        role = (
            await session.execute(
                select(Membership.role).where(
                    Membership.organization_id == world.org.id, Membership.user_id == existing.id
                )
            )
        ).scalar_one()
    assert role == "developer"  # an existing member keeps their role


async def test_saml_needs_the_edition(make_client: ClientFactory, admin_db: Database) -> None:
    world = await make_world(make_client, admin_db, role="owner")
    refused = await world.client.put(
        f"{API}/org/sso", json={"metadata_xml": SamlIdP().metadata()}, headers=world.headers
    )
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "feature_not_in_plan"
    assert (await world.post("/org/domains", json={"domain": "example.com"})).status_code == 403
