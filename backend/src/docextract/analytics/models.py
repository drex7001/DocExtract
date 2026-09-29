"""Rollups written by the pipeline (Appendix C.1 step 12) and read by the dashboards (M9):
`usage_daily` per organization and UTC day, and `field_corrections` — per template version, field and
day, how many results contained the field (`extracted_count`, the baseline) and how many approvals
corrected it (`corrected_count`). Tenant tables with forced RLS (migration 0004)."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal

from sqlalchemy import ForeignKey, Numeric, String, text
from sqlalchemy.orm import Mapped, mapped_column

from docextract.db.base import Base


class UsageDaily(Base):
    __tablename__ = "usage_daily"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True
    )
    date: Mapped[dt.date] = mapped_column(primary_key=True)
    documents: Mapped[int] = mapped_column(server_default=text("0"))
    pages: Mapped[int] = mapped_column(server_default=text("0"))
    auto_completed: Mapped[int] = mapped_column(server_default=text("0"))
    needs_review: Mapped[int] = mapped_column(server_default=text("0"))
    failed: Mapped[int] = mapped_column(server_default=text("0"))
    llm_cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), server_default=text("0"))
    fallback_calls: Mapped[int] = mapped_column(server_default=text("0"))


class FieldCorrection(Base):
    __tablename__ = "field_corrections"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True
    )
    template_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("template_versions.id", ondelete="CASCADE"), primary_key=True
    )
    field_path: Mapped[str] = mapped_column(String(255), primary_key=True)
    date: Mapped[dt.date] = mapped_column(primary_key=True)
    extracted_count: Mapped[int] = mapped_column(server_default=text("0"))
    corrected_count: Mapped[int] = mapped_column(server_default=text("0"))
