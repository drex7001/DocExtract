"""Hardening (M11, ARCHITECTURE.md §6.3; D-020, D-043): the admin role passes Row-Level Security through a permissive
`admin_access` policy on every RLS table instead of the BYPASSRLS attribute, which managed PostgreSQL services (RDS,
Cloud SQL, Azure) don't let their master user grant. Tables created from now on get the policy from the RLS helpers;
this revision adds it to the existing ones (core's, and `ee/`'s when that branch is already applied). A database whose
admin role has BYPASSRLS keeps working as before.

Revision ID: 0011
Revises: 0010
Create Date: 2026-10-02
"""

from __future__ import annotations

from docextract.db.migration_helpers import ensure_admin_rls_access

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    ensure_admin_rls_access()


def downgrade() -> None:
    raise NotImplementedError("migrations are forward-only (ARCHITECTURE.md §19)")
