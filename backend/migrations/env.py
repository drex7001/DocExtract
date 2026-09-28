"""Alembic environment. Run migrations through `docextract migrate` (docextract.db.migrate), which
opens an admin-role connection and passes it in `config.attributes["connection"]`."""

from __future__ import annotations

from alembic import context

from docextract.db.models import metadata

config = context.config
connection = config.attributes.get("connection")
if connection is None:
    raise RuntimeError("Run migrations with `docextract migrate`, not the alembic CLI.")

context.configure(
    connection=connection,
    target_metadata=metadata,
    compare_type=True,
    # Procrastinate's tables are managed by vendored SQL, not by SQLAlchemy models.
    include_name=lambda name, type_, parent_names: not (name or "").startswith("procrastinate_"),
)
with context.begin_transaction():
    context.run_migrations()
