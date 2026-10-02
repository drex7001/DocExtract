"""Imports every model module so `Base.metadata` is complete (Alembic autogenerate/check, tests)."""

from docextract import ratelimit as _ratelimit  # noqa: F401
from docextract.analytics import models as _analytics  # noqa: F401
from docextract.audit import models as _audit  # noqa: F401
from docextract.auth import models as _auth  # noqa: F401
from docextract.billing import models as _billing  # noqa: F401
from docextract.db.base import Base
from docextract.extractions import models as _extractions  # noqa: F401
from docextract.llm import models as _llm  # noqa: F401
from docextract.orgs import models as _orgs  # noqa: F401
from docextract.storage import models as _storage  # noqa: F401
from docextract.templates import models as _templates  # noqa: F401
from docextract.webhooks import models as _webhooks  # noqa: F401

metadata = Base.metadata
