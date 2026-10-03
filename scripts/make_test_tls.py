"""Generate the TLS fixtures of the TLS-only test PostgreSQL (`postgres-tls-test` in deploy/docker-compose.test.yml).

TEST ONLY — never use these files anywhere else. Writes deploy/postgres/test-tls/: a certificate authority (`ca.crt`), a
server certificate for localhost / 127.0.0.1 / postgres-tls-test signed by it (`server.crt`, `server.key`), and a
second, unrelated authority (`other-ca.crt`) that must be refused. Nothing is committed (keys are gitignored): `make
test-db` and CI run this first; existing files are kept unless `--force`.

    uv run python scripts/make_test_tls.py [--force]
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import sys
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

OUT = Path(__file__).resolve().parents[1] / "deploy" / "postgres" / "test-tls"
VALID = dt.timedelta(days=365 * 50)
START = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)


def _authority(name: str) -> tuple[ec.EllipticCurvePrivateKey, x509.Certificate]:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(START)
        .not_valid_after(START + VALID)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    return key, cert


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    names = ("ca.crt", "other-ca.crt", "server.crt", "server.key")
    if all((OUT / name).exists() for name in names) and "--force" not in sys.argv[1:]:
        print(f"{OUT}: fixtures exist (--force regenerates)")
        return
    ca_key, ca = _authority("DocExtract TEST ONLY database CA")
    _, other = _authority("DocExtract TEST ONLY unrelated CA")
    key = ec.generate_private_key(ec.SECP256R1())
    server = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")]))
        .issuer_name(ca.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(START)
        .not_valid_after(START + VALID)
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName("localhost"),
                    x509.DNSName("postgres-tls-test"),  # `make test-docker` reaches it by service name
                    x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                ]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(
                ca.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value
            ),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    (OUT / "ca.crt").write_bytes(ca.public_bytes(pem))
    (OUT / "other-ca.crt").write_bytes(other.public_bytes(pem))
    (OUT / "server.crt").write_bytes(server.public_bytes(pem))
    (OUT / "server.key").write_bytes(
        key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
