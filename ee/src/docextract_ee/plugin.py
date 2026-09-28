"""Entry point for the `docextract.plugins` group.

Enterprise and Cloud features (Paddle billing M8, licence verification + SAML/SCIM M10) register
their implementations here. They activate only in cloud mode or with a valid licence key (D-018).
"""

from __future__ import annotations

from docextract.plugins import PluginRegistry


def register(registry: PluginRegistry) -> None:
    """Nothing to register yet (M1): loading proves the plugin boundary works end to end."""
