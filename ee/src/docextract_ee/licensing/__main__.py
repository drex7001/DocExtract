"""Licence tooling for the maintainers (never needed by a self-hoster):

    python -m docextract_ee.licensing keygen --out ~/.config/docextract/licence-signing
    python -m docextract_ee.licensing issue --key <private.pem> --licensee "Acme Corp" --seats 50 --expires 2027-10-31
    python -m docextract_ee.licensing inspect <licence key>

`keygen` writes the private key (PEM, mode 0600) outside the repository and prints the public key line to add to
`keys.TRUSTED_KEYS`. `issue` prints a licence key. `inspect` decodes one and says whether this build trusts it.
"""

from __future__ import annotations

import json
import os
import secrets
import sys
from datetime import UTC, datetime, time
from pathlib import Path

import click
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
    load_pem_private_key,
)

from docextract.edition import EE_FEATURES
from docextract_ee.licensing.keys import trusted_keys
from docextract_ee.licensing.token import LicenceError, decode_unverified, issue, key_id, verify


@click.group()
def main() -> None:
    """DocExtract Enterprise licence tooling."""


@main.command()
@click.option("--out", "out_dir", type=click.Path(file_okay=False, path_type=Path), required=True)
def keygen(out_dir: Path) -> None:
    """Create a signing key pair."""
    private_key = Ed25519PrivateKey.generate()
    kid = key_id(private_key.public_key())
    out_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = out_dir / f"{kid}.pem"
    pem = private_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(pem)
    raw = private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    click.echo(f"private key: {path} (keep it out of the repository)")
    click.echo("add to ee/src/docextract_ee/licensing/keys.py TRUSTED_PUBLIC_KEYS:")
    click.echo(f'    "{kid}": "{__import__("base64").b64encode(raw).decode()}",')


def _end_of_day(value: datetime) -> datetime:
    return datetime.combine(value.date(), time(23, 59, 59), tzinfo=UTC)


@main.command(name="issue")
@click.option("--key", "key_path", type=click.Path(dir_okay=False, exists=True, path_type=Path), required=True)
@click.option("--licensee", required=True)
@click.option("--seats", type=click.IntRange(min=1), default=None, help="Omit for unlimited seats.")
@click.option("--expires", type=click.DateTime(formats=["%Y-%m-%d"]), default=None, help="Omit for perpetual.")
@click.option("--feature", "features", multiple=True, type=click.Choice(EE_FEATURES), help="Default: all.")
def issue_command(
    key_path: Path, licensee: str, seats: int | None, expires: datetime | None, features: tuple[str, ...]
) -> None:
    """Print a licence key."""
    private_key = load_pem_private_key(key_path.read_bytes(), password=None)
    if not isinstance(private_key, Ed25519PrivateKey):
        raise click.ClickException("not an Ed25519 private key")
    token = issue(
        private_key,
        licence_id=f"lic_{secrets.token_hex(8)}",
        licensee=licensee,
        seats=seats,
        features=features or EE_FEATURES,
        issued_at=datetime.now(UTC),
        expires_at=_end_of_day(expires) if expires is not None else None,
    )
    click.echo(token)


@main.command()
@click.argument("token")
def inspect(token: str) -> None:
    """Decode a licence key and check it against this build's trusted keys."""
    try:
        click.echo(json.dumps(decode_unverified(token), indent=2))
        verify(token, trusted_keys())
    except LicenceError as exc:
        click.echo(f"NOT VALID: {exc}", err=True)
        sys.exit(1)
    click.echo("valid: signed by a trusted key")


if __name__ == "__main__":  # pragma: no cover
    main()
