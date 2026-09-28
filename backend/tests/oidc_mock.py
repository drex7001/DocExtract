"""An in-process OpenID provider for tests: discovery, JWKS, and a token endpoint that checks the
client credentials and the PKCE verifier, issuing RS256-signed ID tokens."""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
from joserfc import jwt
from joserfc.jwk import KeySet, RSAKey


@dataclass
class _Grant:
    claims: dict[str, Any]
    challenge: str
    redirect_uri: str


@dataclass
class MockIdP:
    issuer: str = "https://idp.test"
    client_id: str = "client-1"
    client_secret: str = "secret-1"
    discovery_issuer: str | None = None  # Microsoft multi-tenant publishes a "{tenantid}" template
    discovery_path: str | None = None  # defaults to <issuer>/.well-known/openid-configuration
    grants: dict[str, _Grant] = field(default_factory=dict)
    token_requests: list[dict[str, str]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.key = RSAKey.generate_key(2048, parameters={"kid": "k1", "use": "sig", "alg": "RS256"})
        self.published_keys = [self.key]

    def rotate_key(self) -> None:
        self.key = RSAKey.generate_key(2048, parameters={"kid": f"k{len(self.published_keys) + 1}", "alg": "RS256"})
        self.published_keys.append(self.key)

    @property
    def base(self) -> str:
        parsed = urlparse(self.issuer)
        return f"{parsed.scheme}://{parsed.netloc}"

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url).split("?", 1)[0]
        if url == (self.discovery_path or f"{self.issuer}/.well-known/openid-configuration"):
            return httpx.Response(
                200,
                json={
                    "issuer": self.discovery_issuer or self.issuer,
                    "authorization_endpoint": f"{self.base}/authorize",
                    "token_endpoint": f"{self.base}/token",
                    "jwks_uri": f"{self.base}/jwks",
                    "id_token_signing_alg_values_supported": ["RS256", "none", "HS256"],
                    "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post"],
                },
            )
        if url == f"{self.base}/jwks":
            return httpx.Response(200, json=KeySet(self.published_keys).as_dict(private=False))
        if url == f"{self.base}/token" and request.method == "POST":
            form = {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
            self.token_requests.append(form)
            expected_auth = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
            if request.headers.get("authorization") != f"Basic {expected_auth}":
                return httpx.Response(401, json={"error": "invalid_client"})
            grant = self.grants.pop(form.get("code", ""), None)
            verifier = form.get("code_verifier", "")
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            if grant is None or challenge != grant.challenge or form.get("redirect_uri") != grant.redirect_uri:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(
                200,
                json={
                    "access_token": "at-" + secrets.token_hex(8),
                    "token_type": "Bearer",
                    "id_token": self.sign(grant.claims),
                },
            )
        return httpx.Response(404)

    def sign(self, claims: dict[str, Any], key: RSAKey | None = None) -> str:
        signing_key = key or self.key
        return jwt.encode({"alg": "RS256", "kid": signing_key.kid}, claims, signing_key)

    def authorize(self, authorize_url: str, *, sub: str = "subject-1", **overrides: Any) -> str:
        """Play the provider's login page: remember PKCE + nonce, return an authorization code.
        Claim overrides set to None are removed."""
        query = {key: values[0] for key, values in parse_qs(urlparse(authorize_url).query).items()}
        assert query["response_type"] == "code"
        assert query["code_challenge_method"] == "S256"
        assert query["client_id"] == self.client_id
        assert "openid" in query["scope"].split()
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "sub": sub,
            "aud": self.client_id,
            "iat": now,
            "exp": now + 300,
            "nonce": query["nonce"],
            "email": f"{sub}@example.com",
            "email_verified": True,
            "name": "Idp User",
        }
        claims.update(overrides)
        claims = {key: value for key, value in claims.items() if value is not None}
        code = secrets.token_urlsafe(16)
        self.grants[code] = _Grant(claims=claims, challenge=query["code_challenge"], redirect_uri=query["redirect_uri"])
        return code
