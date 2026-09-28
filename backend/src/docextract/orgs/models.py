from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import String, text
from sqlalchemy.orm import Mapped, mapped_column

from docextract.db.base import Base, CreatedAt, UUIDv7PrimaryKey


class Organization(UUIDv7PrimaryKey, CreatedAt, Base):
    """The tenant. RLS on this table keys on `id` itself (a tenant sees only its own row)."""

    __tablename__ = "organizations"

    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(63), unique=True)
    plan_id: Mapped[uuid.UUID | None]  # FK to plans added in M8
    settings: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    storage_config_id: Mapped[uuid.UUID | None]  # FK to storage_configs added in M10
