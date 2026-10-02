"""A test SAML identity provider: its own RSA key and self-signed certificate, metadata, and signed responses with
knobs for every check the service provider makes (and for the attacks it must refuse). Import only after
`pytest.importorskip("docextract_ee")` — it needs signxml."""

from __future__ import annotations

import base64
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from lxml import etree
from signxml import XMLSigner

SAMLP = "urn:oasis:names:tc:SAML:2.0:protocol"
SAML = "urn:oasis:names:tc:SAML:2.0:assertion"


def _instant(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class SamlIdP:
    entity_id: str = "https://idp.example.test/saml"
    sso_url: str = "https://idp.example.test/sso"
    key: rsa.RSAPrivateKey = field(
        default_factory=lambda: rsa.generate_private_key(public_exponent=65537, key_size=2048)
    )
    certificate: x509.Certificate = field(init=False)

    def __post_init__(self) -> None:
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test IdP")])
        now = datetime.now(UTC)
        self.certificate = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(self.key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=365))
            .sign(self.key, hashes.SHA256())
        )

    @property
    def cert_pem(self) -> str:
        return self.certificate.public_bytes(serialization.Encoding.PEM).decode()

    @property
    def cert_b64(self) -> str:
        return base64.b64encode(self.certificate.public_bytes(serialization.Encoding.DER)).decode()

    def metadata(self) -> str:
        return (
            f'<md:EntityDescriptor xmlns:md="urn:oasis:names:tc:SAML:2.0:metadata" '
            f'xmlns:ds="http://www.w3.org/2000/09/xmldsig#" entityID="{self.entity_id}">'
            '<md:IDPSSODescriptor protocolSupportEnumeration="urn:oasis:names:tc:SAML:2.0:protocol">'
            f'<md:KeyDescriptor use="signing"><ds:KeyInfo><ds:X509Data><ds:X509Certificate>{self.cert_b64}'
            "</ds:X509Certificate></ds:X509Data></ds:KeyInfo></md:KeyDescriptor>"
            '<md:SingleSignOnService Binding="urn:oasis:names:tc:SAML:2.0:bindings:HTTP-Redirect" '
            f'Location="{self.sso_url}"/>'
            "</md:IDPSSODescriptor></md:EntityDescriptor>"
        )

    def assertion_xml(
        self,
        *,
        email: str,
        audience: str,
        recipient: str,
        in_response_to: str,
        now: datetime | None = None,
        name: str = "Ada Lovelace",
        issuer: str | None = None,
        lifetime: timedelta = timedelta(minutes=5),
        assertion_id: str | None = None,
        name_id: str | None = None,
    ) -> str:
        now = now or datetime.now(UTC)
        return (
            f'<saml:Assertion xmlns:saml="{SAML}" ID="{assertion_id or "_a" + secrets.token_hex(16)}" Version="2.0" '
            f'IssueInstant="{_instant(now)}">'
            f"<saml:Issuer>{issuer or self.entity_id}</saml:Issuer>"
            "<saml:Subject>"
            f'<saml:NameID Format="urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress">{name_id or email}'
            "</saml:NameID>"
            '<saml:SubjectConfirmation Method="urn:oasis:names:tc:SAML:2.0:cm:bearer">'
            f'<saml:SubjectConfirmationData InResponseTo="{in_response_to}" Recipient="{recipient}" '
            f'NotOnOrAfter="{_instant(now + lifetime)}"/>'
            "</saml:SubjectConfirmation></saml:Subject>"
            f'<saml:Conditions NotBefore="{_instant(now - timedelta(seconds=30))}" '
            f'NotOnOrAfter="{_instant(now + lifetime)}">'
            f"<saml:AudienceRestriction><saml:Audience>{audience}</saml:Audience></saml:AudienceRestriction>"
            "</saml:Conditions>"
            "<saml:AttributeStatement>"
            f'<saml:Attribute Name="email"><saml:AttributeValue>{email}</saml:AttributeValue></saml:Attribute>'
            f'<saml:Attribute Name="displayName"><saml:AttributeValue>{name}</saml:AttributeValue></saml:Attribute>'
            "</saml:AttributeStatement>"
            "</saml:Assertion>"
        )

    def sign(self, xml: str | etree._Element) -> etree._Element:
        element = etree.fromstring(xml) if isinstance(xml, str) else xml
        # Exclusive canonicalization, as identity providers use: the assertion's signature survives being embedded.
        signer = XMLSigner(c14n_algorithm="http://www.w3.org/2001/10/xml-exc-c14n#")
        signed: etree._Element = signer.sign(element, key=self.key, cert=[self.certificate])
        return signed

    def response(
        self,
        *,
        email: str,
        audience: str,
        acs_url: str,
        in_response_to: str,
        sign: str = "assertion",  # assertion | response | none
        status: str = "urn:oasis:names:tc:SAML:2.0:status:Success",
        **assertion: object,
    ) -> str:
        """A base64 SAMLResponse as the HTTP-POST binding carries it."""
        body = self.assertion_xml(
            email=email,
            audience=audience,
            recipient=acs_url,
            in_response_to=in_response_to,
            **assertion,  # type: ignore[arg-type]
        )
        if sign == "assertion":
            body = etree.tostring(self.sign(body)).decode()
        xml = (
            f'<samlp:Response xmlns:samlp="{SAMLP}" xmlns:saml="{SAML}" ID="_r{secrets.token_hex(16)}" Version="2.0" '
            f'IssueInstant="{_instant(datetime.now(UTC))}" Destination="{acs_url}" InResponseTo="{in_response_to}">'
            f"<saml:Issuer>{self.entity_id}</saml:Issuer>"
            f'<samlp:Status><samlp:StatusCode Value="{status}"/></samlp:Status>'
            f"{body}</samlp:Response>"
        )
        element = etree.fromstring(xml)
        if sign == "response":
            element = self.sign(element)
        return base64.b64encode(etree.tostring(element)).decode()


def wrap_attack(response_b64: str, evil_email: str) -> str:
    """Signature wrapping: keep the genuinely signed assertion (moved under an extension element where the signature
    still finds it) and put an unsigned assertion with another subject where a naive parser would read it."""
    root = etree.fromstring(base64.b64decode(response_b64))
    original = root.find(f"{{{SAML}}}Assertion")
    assert original is not None
    evil = etree.fromstring(etree.tostring(original))
    for signature in evil.findall("{http://www.w3.org/2000/09/xmldsig#}Signature"):
        evil.remove(signature)
    for element in evil.iter():
        if element.text and "@" in element.text:
            element.text = evil_email
    evil.set("ID", "_evil")
    extensions = etree.SubElement(root, f"{{{SAMLP}}}Extensions")
    root.remove(original)
    extensions.append(original)
    root.insert(2, evil)
    return base64.b64encode(etree.tostring(root)).decode()
