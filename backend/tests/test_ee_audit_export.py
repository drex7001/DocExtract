"""Audit-log export (ee/, `audit_export`): CSV with a BOM and formula-guarded cells, or JSON Lines, for a date range,
oldest first, audited; refused without the edition. Skipped in the community build."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("docextract_ee")

from docextract import clock
from docextract.audit.models import AuditLogEntry
from docextract.db.engine import Database

from .authutil import API, ClientFactory
from .dashboardutil import make_world


async def test_audit_export(make_client: ClientFactory, admin_db: Database, enterprise: object) -> None:
    world = await make_world(make_client, admin_db, role="owner")
    now = clock.utcnow()
    async with admin_db.sessionmaker() as session, session.begin():
        for days, action, subject in (
            (10, "old.action", "x"),
            (1, "org.updated", "=HYPERLINK(1)"),
            (0, "member.removed", "y"),
        ):
            session.add(
                AuditLogEntry(
                    organization_id=world.org.id,
                    actor_user_id=world.user.id,
                    action=action,
                    subject=subject,
                    meta={"amount": "12.50"},
                    created_at=now - timedelta(days=days),
                )
            )
    since = (now - timedelta(days=2)).date().isoformat()
    until = now.date().isoformat()
    csv_response = await world.get("/org/audit-log/export", params={"from": since, "to": until})
    assert csv_response.status_code == 200, csv_response.text
    assert csv_response.headers["content-disposition"].startswith('attachment; filename="audit-log-')
    text = csv_response.content.decode("utf-8")
    assert text.startswith("﻿id,created_at,action")
    assert "old.action" not in text
    assert "'=HYPERLINK(1)" in text  # formula injection guard
    assert text.index("org.updated") < text.index("member.removed")  # oldest first

    jsonl = await world.get("/org/audit-log/export", params={"from": since, "to": until, "format": "jsonl"})
    lines = [json.loads(line) for line in jsonl.content.decode().splitlines()]
    assert [line["action"] for line in lines if line["action"] != "audit_log.exported"] == [
        "org.updated",
        "member.removed",
    ]
    assert lines[0]["actor_email"] == world.user.email
    assert lines[0]["meta"] == {"amount": "12.50"}

    backwards = await world.get("/org/audit-log/export", params={"from": until, "to": since})
    assert backwards.status_code == 400
    too_long = await world.get("/org/audit-log/export", params={"from": "2024-01-01", "to": "2025-06-01"})
    assert too_long.status_code == 400
    log = (await world.get("/org/audit-log")).json()["items"]
    assert log[0]["action"] == "audit_log.exported"


async def test_audit_export_needs_the_edition(make_client: ClientFactory, admin_db: Database) -> None:
    world = await make_world(make_client, admin_db, role="owner")
    today = datetime.now(UTC).date().isoformat()
    refused = await world.client.get(
        f"{API}/org/audit-log/export", params={"from": today, "to": today}, headers=world.headers
    )
    assert refused.status_code == 403
