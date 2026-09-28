"""Templates and their immutable published versions (ARCHITECTURE.md §7, Appendix B.5).

Built-ins have `organization_id IS NULL`: every organization reads them, only the admin role
writes them (`docextract migrate` upserts `templates/*.json`, D-004). `template_versions` carries a
denormalized `organization_id` so its RLS policy needs no join.

The organization's default template is its `settings.processing.default_template` (D-026); when
unset, the built-in marked `is_default` (invoice) applies.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKey, String, UniqueConstraint, false
from sqlalchemy.orm import Mapped, mapped_column

from docextract.db.base import Base, CreatedAt, UUIDv7PrimaryKey

TEMPLATE_VERSION_STATUSES = ("draft", "published")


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
    )

    template_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("templates.id", ondelete="CASCADE"))
    organization_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    version: Mapped[int]
    definition: Mapped[dict[str, Any]]
    compiled_schema: Mapped[dict[str, Any]]
    status: Mapped[str] = mapped_column(String(16))
    published_at: Mapped[datetime | None]
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
