"""Entry point for the `docextract.plugins` group.

Enterprise and Cloud features register their implementations here and activate only in cloud mode or with a
valid licence key (D-018): Paddle billing (M8, cloud mode); licence verification and SAML/SCIM follow in M10.
"""

from __future__ import annotations

from docextract.plugins import PluginRegistry


def register(registry: PluginRegistry) -> None:
    if registry.settings.deployment_mode == "cloud":
        from docextract_ee.billing_paddle.checkout import router as checkout_router
        from docextract_ee.billing_paddle.provider import PaddleBilling

        registry.add_billing_provider("paddle", PaddleBilling.from_settings)
        if registry.settings.billing_provider == "paddle":
            registry.add_router(checkout_router)
