"""Rollups written by the pipeline (Appendix C.1 step 12) and read by the dashboards (§15): `usage_daily` per
organization and UTC day; `field_corrections` — per template version, field and day, how many results contained
the field (`extracted_count`, the baseline) and how many approvals corrected it (`corrected_count`);
`usage_breakdown_daily` — documents, pages and LLM cost per day by API key, template and source; and
`processing_times_daily` — a histogram of upload-to-finish times (M9). Tenant tables with forced RLS (migrations
0004, 0009)."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal

from sqlalchemy import CheckConstraint, ForeignKey, Numeric, SmallInteger, String, text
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
    # The part of `llm_cost_usd` paid with the organization's own keys (M10).
    byo_llm_cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), server_default=text("0"))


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


class UsageBreakdownDaily(Base):
    """`dimension`: `api_key` (`key` = the key's id; "" for dashboard uploads and template tests), `template` (the
    template key) or `source` (`api`, `dashboard`, `template_test`)."""

    __tablename__ = "usage_breakdown_daily"
    __table_args__ = (CheckConstraint("dimension IN ('api_key', 'template', 'source')", name="dimension"),)

    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True
    )
    date: Mapped[dt.date] = mapped_column(primary_key=True)
    dimension: Mapped[str] = mapped_column(String(16), primary_key=True)
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    documents: Mapped[int] = mapped_column(server_default=text("0"))
    pages: Mapped[int] = mapped_column(server_default=text("0"))
    llm_cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), server_default=text("0"))


class ProcessingTimeDaily(Base):
    """How many runs finished within each `DURATION_BUCKETS_S` bucket (queued → finished) per day."""

    __tablename__ = "processing_times_daily"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True
    )
    date: Mapped[dt.date] = mapped_column(primary_key=True)
    bucket: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    count: Mapped[int] = mapped_column(server_default=text("0"))
