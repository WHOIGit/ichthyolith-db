"""Explicit one-shot schema and reference-data provisioning (``ichthyolith-db init``)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from amplify_db_utils import DuckDBParquetConfig
from improv.store.build import build_store
from improv.store.tables import create_service_tables
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from ichthyolith_db.index import (
    MASK_GEOMETRY_PARTITION_BY,
    MASK_GEOMETRY_TABLE,
    MaskGeometryRow,
)
from ichthyolith_db.sql.calibration import seed_calibration_data
from ichthyolith_db.sql.registry import configure_sqlite_engine, run_ichthyolith_migrations

if TYPE_CHECKING:
    from improv.config import ImprovConfig


def _run_improv_migrations(database_url: str) -> None:
    import alembic.command
    import alembic.config
    import improv

    migrations_dir = str(Path(improv.__file__).parent / "oltp" / "migrations")
    cfg = alembic.config.Config()
    cfg.set_main_option("script_location", migrations_dir)
    cfg.set_main_option("sqlalchemy.url", database_url)
    alembic.command.upgrade(cfg, "head")


def _ensure_sqlite_parent_dir(database_url: str) -> None:
    if database_url.startswith("sqlite:///") and not database_url.startswith("sqlite:///:memory:"):
        db_path = Path(database_url[len("sqlite:///") :])
        db_path.parent.mkdir(parents=True, exist_ok=True)


def _check_vastdb_schema_exists(db_config: Any) -> None:
    """Verify the configured VAST DB schema already exists; never create one."""
    if type(db_config).__name__ != "VastDBConfig":
        return
    import vastdb

    session = vastdb.connect(
        endpoint=db_config.endpoint,
        access=db_config.access_key,
        secret=db_config.secret_key,
    )
    with session.transaction() as tx:
        existing = {s.name for s in tx.bucket(db_config.bucket).schemas()}
    if db_config.schema not in existing:
        raise RuntimeError(
            f"VAST DB schema {db_config.schema!r} does not exist in bucket {db_config.bucket!r}. "
            f"`ichthyolith-db init` never creates VAST schemas; create it first with: "
            f"scripts/vast-schema.py create {db_config.schema}"
        )


def init_catalogue(config: "ImprovConfig") -> dict[str, Any]:
    """Provision OLTP migrations, calibration reference data, and columnar tables.

    Order:
    1. improv Alembic upgrade
    2. ichthyolith-db Alembic upgrade (``ichthyolith_alembic_version``)
    3. Idempotent upsert of committed ``instrument`` and ``imaging_configuration`` rows
    4. ``create_service_tables`` (images, provenance, and plugin index tables)
    5. ``mask_geometry`` content table

    Idempotent when run repeatedly. Never creates a VAST DB schema.
    """
    if not config.database_url:
        raise RuntimeError("IMPROV_DATABASE_URL is required for `ichthyolith-db init`.")

    _ensure_sqlite_parent_dir(config.database_url)

    # 1. improv Alembic upgrade
    _run_improv_migrations(config.database_url)

    # 2. ichthyolith-db Alembic upgrade
    run_ichthyolith_migrations(config.database_url)

    # 3. Idempotent calibration reference data upsert
    engine = create_engine(config.database_url, pool_pre_ping=True)
    configure_sqlite_engine(engine)
    try:
        sf = sessionmaker(bind=engine)
        with sf.begin() as session:
            instruments_count, configs_count = seed_calibration_data(session)
    finally:
        engine.dispose()

    # 4. VAST schema check (must already exist; init never creates one)
    _check_vastdb_schema_exists(config.db_config)

    # Ensure local DuckDB directory exists
    if isinstance(config.db_config, DuckDBParquetConfig) and not config.db_config.root.startswith(
        "s3://"
    ):
        Path(config.db_config.root).mkdir(parents=True, exist_ok=True)

    # 4 & 5. Columnar tables
    store = build_store(config)
    tables = create_service_tables(store, config.plugins)
    store.create_table(
        MASK_GEOMETRY_TABLE,
        MaskGeometryRow,
        partition_by=list(MASK_GEOMETRY_PARTITION_BY),
    )
    tables.append(MASK_GEOMETRY_TABLE)

    return {
        "instruments_seeded": instruments_count,
        "imaging_configurations_seeded": configs_count,
        "columnar_tables": tables,
    }
