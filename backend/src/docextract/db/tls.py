"""TLS to PostgreSQL for both drivers (ARCHITECTURE.md §17 "TLS everywhere").

Database URLs take libpq's parameters — `sslmode` (disable | allow | prefer | require | verify-ca | verify-full),
`sslrootcert`, `sslcert`, `sslkey` — and asyncpg's `ssl` as an alias of `sslmode`. The API and workers talk to the
database through two drivers that don't agree on them: asyncpg (SQLAlchemy) refuses `sslmode` and psycopg (the
Procrastinate worker) refuses `ssl`. `asyncpg_url_and_ssl` turns the parameters into asyncpg's `ssl` argument;
`libpq_conninfo` gives psycopg a libpq URI. Both follow libpq's meaning: `require` encrypts and, like libpq, verifies
the server against a root certificate when one is given; `verify-full` also checks the host name.

`DOCEXTRACT_DATABASE_CA_CERT_PEM` supplies the root certificate inline (an ECS task can't mount a file; RDS uses its
own certificate authorities) when the URL names no `sslrootcert`.
"""

from __future__ import annotations

import hashlib
import os
import ssl
import tempfile
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

SSL_MODES = ("disable", "allow", "prefer", "require", "verify-ca", "verify-full")
_TLS_PARAMS = frozenset({"ssl", "sslmode", "sslrootcert", "sslcert", "sslkey"})


class DatabaseTLSError(ValueError):
    """A database URL's TLS parameters can't be used."""


def tls_params(url: str) -> dict[str, str]:
    """The URL's TLS parameters, `ssl` folded into `sslmode`; raises on an unknown mode."""
    query = dict(parse_qsl(urlsplit(url).query, keep_blank_values=True))
    params = {key: value for key, value in query.items() if key in _TLS_PARAMS}
    alias = params.pop("ssl", None)
    if alias is not None:
        params.setdefault("sslmode", alias)
    mode = params.get("sslmode")
    if mode is not None and mode not in SSL_MODES:
        raise DatabaseTLSError(f"sslmode={mode!r} is not one of {', '.join(SSL_MODES)}")
    return params


def _without_tls(url: str) -> str:
    parts = urlsplit(url)
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key not in _TLS_PARAMS]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def asyncpg_url_and_ssl(url: str, ca_pem: str | None = None) -> tuple[str, ssl.SSLContext | str | bool | None]:
    """The SQLAlchemy URL without TLS parameters, and the `ssl` argument for asyncpg (None: driver default)."""
    params = tls_params(url)
    mode = params.get("sslmode")
    root = params.get("sslrootcert")
    has_root = root is not None or ca_pem is not None
    if mode is None:  # libpq's default, `prefer`: certificates named without a mode aren't used
        return (_without_tls(url) if params else url), None
    if mode == "disable":
        return _without_tls(url), False
    if mode in ("allow", "prefer"):
        return _without_tls(url), mode
    context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=root, cadata=ca_pem if root is None else None)
    if mode == "require" and not has_root:
        # libpq's `require` without a root certificate: encrypted, the server not verified.
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    elif mode != "verify-full":
        context.check_hostname = False  # require (with a root certificate) and verify-ca check the chain only
    if "sslcert" in params:
        context.load_cert_chain(params["sslcert"], params.get("sslkey"))
    return _without_tls(url), context


def ca_file(ca_pem: str) -> str:
    """A private file holding `ca_pem` (libpq reads root certificates from files only); one per distinct PEM."""
    digest = hashlib.sha256(ca_pem.encode()).hexdigest()[:16]
    path = Path(tempfile.gettempdir()) / f"docextract-db-ca-{digest}.pem"
    if not path.exists():
        descriptor, staging = tempfile.mkstemp(prefix="docextract-db-ca-", suffix=".pem")
        with os.fdopen(descriptor, "w") as handle:
            handle.write(ca_pem)
        os.replace(staging, path)
    return str(path)


def libpq_conninfo(url: str, ca_pem: str | None = None) -> str:
    """A libpq URI for psycopg from a SQLAlchemy asyncpg URL: `ssl=` becomes `sslmode=`, the inline root certificate a
    file."""
    parts = urlsplit(url)
    params = tls_params(url)
    if ca_pem is not None and "sslrootcert" not in params and params.get("sslmode") not in (None, "disable"):
        params["sslrootcert"] = ca_file(ca_pem)
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key not in _TLS_PARAMS]
    query += sorted(params.items())
    return urlunsplit(("postgresql", parts.netloc, parts.path, urlencode(query), parts.fragment))
