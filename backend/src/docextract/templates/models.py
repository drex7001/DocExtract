"""Templates, their versions and test runs (ARCHITECTURE.md §7, Appendix B.5).

Built-ins have `organization_id IS NULL`: every organization reads them, only the admin role
writes them (`docextract migrate` upserts `templates/*.json`, D-004). `template_versions` carries a
denormalized `organization_id` so its RLS policy needs no join.

An organization's template has at most one `draft` version — the builder's working copy, numbered one
above the highest version and saved with a `revision` that guards concurrent edits — and any number of
immutable `published` ones (M7). A `template_tests` row is one test-on-sample run of a draft (D-035): the
definition it ran, the sample document, and the result, kept 24 h.

The organization's default template is its `settings.processing.default_template` (D-026); when
unset, the built-in marked `is_default` (invoice) applies.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKey, Index, Numeric, String, Text, UniqueConstraint, false, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from docextract.db.base import Base, CreatedAt, UUIDv7PrimaryKey

TEMPLATE_VERSION_STATUSES = ("draft", "published")
TEST_STATUSES = ("queued", "processing", "completed", "needs_review", "failed")


class Template(UUIDv7PrimaryKey, CreatedAt, Base):
    __tablename__ = "templates"
    __table_args__ = (
        UniqueConstraint(
            "organization_id", "key", name="uq_templates_organization_id_key", postgresql_nulls_not_distinct=True
        ),
    )

    organization_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    key: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(200))
    document_type: Mapped[str] = mapped_column(String(64))
    is_default: Mapped[bool] = mapped_column(server_default=false())
    archived_at: Mapped[datetime | None]


class TemplateVersion(UUIDv7PrimaryKey, CreatedAt, Base):
    __tablename__ = "template_versions"
    __table_args__ = (
        UniqueConstraint("template_id", "version", name="uq_template_versions_template_id_version"),
        CheckConstraint("status IN ('draft', 'published')", name="status"),
        CheckConstraint("version >= 1", name="version_positive"),
        Index("uq_template_versions_one_draft", "template_id", unique=True, postgresql_where=text("status = 'draft'")),
    )

    template_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("templates.id", ondelete="CASCADE"))
    organization_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    version: Mapped[int]
    definition: Mapped[dict[str, Any]]
    compiled_schema: Mapped[dict[str, Any]]
    status: Mapped[str] = mapped_column(String(16))
    published_at: Mapped[datetime | None]
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    revision: Mapped[int] = mapped_column(server_default=text("1"))  # bumped by every draft save
    updated_at: Mapped[datetime | None]  # last draft save
    published_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class TemplateTest(UUIDv7PrimaryKey, CreatedAt, Base):
    __tablename__ = "template_tests"
    __table_args__ = (
        CheckConstraint("status IN ('queued', 'processing', 'completed', 'needs_review', 'failed')", name="status"),
        Index("ix_template_tests_template_id_created_at", "template_id", "created_at"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    template_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("templates.id", ondelete="CASCADE"))
    extraction_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("extractions.id", ondelete="CASCADE"), index=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(16))
    # The definition that ran and what came out; nulled 24 h later (`purge_template_test_data`).
    definition: Mapped[dict[str, Any] | None]
    compiled_schema: Mapped[dict[str, Any] | None]
    data: Mapped[dict[str, Any] | None]
    validation: Mapped[dict[str, Any] | None]
    review_reasons: Mapped[list[str] | None] = mapped_column(JSONB)
    provider: Mapped[str | None] = mapped_column(String(64))
    model: Mapped[str | None] = mapped_column(String(128))
    fallback_depth: Mapped[int | None]
    escalated: Mapped[bool] = mapped_column(server_default=false())
    input_route: Mapped[str | None] = mapped_column(String(16))
    pages: Mapped[int] = mapped_column(server_default=text("0"))
    billed_pages: Mapped[int] = mapped_column(server_default=text("0"))
    llm_cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), server_default=text("0"))
    failure_code: Mapped[str | None] = mapped_column(String(32))
    failure_message: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    purged_at: Mapped[datetime | None]
