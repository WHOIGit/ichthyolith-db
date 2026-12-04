"""FastAPI application factory wrapping ``improv`` with ichthyolith extensions."""

from __future__ import annotations

import os
import threading
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from fastapi import FastAPI

from ichthyolith_db.index import (
    MASK_GEOMETRY_PARTITION_BY,
    MASK_GEOMETRY_TABLE,
    MaskGeometryRow,
)
from ichthyolith_db.service.plugins import (
    ICHTHYOLITH_PLUGIN_NAMES,
    register_improv_extensions,
)
from ichthyolith_db.service.router import router as ichthyolith_router
from ichthyolith_db.sql.registry import (
    IchthyolithRegistry,
    configure_sqlite_engine,
    verify_ichthyolith_sql_tables,
)

if TYPE_CHECKING:
    from improv.config import ImprovConfig


def load_ichthyolith_config(*, include_storage: bool = True) -> "ImprovConfig":
    """Load ``ImprovConfig`` from env with ichthyolith plugins/parser registered.

    Defaults ``IMPROV_PLUGINS`` to ``roi_state,mask_state,canonical_publication``
    and ``IMPROV_PARSERS`` to ``ichthyolith`` when unset.
    """
    from improv.config import build_parsers, build_plugins, load_config

    register_improv_extensions()
    config = load_config(include_storage=include_storage)
    if not os.environ.get("IMPROV_PLUGINS"):
        config.plugins = build_plugins(list(ICHTHYOLITH_PLUGIN_NAMES))
    if not os.environ.get("IMPROV_PARSERS"):
        config.parsers = build_parsers(["ichthyolith"])
    return config


def create_ichthyolith_app(config: "ImprovConfig | None" = None) -> FastAPI:
    """Create the ichthyolith-db FastAPI application wrapping ``improv``."""
    from improv.api.app import create_app

    register_improv_extensions()
    if config is None:
        config = load_ichthyolith_config()

    app = create_app(config)
    improv_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def ichthyolith_lifespan(app_instance: FastAPI):
        async with improv_lifespan(app_instance):
            store = app_instance.state.store
            session_factory = app_instance.state.session_factory
            engine = session_factory.kw["bind"]

            configure_sqlite_engine(engine)
            if engine.dialect.name == "sqlite":
                # Recycle any connection checked out before listener registration.
                engine.dispose()

            # Verify ichthyolith SQL tables exist (fail fast if `ichthyolith-db init` was skipped).
            verify_ichthyolith_sql_tables(engine)

            # Declare and verify mask_geometry content table.
            store.register_table(
                MASK_GEOMETRY_TABLE,
                MaskGeometryRow,
                partition_by=list(MASK_GEOMETRY_PARTITION_BY),
            )
            if MASK_GEOMETRY_TABLE not in set(store.list_tables()):
                raise RuntimeError(
                    f"Columnar table {MASK_GEOMETRY_TABLE!r} is missing from the store. "
                    "Run `ichthyolith-db init` before serving."
                )

            app_instance.state.registry = IchthyolithRegistry(session_factory)
            app_instance.state.columnar_write_lock = threading.RLock()
            yield

    app.router.lifespan_context = ichthyolith_lifespan
    app.title = "ichthyolith-db"
    app.include_router(ichthyolith_router)
    return app
