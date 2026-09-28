"""OpenID Connect login with instance-wide providers (ARCHITECTURE.md §6.1, D-013): Google, Microsoft
and one generic issuer, configured through `DOCEXTRACT_OIDC_*`.

Authorization-code flow with PKCE (S256), `state` and `nonce`. Authlib provides the protocol pieces
(PKCE challenge, ID-token claim validation); joserfc verifies the signature against the provider's
JWKS; the three HTTP calls (discovery, JWKS, token) use httpx directly (Authlib's httpx client
integration is being moved to a new package — see D-025).

Email trust (D-024): an email counts as verified only when the provider asserts it — Google and generic
issuers through `email_verified`, Microsoft only through `xms_edov` (its `email` claim is mutable).
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Literal

import httpx
from authlib.common.security import generate_token
from authlib.oauth2.rfc7636 import create_s256_code_challenge
from authlib.oidc.core import CodeIDToken
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import KeySet

from docextract import clock
from docextract.config import Settings

ProviderId = Literal["google", "microsoft", "generic"]
_ASYMMETRIC_ALGS = frozenset({"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"})
_MICROSOFT_MULTITENANT = frozenset({"common", "organizations", "consumers"})
_CACHE_TTL_S = 3600
_LEEWAY_S = 60


class OIDCError(Exception):
    """Login can't proceed; `code` is shown to the SPA (`/login#error=<code>`)."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code


@dataclass(frozen=True)
class OIDCProvider:
    id: ProviderId
    name: str
    issuer: str
    client_id: str
    client_secret: str
    # Microsoft's multi-tenant endpoints publish issuer "https://login.microsoftonline.com/{tenantid}/v2.0".
    issuer_per_tenant: bool = False


@dataclass(frozen=True)
class OIDCIdentity:
    subject: str
    email: str | None
    email_verified: bool
    name: str | None


def configured_providers(settings: Settings) -> dict[str, OIDCProvider]:
    providers: dict[str, OIDCProvider] = {}
    if settings.oidc_google_client_id and settings.oidc_google_client_secret:
        providers["google"] = OIDCProvider(
            id="google",
            name="Google",
            issuer="https://accounts.google.com",
            client_id=settings.oidc_google_client_id,
            client_secret=settings.oidc_google_client_secret.get_secret_value(),
        )
    if settings.oidc_microsoft_client_id and settings.oidc_microsoft_client_secret:
        tenant = settings.oidc_microsoft_tenant
        providers["microsoft"] = OIDCProvider(
            id="microsoft",
            name="Microsoft",
            issuer=f"https://login.microsoftonline.com/{tenant}/v2.0",
            client_id=settings.oidc_microsoft_client_id,
            client_secret=settings.oidc_microsoft_client_secret.get_secret_value(),
            issuer_per_tenant=tenant in _MICROSOFT_MULTITENANT,
        )
    if settings.oidc_generic_client_id and settings.oidc_generic_client_secret and settings.oidc_generic_issuer:
        providers["generic"] = OIDCProvider(
            id="generic",
            name=settings.oidc_generic_name,
            issuer=settings.oidc_generic_issuer.rstrip("/"),
            client_id=settings.oidc_generic_client_id,
            client_secret=settings.oidc_generic_client_secret.get_secret_value(),
        )
    return providers


@dataclass(frozen=True)
class AuthorizationRequest:
    url: str
    state: str
    nonce: str
    code_verifier: str


def _truthy(value: object) -> bool:
    return value is True or (isinstance(value, str) and value.lower() == "true") or value == 1


