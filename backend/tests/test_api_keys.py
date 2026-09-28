"""API keys (ARCHITECTURE.md §6.2): format, shown once, stored as prefix + SHA-256, scopes, revocation,
`last_used_at` throttling, and the `/v1` authentication dependency."""

from __future__ import annotations

import hashlib
from typing import Annotated

import httpx
import pytest
from fastapi import Depends
from sqlalchemy import select

from docextract.app import create_app
from docextract.auth.api_keys import ApiKeyContext, generate_key, key_prefix, require_scope
from docextract.auth.models import ApiKey
from docextract.auth.permissions import Role
from docextract.db.engine import Database
from docextract.ids import decode_public_id

from .authutil import API, ClientFactory, create_org, freeze_clock, signed_in
from .conftest import make_settings


async def _whoami(context: Annotated[ApiKeyContext, Depends(require_scope("extractions:read"))]) -> dict[str, str]:
    return {"org": str(context.org_id), "mode": context.mode}


async def _write(context: Annotated[ApiKeyContext, Depends(require_scope("extractions:write"))]) -> dict[str, str]:
    return {"ok": "yes"}


def _app_with_v1_probes() -> object:
    app = create_app(make_settings())
    app.add_api_route("/v1/_probe/read", _whoami, methods=["GET"])
    app.add_api_route("/v1/_probe/write", _write, methods=["POST"])
    return app


def test_key_format() -> None:
    new = generate_key("live")
    assert new.key.startswith("dx_live_")
    assert len(new.key) == len("dx_live_") + 32
    assert new.key[8:].isalnum()
    assert new.prefix == new.key[:16] == key_prefix(new.key)
    assert new.hash == hashlib.sha256(new.key.encode()).digest()
    assert generate_key("test").key.startswith("dx_test_")


async def test_create_list_use_and_revoke(
    make_client: ClientFactory, admin_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app_with_v1_probes()
    frozen = freeze_clock(monkeypatch)
    client, user = await signed_in(make_client, admin_db)
    org = await create_org(admin_db, (user, Role.DEVELOPER))
    headers = {"X-DocExtract-Org": org.slug}

    created = await client.post(
        f"{API}/org/api-keys", json={"name": "ERP", "scopes": ["extractions:read"]}, headers=headers
    )
    assert created.status_code == 201, created.text
    body = created.json()
    key = body["key"]
    assert (body["mode"], body["scopes"], body["prefix"]) == ("live", ["extractions:read"], key[:16])
    assert body["id"].startswith("key_")

    listed = (await client.get(f"{API}/org/api-keys", headers=headers)).json()
    assert "key" not in listed[0]  # shown once
    async with admin_db.sessionmaker() as session:
        row = (
            await session.execute(select(ApiKey).where(ApiKey.id == decode_public_id("key", body["id"])))
        ).scalar_one()
    assert row.hash == hashlib.sha256(key.encode()).digest()
    assert key.encode() not in row.hash
    assert row.last_used_at is None

    api = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://testserver")  # type: ignore[arg-type]
    async with app.router.lifespan_context(app):  # type: ignore[attr-defined]
        auth = {"Authorization": f"Bearer {key}"}
        ok = await api.get("/v1/_probe/read", headers=auth)
        assert ok.status_code == 200, ok.text
        assert ok.json() == {"org": str(org.id), "mode": "live"}

        scope = await api.post("/v1/_probe/write", headers=auth)
        assert scope.status_code == 403
        assert scope.json()["error"]["code"] == "insufficient_scope"

        async def last_used() -> object:
            async with admin_db.sessionmaker() as session:
                return (await session.execute(select(ApiKey.last_used_at).where(ApiKey.id == row.id))).scalar_one()

        first_use = await last_used()
        assert first_use == frozen.now
        frozen.advance(seconds=30)
        await api.get("/v1/_probe/read", headers=auth)
        assert await last_used() == first_use  # at most once a minute
        frozen.advance(seconds=31)
        await api.get("/v1/_probe/read", headers=auth)
        assert await last_used() == frozen.now

        revoked = await client.delete(f"{API}/org/api-keys/{body['id']}", headers=headers)
        assert revoked.status_code == 200
        after = await api.get("/v1/_probe/read", headers=auth)
        assert after.status_code == 403
        assert after.json()["error"]["code"] == "key_revoked"
    await api.aclose()
    listed = (await client.get(f"{API}/org/api-keys", headers=headers)).json()
    assert listed[0]["revoked_at"] is not None


@pytest.mark.parametrize(
    "authorization",
    [
        None,
        "Basic abc",
        "Bearer ",
        "Bearer dx_live_short",
        "Bearer dx_prod_" + "a" * 32,
        "Bearer dx_live_" + "a" * 32,  # well-formed, unknown
    ],
)
async def test_invalid_keys_get_401(authorization: str | None) -> None:
    app = _app_with_v1_probes()
    async with app.router.lifespan_context(app):  # type: ignore[attr-defined]
        api = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://testserver")  # type: ignore[arg-type]
        headers = {"Authorization": authorization} if authorization else {}
        response = await api.get("/v1/_probe/read", headers=headers)
        await api.aclose()
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_api_key"
    assert response.headers["WWW-Authenticate"] == "Bearer"


async def test_right_prefix_wrong_secret_is_rejected(make_client: ClientFactory, admin_db: Database) -> None:
    app = _app_with_v1_probes()
    client, user = await signed_in(make_client, admin_db)
    org = await create_org(admin_db, (user, Role.OWNER))
    key = (await client.post(f"{API}/org/api-keys", json={"name": "k"}, headers={"X-DocExtract-Org": org.slug})).json()[
        "key"
    ]
    forged = key[:16] + ("A" if key[16] != "A" else "B") + key[17:]
    async with app.router.lifespan_context(app):  # type: ignore[attr-defined]
        api = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://testserver")  # type: ignore[arg-type]
        response = await api.get("/v1/_probe/read", headers={"Authorization": f"Bearer {forged}"})
        await api.aclose()
    assert response.status_code == 401


async def test_reviewers_cannot_manage_keys_and_keys_are_per_org(
    make_client: ClientFactory, admin_db: Database
) -> None:
    reviewer_client, reviewer = await signed_in(make_client, admin_db)
    org = await create_org(admin_db, (reviewer, Role.REVIEWER))
    response = await reviewer_client.get(f"{API}/org/api-keys", headers={"X-DocExtract-Org": org.slug})
    assert response.status_code == 403

    owner_client, owner = await signed_in(make_client, admin_db)
    first = await create_org(admin_db, (owner, Role.OWNER))
    second = await create_org(admin_db, (owner, Role.OWNER))
    created = await owner_client.post(
        f"{API}/org/api-keys", json={"name": "k", "mode": "test"}, headers={"X-DocExtract-Org": first.slug}
    )
    assert created.json()["mode"] == "test"
    assert (await owner_client.get(f"{API}/org/api-keys", headers={"X-DocExtract-Org": second.slug})).json() == []
    other_org_revoke = await owner_client.delete(
        f"{API}/org/api-keys/{created.json()['id']}", headers={"X-DocExtract-Org": second.slug}
    )
    assert other_org_revoke.status_code == 404
