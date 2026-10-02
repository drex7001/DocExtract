"""Entry point for the `docextract.plugins` group.

The ee plugin always contributes its schema (the `ee` Alembic branch), its models and its routes, so the image and the
dashboard client are the same everywhere; what it *activates* depends on the edition (D-018): in cloud mode every
Enterprise feature follows the organization's plan, self-hosted the verified licence names them (`docextract.edition`),
and every ee route checks its feature on each request — a licence that expires while the server runs switches the
features off after the grace period without a restart. Paddle billing is registered in cloud mode only.
"""

from __future__ import annotations

from pathlib import Path

from docextract.plugins import PluginRegistry
from docextract_ee.licensing.status import check_licence, load_licence

MIGRATIONS = Path(__file__).resolve().parent / "migrations" / "versions"


def register(registry: PluginRegistry) -> None:
    settings = registry.settings
    licence, error = load_licence(settings)
    registry.set_ee(licence=licence, licence_error=error)
    registry.add_migrations(MIGRATIONS)
    registry.add_models("docextract_ee.models")
    registry.add_doctor_check(check_licence)

    from docextract_ee.audit_export.routes import router as audit_export_router
    from docextract_ee.domains.routes import admin_router as domains_admin_router
    from docextract_ee.domains.routes import router as domains_router
    from docextract_ee.licensing.routes import router as licence_router
    from docextract_ee.roles.routes import router as roles_router
    from docextract_ee.scim.manage_routes import router as scim_manage_router
    from docextract_ee.scim.routes import router as scim_router
    from docextract_ee.sso_saml import routes as saml

    registry.add_internal_router(roles_router)
    registry.add_internal_router(domains_router)
    registry.add_internal_router(domains_admin_router)
    registry.add_internal_router(saml.settings_router)
    registry.add_internal_router(saml.discovery_router)
    registry.add_internal_router(scim_manage_router)
    registry.add_internal_router(audit_export_router)
    registry.add_internal_router(licence_router)
    registry.add_router(saml.public_router)
    registry.add_router(scim_router)
    registry.add_login_guard(saml.enforce_sso_guard)

    if settings.deployment_mode == "cloud":
        from docextract_ee.billing_paddle.checkout import router as checkout_router
        from docextract_ee.billing_paddle.provider import PaddleBilling

        registry.add_billing_provider("paddle", PaddleBilling.from_settings)
        if settings.billing_provider == "paddle":
            registry.add_router(checkout_router)
