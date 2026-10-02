"""SAML 2.0 Web Browser SSO, service-provider side (D-041): a narrow, strict profile.

- **Request**: SP-initiated only. An unsigned `AuthnRequest` over the HTTP-Redirect binding (deflate + base64 + query);
  its id is kept in a short-lived cookie and must come back as `InResponseTo` (IdP-initiated responses are refused —
  they can't be bound to the browser that asked).
- **Response**: HTTP-POST binding. The XML is parsed without DTDs, entities or network access. The signature is
  verified with signxml against the identity provider's certificate(s) from its metadata (several during a rollover),
  at one of two exact places — on the `Response` (covering its single `Assertion`) or on the single `Assertion` — and
  **only the signed element is read** afterwards ("see what is signed": XML signature wrapping can't smuggle an
  unsigned assertion in). SHA-1 signatures and digests are refused. Encrypted assertions aren't supported.
- **Checks**: issuer = the IdP's entity id; status Success; audience = our entity id; a bearer subject confirmation
  whose recipient is our ACS URL, `InResponseTo` the request id and `NotOnOrAfter` in the future; the assertion's
  `NotBefore` / `NotOnOrAfter` (two minutes of clock skew); the assertion id is used once (`saml_assertions`).
"""

from __future__ import annotations

import base64
import zlib
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode
from xml.sax.saxutils import escape, quoteattr

from cryptography import x509
from lxml import etree
from signxml.exceptions import InvalidCertificate, InvalidDigest, InvalidInput, InvalidSignature
from signxml.verifier import SignatureConfiguration, XMLVerifier

SAMLP = "urn:oasis:names:tc:SAML:2.0:protocol"
SAML = "urn:oasis:names:tc:SAML:2.0:assertion"
MD = "urn:oasis:names:tc:SAML:2.0:metadata"
DS = "http://www.w3.org/2000/09/xmldsig#"
NS = {"samlp": SAMLP, "saml": SAML, "md": MD, "ds": DS}
REDIRECT_BINDING = "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-Redirect"
POST_BINDING = "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST"
SUCCESS = "urn:oasis:names:tc:SAML:2.0:status:Success"
BEARER = "urn:oasis:names:tc:SAML:2.0:cm:bearer"
EMAIL_FORMAT = "urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress"
CLOCK_SKEW = timedelta(minutes=2)
MAX_RESPONSE_BYTES = 256 * 1024
EMAIL_ATTRIBUTES = (
    "email",
    "mail",
    "emailaddress",
    "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress",
    "urn:oid:0.9.2342.19200300.100.1.3",
)
NAME_ATTRIBUTES = (
    "name",
    "displayname",
    "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/name",
    "http://schemas.microsoft.com/identity/claims/displayname",
    "urn:oid:2.16.840.1.113730.3.1.241",
)


class SamlError(ValueError):
    """The response (or metadata) can't be trusted; `code` is shown on the login page."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _parser() -> etree.XMLParser:
    return etree.XMLParser(
        resolve_entities=False, no_network=True, load_dtd=False, dtd_validation=False, huge_tree=False
    )


def parse_xml(data: bytes) -> etree._Element:
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise SamlError("saml_invalid", "XML with a DOCTYPE is not accepted")
    try:
        return etree.fromstring(data, parser=_parser())
    except etree.XMLSyntaxError as exc:
        raise SamlError("saml_invalid", f"not well-formed XML: {exc}") from None


# ---- metadata ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class IdpMetadata:
    entity_id: str
    sso_url: str
    certificates: tuple[str, ...]  # PEM


def pem(certificate_b64: str) -> str:
    body = "".join(certificate_b64.split())
    try:
        x509.load_der_x509_certificate(base64.b64decode(body))
    except ValueError as exc:
        raise SamlError("saml_metadata_invalid", f"a signing certificate is not valid: {exc}") from None
    lines = "\n".join(body[i : i + 64] for i in range(0, len(body), 64))
    return f"-----BEGIN CERTIFICATE-----\n{lines}\n-----END CERTIFICATE-----\n"


def normalize_certificate(text: str) -> str:
    """A PEM certificate, or its base64 body as metadata carries it, as PEM."""
    stripped = text.replace("-----BEGIN CERTIFICATE-----", "").replace("-----END CERTIFICATE-----", "")
    return pem(stripped)


def parse_idp_metadata(xml: bytes) -> IdpMetadata:
    """The IdP's entity id, its HTTP-Redirect SSO URL and its signing certificates."""
    root = parse_xml(xml)
    descriptor = root if root.tag == f"{{{MD}}}EntityDescriptor" else root.find(".//md:EntityDescriptor", NS)
    if descriptor is None or not descriptor.get("entityID"):
        raise SamlError("saml_metadata_invalid", "no EntityDescriptor with an entityID")
    idp = descriptor.find("md:IDPSSODescriptor", NS)
    if idp is None:
        raise SamlError("saml_metadata_invalid", "no IDPSSODescriptor (is this an identity provider's metadata?)")
    sso = next(
        (
            service.get("Location")
            for service in idp.findall("md:SingleSignOnService", NS)
            if service.get("Binding") == REDIRECT_BINDING and service.get("Location")
        ),
        None,
    )
    if sso is None:
        raise SamlError("saml_metadata_invalid", "no SingleSignOnService with the HTTP-Redirect binding")
    certificates = []
    for key in idp.findall("md:KeyDescriptor", NS):
        if key.get("use") not in (None, "signing"):
            continue
        for cert in key.findall(".//ds:X509Certificate", NS):
            if cert.text and cert.text.strip():
                certificates.append(pem(cert.text))
    if not certificates:
        raise SamlError("saml_metadata_invalid", "no signing certificate")
    return IdpMetadata(entity_id=str(descriptor.get("entityID")), sso_url=str(sso), certificates=tuple(certificates))


