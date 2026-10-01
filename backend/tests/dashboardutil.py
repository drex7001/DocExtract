"""Dashboard API test helpers: a signed-in member in a browser-like client (`World`), more members of the
same organization, uploads through the dashboard, and a pipeline run on the Fake provider."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx
from fastapi import FastAPI

from docextract.app import create_app
from docextract.auth.models import User
from docextract.auth.permissions import Role
from docextract.config import Settings
from docextract.db.engine import Database
from docextract.ids import decode_public_id
from docextract.orgs.models import Membership, Organization

from . import apiutil, pipelineutil
from .authutil import API, ClientFactory, browser, create_org, create_user, login
from .conftest import make_settings


@dataclass
class World:
    app: FastAPI
    settings: Settings
    client: httpx.AsyncClient
    user: User
    org: Organization

    @property
    def headers(self) -> dict[str, str]:
        return {"X-DocExtract-Org": self.org.slug}

    async def get(self, path: str, **kwargs: Any) -> httpx.Response:
        return await self.client.get(f"{API}{path}", headers=self.headers, **kwargs)

    async def post(self, path: str, **kwargs: Any) -> httpx.Response:
        return await self.client.post(f"{API}{path}", headers=self.headers, **kwargs)

    async def upload(self, case: str = "injected-instructions", **fields: str) -> str:
        body, content_type = apiutil.multipart(
            [
                *((name, None, None, value.encode()) for name, value in fields.items()),
                ("file", f"{case}.pdf", "application/pdf", pipelineutil.seed_document(case)),
            ]
        )
        response = await self.client.post(
            f"{API}/extractions", content=body, headers={**self.headers, "Content-Type": content_type}
        )
        assert response.status_code == 202, response.text
        public_id: str = response.json()["id"]
        return public_id


async def make_world(
    make_client: ClientFactory, admin_db: Database, *, role: str = Role.DEVELOPER, **settings: object
) -> World:
    app_settings = make_settings(**settings)
    app = create_app(app_settings)
    user = await create_user(admin_db, name="Ada Reviewer")
    org = await create_org(admin_db, (user, role))
    client = await browser(make_client, app=app)
    assert (await login(client, user.email)).status_code == 200
    return World(app, app_settings, client, user, org)


async def join(world: World, make_client: ClientFactory, admin_db: Database, role: str) -> World:
    """Another member of the same organization, signed in with their own browser."""
    user = await create_user(admin_db, name=f"{role} member")
    async with admin_db.sessionmaker() as session, session.begin():
        session.add(Membership(organization_id=world.org.id, user_id=user.id, role=role))
    client = await browser(make_client, app=world.app)
    assert (await login(client, user.email)).status_code == 200
    return World(world.app, world.settings, client, user, world.org)


async def process(world: World, app_db: Database, public_id: str, llm: pipelineutil.FakeLLM | None = None) -> None:
    llm = llm or pipelineutil.fake_llm({"classify": ["a"], "extract": ["a"]})  # no escalation: review
    async with pipelineutil.pipeline_resources(world.settings, app_db, llm) as res:
        await pipelineutil.run_pipeline(res, world.org.id, decode_public_id("ext", public_id))
