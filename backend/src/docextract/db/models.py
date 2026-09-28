"""Imports every model module so `Base.metadata` is complete (Alembic autogenerate/check, tests)."""

from docextract.db.base import Base
from docextract.orgs import models as _orgs  # noqa: F401

metadata = Base.metadata