def sp_metadata(entity_id: str, acs_url: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<md:EntityDescriptor xmlns:md="{MD}" entityID={quoteattr(entity_id)}>\n'
        f'  <md:SPSSODescriptor AuthnRequestsSigned="false" WantAssertionsSigned="true" '
        f'protocolSupportEnumeration="{SAMLP}">\n'
        f"    <md:NameIDFormat>{EMAIL_FORMAT}</md:NameIDFormat>\n"
        f'    <md:AssertionConsumerService Binding="{POST_BINDING}" Location={quoteattr(acs_url)} index="0" '
        'isDefault="true"/>\n'
        "  </md:SPSSODescriptor>\n"
        "</md:EntityDescriptor>\n"
    )


# ---- the request -------------------------------------------------------------------------------------------


def _instant(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def authn_request(*, request_id: str, sp_entity_id: str, acs_url: str, destination: str, now: datetime) -> str:
    return (
        f'<samlp:AuthnRequest xmlns:samlp="{SAMLP}" xmlns:saml="{SAML}" ID={quoteattr(request_id)} Version="2.0" '
        f'IssueInstant="{_instant(now)}" Destination={quoteattr(destination)} '
        f'ProtocolBinding="{POST_BINDING}" AssertionConsumerServiceURL={quoteattr(acs_url)}>'
        f"<saml:Issuer>{escape(sp_entity_id)}</saml:Issuer>"
        f'<samlp:NameIDPolicy Format="{EMAIL_FORMAT}" AllowCreate="true"/>'
        "</samlp:AuthnRequest>"
    )


def redirect_url(sso_url: str, request_xml: str, relay_state: str | None = None) -> str:
    deflated = zlib.compress(request_xml.encode())[2:-4]  # raw DEFLATE (no zlib header / checksum)
    query = {"SAMLRequest": base64.b64encode(deflated).decode()}
    if relay_state:
        query["RelayState"] = relay_state
    separator = "&" if "?" in sso_url else "?"
    return f"{sso_url}{separator}{urlencode(query)}"


# ---- the response ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Assertion:
    assertion_id: str
    name_id: str
    name_id_format: str | None
    email: str | None
    name: str | None
    attributes: dict[str, list[str]] = field(default_factory=dict)
    expires_at: datetime | None = None


def _time(value: str | None, what: str) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise SamlError("saml_invalid", f"{what} is not a date-time") from None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _verified_assertion(root: etree._Element, certificates: tuple[str, ...]) -> etree._Element:
    """The signed `Assertion` element (only what the IdP's key signed), or SamlError."""
    if root.find("saml:EncryptedAssertion", NS) is not None:
        raise SamlError("saml_unsupported", "encrypted assertions are not supported; turn assertion encryption off")
    assertions = root.findall("saml:Assertion", NS)
    if len(assertions) != 1:
        raise SamlError("saml_invalid", "the response must carry exactly one assertion")
    locations = []
    if root.find("ds:Signature", NS) is not None:
        locations.append("./")
    if assertions[0].find("ds:Signature", NS) is not None:
        locations.append(f"./{{{SAML}}}Assertion/")
    if not locations:
        raise SamlError("saml_unsigned", "neither the response nor the assertion is signed")
    problems: list[str] = []
    for location in locations:
        for certificate in certificates:
            try:
                verified: Any = XMLVerifier().verify(
                    root,
                    x509_cert=certificate,
                    expect_config=SignatureConfiguration(location=location, expect_references=1),
                    parser=_parser(),
                )
            except (InvalidSignature, InvalidDigest, InvalidCertificate, InvalidInput) as exc:
                problems.append(str(exc))
                continue
            signed = verified.signed_xml
            if signed.tag == f"{{{SAMLP}}}Response":
                inner = signed.findall("saml:Assertion", NS)
                if len(inner) != 1:
                    raise SamlError("saml_invalid", "the signed response must carry exactly one assertion")
                return inner[0]
            if signed.tag == f"{{{SAML}}}Assertion":
                return signed
            raise SamlError("saml_invalid", "the signature covers neither the response nor the assertion")
    raise SamlError("saml_bad_signature", f"the signature does not verify: {'; '.join(problems[:2])}")


def _text(element: etree._Element | None) -> str | None:
    return element.text.strip() if element is not None and element.text and element.text.strip() else None


def parse_response(
    saml_response: str,
    *,
    idp_entity_id: str,
    certificates: tuple[str, ...],
    sp_entity_id: str,
    acs_url: str,
    request_id: str,
    now: datetime,
    email_attribute: str | None = None,
    name_attribute: str | None = None,
) -> Assertion:
    try:
        data = base64.b64decode(saml_response, validate=True)
    except ValueError:
        raise SamlError("saml_invalid", "SAMLResponse is not base64") from None
    if len(data) > MAX_RESPONSE_BYTES:
        raise SamlError("saml_invalid", "the response is too large")
    root = parse_xml(data)
    if root.tag != f"{{{SAMLP}}}Response":
        raise SamlError("saml_invalid", "not a SAML Response")
    status = root.find("samlp:Status/samlp:StatusCode", NS)
    if status is None or status.get("Value") != SUCCESS:
        raise SamlError("saml_denied", "the identity provider did not sign you in")
    destination = root.get("Destination")
    if destination is not None and destination != acs_url:
        raise SamlError("saml_invalid", "the response is addressed to another service")

    assertion = _verified_assertion(root, certificates)
    issuer = _text(assertion.find("saml:Issuer", NS))
    if issuer != idp_entity_id:
        raise SamlError("saml_invalid", "the assertion comes from another identity provider")

    conditions = assertion.find("saml:Conditions", NS)
    if conditions is None:
        raise SamlError("saml_invalid", "the assertion has no conditions")
    not_before = _time(conditions.get("NotBefore"), "NotBefore")
    not_after = _time(conditions.get("NotOnOrAfter"), "NotOnOrAfter")
    if not_before is not None and now + CLOCK_SKEW < not_before:
        raise SamlError("saml_expired", "the assertion is not valid yet (check the clocks)")
    if not_after is not None and now - CLOCK_SKEW >= not_after:
        raise SamlError("saml_expired", "the assertion has expired")
    audiences = {_text(audience) for audience in conditions.findall("saml:AudienceRestriction/saml:Audience", NS)}
    if sp_entity_id not in audiences:
        raise SamlError("saml_invalid", "the assertion is meant for another service (audience)")

    subject = assertion.find("saml:Subject", NS)
    name_id_element = subject.find("saml:NameID", NS) if subject is not None else None
    name_id = _text(name_id_element)
    if subject is None or name_id is None:
        raise SamlError("saml_invalid", "the assertion names no subject")
    confirmed_until: datetime | None = None
    for confirmation in subject.findall("saml:SubjectConfirmation", NS):
        if confirmation.get("Method") != BEARER:
            continue
        data_element = confirmation.find("saml:SubjectConfirmationData", NS)
        if data_element is None:
            continue
        until = _time(data_element.get("NotOnOrAfter"), "SubjectConfirmationData NotOnOrAfter")
        if (
            data_element.get("Recipient") == acs_url
            and data_element.get("InResponseTo") == request_id
            and until is not None
            and now - CLOCK_SKEW < until
        ):
            confirmed_until = until
            break
    if confirmed_until is None:
        raise SamlError(
            "saml_invalid", "no bearer confirmation for this request (recipient, InResponseTo or expiry mismatch)"
        )
    assertion_id = assertion.get("ID")
    if not assertion_id:
        raise SamlError("saml_invalid", "the assertion has no ID")

    attributes: dict[str, list[str]] = {}
    for attribute in assertion.findall("saml:AttributeStatement/saml:Attribute", NS):
        name = attribute.get("Name")
        if name:
            values = [value for value in (_text(v) for v in attribute.findall("saml:AttributeValue", NS)) if value]
            attributes.setdefault(name, []).extend(values)
    lowered = {key.lower(): values for key, values in attributes.items()}

    def first(wanted: str | None, fallbacks: tuple[str, ...]) -> str | None:
        for key in ((wanted,) if wanted else ()) + fallbacks:
            values = attributes.get(key) or lowered.get(key.lower())
            if values:
                return values[0]
        return None

    name_format = name_id_element.get("Format") if name_id_element is not None else None
    email = first(email_attribute, EMAIL_ATTRIBUTES)
    if email is None and (name_format == EMAIL_FORMAT or "@" in name_id):
        email = name_id
    return Assertion(
        assertion_id=assertion_id,
        name_id=name_id,
        name_id_format=name_format,
        email=email.strip().lower() if email else None,
        name=first(name_attribute, NAME_ATTRIBUTES),
        attributes=attributes,
        expires_at=min(filter(None, (not_after, confirmed_until))),
    )
