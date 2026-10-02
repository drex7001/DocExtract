"""`storage_configs`: an organization's own bucket (ARCHITECTURE.md §8.3, M10; migration 0010).

A row is written only after the write/read/delete probe passed. Credentials and backend options are one
envelope-encrypted JSON object (`options_enc`, context `storage_configs.options_enc:<id>`). Switching to another bucket
(or back to the platform store) *retires* the row instead of deleting it: documents keep being read from the bucket
they were written to (`extractions.storage_config_id`), until retention or deletion removes them.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, LargeBinary, Text
from sqlalchemy.orm import Mapped, mapped_column

from docextract.db.base import Base, CreatedAt, UUIDv7PrimaryKey


class StorageConfig(UUIDv7PrimaryKey, CreatedAt, Base):
    __tablename__ = "storage_configs"

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    url: Mapped[str] = mapped_column(Text)
    options_enc: Mapped[bytes] = mapped_column(LargeBinary)
    verified_at: Mapped[datetime]
    retired_at: Mapped[datetime | None]
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
