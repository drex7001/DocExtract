"""Webhook endpoints and deliveries (ARCHITECTURE.md §7, §13; D-016, D-031). Tenant tables with forced RLS
(migration 0005). Secrets are envelope-encrypted (`webhook_endpoints.secret_enc:<id>`); during the 24-hour
overlap after a rotation the previous secret still signs too.

A delivery's `url` is where it goes: the endpoint's URL, or an upload's per-request `webhook_url` (`kind =
override`), which is signed with the default endpoint's secret. `webhook_deliveries` rows are the delivery log.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKey, Index, LargeBinary, String, Text, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from docextract.db.base import Base, CreatedAt, UUIDv7PrimaryKey

EVENTS = ("extraction.completed", "extraction.needs_review", "extraction.failed", "extraction.approved")
TEST_EVENT = "webhook.test"
DELIVERY_STATUSES = ("pending", "succeeded", "failed", "cancelled")
DELIVERY_KINDS = ("endpoint", "override", "test")


class WebhookEndpoint(UUIDv7PrimaryKey, CreatedAt, Base):
    __tablename__ = "webhook_endpoints"
    __table_args__ = (
        Index("ix_webhook_endpoints_organization_id_created_at", "organization_id", "created_at"),
        Index(
            "uq_webhook_endpoints_default",
            "organization_id",
            unique=True,
            postgresql_where=text("is_default"),
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    url: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(String(200))
    events: Mapped[list[str]] = mapped_column(ARRAY(String(40)))
    enabled: Mapped[bool] = mapped_column(server_default=text("true"))
    is_default: Mapped[bool] = mapped_column(server_default=text("false"))
    secret_enc: Mapped[bytes] = mapped_column(LargeBinary)
    previous_secret_enc: Mapped[bytes | None] = mapped_column(LargeBinary)
    previous_secret_expires_at: Mapped[datetime | None]
    consecutive_failures: Mapped[int] = mapped_column(server_default=text("0"))
    disabled_at: Mapped[datetime | None]
    disabled_reason: Mapped[str | None] = mapped_column(String(64))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime]


class WebhookDelivery(UUIDv7PrimaryKey, CreatedAt, Base):
    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'succeeded', 'failed', 'cancelled')", name="status"),
        CheckConstraint("kind IN ('endpoint', 'override', 'test')", name="kind"),
        Index("ix_webhook_deliveries_organization_id_created_at", "organization_id", "created_at"),
        Index("ix_webhook_deliveries_endpoint_id_created_at", "endpoint_id", "created_at"),
        Index("ix_webhook_deliveries_created_at", "created_at"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    endpoint_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("webhook_endpoints.id", ondelete="SET NULL"))
    extraction_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("extractions.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(16))
    url: Mapped[str] = mapped_column(Text)
    event: Mapped[str] = mapped_column(String(40))
    event_id: Mapped[uuid.UUID]  # the payload's `evt_` id: the same across resends, for receivers to deduplicate
    payload: Mapped[dict[str, Any]]
    status: Mapped[str] = mapped_column(String(16))
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    next_attempt_at: Mapped[datetime | None]
    last_attempt_at: Mapped[datetime | None]
    last_status_code: Mapped[int | None]
    last_error: Mapped[str | None] = mapped_column(Text)
    response_snippet: Mapped[str | None] = mapped_column(Text)  # the first 1 KB of the last response body
    response_ms: Mapped[int | None]
    resend_of: Mapped[uuid.UUID | None]
    delivered_at: Mapped[datetime | None]
