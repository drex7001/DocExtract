"""Extractions, their results, and upload idempotency keys (ARCHITECTURE.md §7, §9).

Tenant tables with forced RLS. `extraction_results.organization_id` is denormalized (D-004). A
deleted extraction stays as a tombstone (`deleted_at` set, files and results purged, client data
cleared) so usage and the audit trail keep their references (D-026); the API treats it as gone.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    ARRAY,
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from docextract.db.base import Base, CreatedAt, UUIDv7PrimaryKey

STATUSES = ("queued", "processing", "completed", "needs_review", "approved", "failed")
RUNNING_STATUSES = frozenset({"queued", "processing"})
RESULT_KINDS = ("raw", "validated", "corrected")
LLM_ROUTES = ("extract", "escalate")


class Extraction(UUIDv7PrimaryKey, CreatedAt, Base):
    __tablename__ = "extractions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'processing', 'completed', 'needs_review', 'approved', 'failed')", name="status"
        ),
        CheckConstraint("source IN ('api', 'dashboard')", name="source"),
        CheckConstraint("mode IN ('live', 'test')", name="mode"),
        CheckConstraint("input_route IS NULL OR input_route IN ('text', 'image', 'mixed')", name="input_route"),
        CheckConstraint("llm_route IN ('extract', 'escalate')", name="llm_route"),
        Index("ix_extractions_organization_id_id", "organization_id", "id"),
        Index("ix_extractions_organization_id_status_id", "organization_id", "status", "id"),
        Index("ix_extractions_organization_id_created_at", "organization_id", "created_at"),
        Index(
            "ix_extractions_retention", "created_at", postgresql_where=text("purged_at IS NULL AND deleted_at IS NULL")
        ),
        Index("ix_extractions_failed_completed_at", "completed_at", postgresql_where=text("status = 'failed'")),
        Index(
            "ix_extractions_storage_config_id",
            "storage_config_id",
            postgresql_where=text("storage_config_id IS NOT NULL"),
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    api_key_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("api_keys.id", ondelete="SET NULL"))
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    source: Mapped[str] = mapped_column(String(16))
    mode: Mapped[str] = mapped_column(String(8))  # live | test: test keys are never billed (§6.2)
    template_key: Mapped[str] = mapped_column(String(64))  # the requested key, or "auto"
    template_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("template_versions.id"))
    status: Mapped[str] = mapped_column(String(16))
    failure_code: Mapped[str | None] = mapped_column(String(32))
    failure_message: Mapped[str | None] = mapped_column(Text)
    file_name: Mapped[str | None] = mapped_column(String(255))
    file_mime: Mapped[str] = mapped_column(String(64))
    file_size: Mapped[int] = mapped_column(BigInteger)
    file_sha256: Mapped[str | None] = mapped_column(String(64))
    storage_key: Mapped[str | None] = mapped_column(String(512))
    # The organization's own bucket the files were written to (M10, §8.3); NULL: the platform store.
    storage_config_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("storage_configs.id", ondelete="RESTRICT"))
    page_count: Mapped[int | None]  # NULL: not countable at upload (encrypted/corrupt PDF, D-014)
    input_route: Mapped[str | None] = mapped_column(String(8))
    idempotency_key: Mapped[str | None] = mapped_column(String(255))
    meta_data: Mapped[dict[str, Any]] = mapped_column("metadata", server_default=text("'{}'::jsonb"))
    webhook_url: Mapped[str | None] = mapped_column(Text)
    review_reasons: Mapped[list[str]] = mapped_column(ARRAY(String(32)), server_default=text("'{}'"))
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    billed_pages: Mapped[int] = mapped_column(server_default=text("0"))
    queued_at: Mapped[datetime]
    started_at: Mapped[datetime | None]
    completed_at: Mapped[datetime | None]
    approved_at: Mapped[datetime | None]
    approved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    deleted_at: Mapped[datetime | None]
    # Pipeline (M4): page images stored under pages/, classification of `auto` uploads, LLM spend so far
    # (the per-document cost cap spans retries), and since when every provider has been unavailable.
    rendered_pages: Mapped[int] = mapped_column(server_default=text("0"))
    classification: Mapped[dict[str, Any] | None]
    llm_cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), server_default=text("0"))
    unavailable_since: Mapped[datetime | None]
    # Dashboard (M6): a user re-run reprocesses the extraction in place as a new run (results carry their
    # run; the current run's are the extraction's result), optionally on the `escalate` route; the cost cap
    # applies per run. `search_text`: file name and key field values for the documents search. `purged_at`:
    # files and result data removed by the organization's retention period (§8.3).
    run: Mapped[int] = mapped_column(server_default=text("1"))
    llm_route: Mapped[str] = mapped_column(String(16), server_default=text("'extract'"))
    run_llm_cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), server_default=text("0"))
    search_text: Mapped[str | None] = mapped_column(Text)
    purged_at: Mapped[datetime | None]


class ExtractionResult(UUIDv7PrimaryKey, CreatedAt, Base):
    __tablename__ = "extraction_results"
    __table_args__ = (CheckConstraint("kind IN ('raw', 'validated', 'corrected')", name="kind"),)

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    extraction_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("extractions.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    data: Mapped[dict[str, Any] | None]
    validation: Mapped[dict[str, Any] | None]
    provider: Mapped[str | None] = mapped_column(String(32))
    model: Mapped[str | None] = mapped_column(String(128))
    fallback_depth: Mapped[int | None]  # > 0: produced by a fallback route entry
    run: Mapped[int] = mapped_column(server_default=text("1"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class IdempotencyKey(UUIDv7PrimaryKey, CreatedAt, Base):
    """`Idempotency-Key` of an upload, per organization, kept 24 h (D-014)."""

    __tablename__ = "idempotency_keys"
    __table_args__ = (UniqueConstraint("organization_id", "key", name="uq_idempotency_keys_organization_id_key"),)

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    key: Mapped[str] = mapped_column(String(255))
    file_sha256: Mapped[str] = mapped_column(String(64))
    extraction_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("extractions.id", ondelete="CASCADE"))
    expires_at: Mapped[datetime] = mapped_column(index=True)
