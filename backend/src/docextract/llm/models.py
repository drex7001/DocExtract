"""`llm_calls` (one row per LLM attempt, tenant data), `provider_health` (circuit-breaker state shared by all workers;
platform data, no organization) — ARCHITECTURE.md §7, §10.5; migration 0004 — and `llm_credentials`, an
organization's own provider keys (§10.3, M10; migration 0010)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, ForeignKey, Index, LargeBinary, Numeric, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from docextract.db.base import Base, CreatedAt, UUIDv7PrimaryKey


class LlmCall(UUIDv7PrimaryKey, CreatedAt, Base):
    __tablename__ = "llm_calls"
    __table_args__ = (
        CheckConstraint("purpose IN ('classify', 'extract', 'escalate')", name="purpose"),
        CheckConstraint("status IN ('ok', 'error', 'skipped')", name="status"),
        Index("ix_llm_calls_organization_id_created_at", "organization_id", "created_at"),
        Index("ix_llm_calls_created_at", "created_at"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    extraction_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("extractions.id", ondelete="CASCADE"), index=True)
    # Set for the calls of a template test run (D-035): they processed `extraction_id` but are not part of it.
    template_test_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("template_tests.id", ondelete="SET NULL"), index=True
    )
    purpose: Mapped[str] = mapped_column(String(16))
    provider: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(128))
    attempt: Mapped[int]
    fallback_depth: Mapped[int]
    status: Mapped[str] = mapped_column(String(16))
    error_class: Mapped[str | None] = mapped_column(String(32))
    input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    reasoning_tokens: Mapped[int]
    cached_tokens: Mapped[int]
    latency_ms: Mapped[int]
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    prompt_version: Mapped[int]
    # Made with the organization's own key (M10): the organization pays the provider; kept out of platform spend.
    byo: Mapped[bool] = mapped_column(server_default=text("false"))


BYO_PROVIDERS = ("openai", "anthropic", "gemini")


class LlmCredential(UUIDv7PrimaryKey, CreatedAt, Base):
    """An organization's own API key for one provider type, envelope-encrypted (`llm_credentials.api_key_enc:<id>`).
    Saved only after a test call with it succeeded; `key_hint` is its last four characters, for display."""

    __tablename__ = "llm_credentials"
    __table_args__ = (
        CheckConstraint("provider IN ('openai', 'anthropic', 'gemini')", name="provider"),
        UniqueConstraint("organization_id", "provider", name="uq_llm_credentials_organization_id_provider"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    provider: Mapped[str] = mapped_column(String(16))
    api_key_enc: Mapped[bytes] = mapped_column(LargeBinary)
    key_hint: Mapped[str] = mapped_column(String(8))
    base_url: Mapped[str | None] = mapped_column(Text)
    verified_at: Mapped[datetime]
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class ProviderHealth(Base):
    __tablename__ = "provider_health"
    __table_args__ = (CheckConstraint("state IN ('closed', 'open', 'half_open')", name="state"),)

    provider: Mapped[str] = mapped_column(String(64), primary_key=True)
    model: Mapped[str] = mapped_column(String(128), primary_key=True)
    state: Mapped[str] = mapped_column(String(16))
    open_count: Mapped[int]
    open_until: Mapped[datetime | None]
    probe_started_at: Mapped[datetime | None]
    last_error_class: Mapped[str | None] = mapped_column(String(32))
    updated_at: Mapped[datetime]
    # The operator console's kill-switch (M9): open until an operator closes it, whatever the calls say.
    forced_open: Mapped[bool] = mapped_column(server_default=text("false"))
    forced_reason: Mapped[str | None] = mapped_column(Text)
    forced_at: Mapped[datetime | None]