class OIDCClient:
    """Discovery + JWKS cached per issuer; `transport` lets tests plug in a mock provider."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, timeout_s: float = 10.0) -> None:
        self._transport = transport
        self._timeout_s = timeout_s
        self._metadata: dict[str, tuple[float, dict[str, Any]]] = {}
        self._jwks: dict[str, tuple[float, dict[str, Any]]] = {}

    def _http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=self._transport, timeout=self._timeout_s, follow_redirects=False)

    async def _get_json(self, url: str) -> dict[str, Any]:
        try:
            async with self._http() as client:
                response = await client.get(url, headers={"Accept": "application/json"})
                response.raise_for_status()
                data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise OIDCError("oidc_provider_error", f"GET {url} failed: {exc}") from exc
        if not isinstance(data, dict):
            raise OIDCError("oidc_provider_error", f"GET {url} returned no JSON object")
        return data

    async def metadata(self, provider: OIDCProvider) -> dict[str, Any]:
        cached = self._metadata.get(provider.issuer)
        if cached and time.monotonic() - cached[0] < _CACHE_TTL_S:
            return cached[1]
        data = await self._get_json(f"{provider.issuer}/.well-known/openid-configuration")
        expected = provider.issuer
        published = str(data.get("issuer", ""))
        if provider.issuer_per_tenant:
            if "{tenantid}" not in published:
                raise OIDCError("oidc_provider_error", "multi-tenant issuer template missing")
        elif published.rstrip("/") != expected:
            raise OIDCError("oidc_provider_error", f"discovery issuer {published!r} != {expected!r}")
        for field in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            if not isinstance(data.get(field), str) or not data[field].startswith("https://"):
                raise OIDCError("oidc_provider_error", f"discovery document lacks an https {field}")
        self._metadata[provider.issuer] = (time.monotonic(), data)
        return data

    async def _key_set(self, metadata: dict[str, Any], *, force: bool) -> KeySet:
        uri = str(metadata["jwks_uri"])
        cached = self._jwks.get(uri)
        if force or not cached or time.monotonic() - cached[0] >= _CACHE_TTL_S:
            cached = (time.monotonic(), await self._get_json(uri))
            self._jwks[uri] = cached
        try:
            return KeySet.import_key_set(cached[1])  # type: ignore[arg-type]
        except (JoseError, ValueError, KeyError, TypeError) as exc:
            raise OIDCError("oidc_provider_error", f"invalid JWKS: {exc}") from exc

    async def authorization_request(self, provider: OIDCProvider, redirect_uri: str) -> AuthorizationRequest:
        metadata = await self.metadata(provider)
        state, nonce, verifier = generate_token(32), generate_token(32), generate_token(64)
        params = {
            "response_type": "code",
            "client_id": provider.client_id,
            "redirect_uri": redirect_uri,
            "scope": "openid email profile",
            "state": state,
            "nonce": nonce,
            "code_challenge": create_s256_code_challenge(verifier),
            "code_challenge_method": "S256",
        }
        url = str(httpx.URL(str(metadata["authorization_endpoint"])).copy_merge_params(params))
        return AuthorizationRequest(url=url, state=state, nonce=nonce, code_verifier=verifier)

    async def exchange_code(
        self, provider: OIDCProvider, *, code: str, redirect_uri: str, code_verifier: str, nonce: str
    ) -> OIDCIdentity:
        metadata = await self.metadata(provider)
        methods = metadata.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": code_verifier,
        }
        auth: httpx.BasicAuth | httpx._client.UseClientDefault = httpx.USE_CLIENT_DEFAULT
        if "client_secret_basic" in methods:
            auth = httpx.BasicAuth(provider.client_id, provider.client_secret)
        else:
            form.update(client_id=provider.client_id, client_secret=provider.client_secret)
        try:
            async with self._http() as client:
                response = await client.post(
                    str(metadata["token_endpoint"]), data=form, auth=auth, headers={"Accept": "application/json"}
                )
                token = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise OIDCError("oidc_provider_error", f"token request failed: {exc}") from exc
        if response.status_code != 200 or not isinstance(token, dict) or not token.get("id_token"):
            raise OIDCError("oidc_failed", f"token endpoint answered {response.status_code}")
        claims = await self.validate_id_token(
            provider, metadata, str(token["id_token"]), nonce=nonce, access_token=token.get("access_token")
        )
        return self._identity(provider, claims)

    async def validate_id_token(
        self,
        provider: OIDCProvider,
        metadata: dict[str, Any],
        id_token: str,
        *,
        nonce: str,
        access_token: object = None,
    ) -> dict[str, Any]:
        advertised = metadata.get("id_token_signing_alg_values_supported") or ["RS256"]
        algorithms = [alg for alg in advertised if alg in _ASYMMETRIC_ALGS] or ["RS256"]
        try:
            try:
                token = jwt.decode(id_token, await self._key_set(metadata, force=False), algorithms=algorithms)
            except JoseError:  # possibly a rotated key: refetch the JWKS once
                token = jwt.decode(id_token, await self._key_set(metadata, force=True), algorithms=algorithms)
        except (JoseError, ValueError) as exc:
            raise OIDCError("oidc_failed", f"ID token signature: {exc}") from exc

        issuer = str(metadata["issuer"])
        if provider.issuer_per_tenant:
            issuer = issuer.replace("{tenantid}", str(token.claims.get("tid", "")))
        params: dict[str, Any] = {"nonce": nonce, "client_id": provider.client_id}
        if isinstance(access_token, str):
            params["access_token"] = access_token
        claims = CodeIDToken(
            token.claims,
            token.header,
            {
                "iss": {"essential": True, "values": [issuer, issuer.rstrip("/")]},
                "aud": {"essential": True, "value": provider.client_id},
                "sub": {"essential": True},
                "exp": {"essential": True},
            },
            params,
        )
        try:
            claims.validate(now=int(clock.utcnow().timestamp()), leeway=_LEEWAY_S)
        except (JoseError, ValueError) as exc:
            raise OIDCError("oidc_failed", f"ID token claims: {exc}") from exc
        if not token.claims.get("nonce"):
            raise OIDCError("oidc_failed", "ID token has no nonce")
        return dict(token.claims)

    @staticmethod
    def _identity(provider: OIDCProvider, claims: dict[str, Any]) -> OIDCIdentity:
        email = claims.get("email")
        if provider.id == "microsoft":
            verified = _truthy(claims.get("xms_edov"))
        else:
            verified = _truthy(claims.get("email_verified"))
        name = claims.get("name")
        return OIDCIdentity(
            subject=str(claims["sub"]),
            email=str(email).strip().lower() if isinstance(email, str) and email.strip() else None,
            email_verified=verified,
            name=str(name) if isinstance(name, str) and name.strip() else None,
        )
