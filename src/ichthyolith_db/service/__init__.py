"""Service package for the ``ichthyolith-db`` HTTP API (requires ``[service]`` extra)."""

from ichthyolith_db.service.app import create_ichthyolith_app, load_ichthyolith_config
from ichthyolith_db.service.init import init_catalogue
from ichthyolith_db.service.plugins import (
    ICHTHYOLITH_PLUGIN_NAMES,
    ICHTHYOLITH_PLUGINS,
    CanonicalPublicationPlugin,
    IchthyolithImageIdParser,
    MaskStatePlugin,
    RoiStatePlugin,
    register_improv_extensions,
)

__all__ = [
    "CanonicalPublicationPlugin",
    "ICHTHYOLITH_PLUGINS",
    "ICHTHYOLITH_PLUGIN_NAMES",
    "IchthyolithImageIdParser",
    "MaskStatePlugin",
    "RoiStatePlugin",
    "create_ichthyolith_app",
    "init_catalogue",
    "load_ichthyolith_config",
    "register_improv_extensions",
]
