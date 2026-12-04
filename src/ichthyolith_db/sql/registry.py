"""SQL registry operations, mark allocation, and migration helpers."""

from __future__ import annotations

import random
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, event, func, inspect, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

from ichthyolith_db.ids import expected_ssid, parse_objid, parse_roiid
from ichthyolith_db.records import (
    FullframeRecord,
    FullframeRegistration,
    ImagingConfigurationRecord,
    InstrumentRecord,
    ModelRecord,
    ModelRegistration,
    ModelTask,
    ObjectLinkCreate,
    ObjectLinkKind,
    ObjectLinkRecord,
    SlideSectionRecord,
)
from ichthyolith_db.sql.models import (
    Base,
    Fullframe,
    ImagingConfiguration,
    Instrument,
    MarkAllocation,
    Model,
    ObjectLink,
    Sample,
    Site,
    SlideSection,
)

ICHTHYOLITH_ALEMBIC_VERSION_TABLE = "ichthyolith_alembic_version"

REQUIRED_SQL_TABLES = frozenset(Base.metadata.tables.keys())


class RegistrationError(ValueError):
    """A registration, model, or object-link operation violates registry constraints."""


@dataclass(frozen=True)
class MarkRequest:
    revision_id: str
    entity_id: str
    obj_key: str  # objid for numbered ROI mask_state, "" otherwise
    mark_kind: str  # roi_mark | roi_mask_mark | publication_mark


def _norm(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    return value


def _utc(ts: datetime) -> datetime:
    return ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts.astimezone(timezone.utc)


def configure_sqlite_engine(engine: Engine) -> None:
    """Enable foreign keys, WAL journal mode, and busy timeout on SQLite engines."""
    if engine.dialect.name != "sqlite":
        return

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_conn: Any, _record: Any) -> None:
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=30000")
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
        except Exception:
            # In-memory SQLite ignores WAL; safe to continue.
            pass
        cursor.close()


def run_ichthyolith_migrations(database_url: str) -> None:
    """Apply ``ichthyolith-db`` Alembic migrations using ``ichthyolith_alembic_version``."""
    import alembic.command
    import alembic.config

    migrations_dir = str(Path(__file__).parent / "migrations")
    cfg = alembic.config.Config()
    cfg.set_main_option("script_location", migrations_dir)
    cfg.set_main_option("sqlalchemy.url", database_url)
    alembic.command.upgrade(cfg, "head")


def verify_ichthyolith_sql_tables(engine: Engine) -> None:
    """Fail fast at service startup if any ``ichthyolith-db`` SQL table is missing."""
    existing = set(inspect(engine).get_table_names())
    missing = sorted(REQUIRED_SQL_TABLES - existing)
    if missing:
        raise RuntimeError(
            f"SQL registry tables missing from the database: {', '.join(missing)}. "
            "Run `ichthyolith-db init` before serving."
        )


def _fullframe_to_record(row: Fullframe, sample: Sample) -> FullframeRecord:
    return FullframeRecord(
        ffid=row.ffid,
        ssid=row.ssid,
        site=sample.site,
        sample=sample.sample,
        zoom=row.zoom,
        focus_area=row.focus_area,
        instrument_id=row.instrument_id,
        imaging_configuration_id=row.imaging_configuration_id,
        acquired_at=_utc(row.acquired_at),
        pixel_size_um=row.pixel_size_um,
        width=row.width,
        height=row.height,
        slide_id=row.slide_id,
        ff_original_file=row.ff_original_file,
        ff_key=row.ff_key,
        heightmap_key=row.heightmap_key,
        raw_done_key=row.raw_done_key,
        raw_done_sha256=row.raw_done_sha256,
        heightmap_done_key=row.heightmap_done_key,
        heightmap_done_sha256=row.heightmap_done_sha256,
        config_done_key=row.config_done_key,
        config_done_sha256=row.config_done_sha256,
        registered_at=_utc(row.registered_at),
    )


def _model_to_record(row: Model) -> ModelRecord:
    return ModelRecord(
        id=row.id,
        name=row.name,
        sha256=row.sha256,
        size_bytes=row.size_bytes,
        s3_key=row.s3_key,
        task=ModelTask(row.task),
        framework=row.framework,
        registered_at=_utc(row.registered_at),
        notes=row.notes,
        retired=row.retired,
    )


def _object_link_to_record(row: ObjectLink) -> ObjectLinkRecord:
    return ObjectLinkRecord(
        link_id=row.link_id,
        ssid=row.ssid,
        roiid=row.roiid,
        objid=row.objid,
        kind=ObjectLinkKind(row.kind),
        decided_by=row.decided_by,
        decided_at=_utc(row.decided_at),
        review_ref=row.review_ref,
        supersedes_link_id=row.supersedes_link_id,
        superseded_at=_utc(row.superseded_at) if row.superseded_at is not None else None,
    )


class IchthyolithRegistry:
    """Typed registry, model, object-link, and mark-allocation operations."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    # --- instruments & imaging configurations ---------------------------------

    def upsert_instrument(self, item: InstrumentRecord) -> InstrumentRecord:
        with self._session_factory.begin() as s:
            existing = s.get(Instrument, item.instrument_id)
            if existing is None:
                s.add(
                    Instrument(
                        instrument_id=item.instrument_id,
                        institute=item.institute,
                        microscope_model=item.microscope_model,
                        notes=item.notes,
                    )
                )
            else:
                if (
                    existing.institute != item.institute
                    or existing.microscope_model != item.microscope_model
                ):
                    raise RegistrationError(
                        f"instrument {item.instrument_id!r} already registered with different facts"
                    )
                if item.notes is not None and existing.notes is None:
                    existing.notes = item.notes
        return item

    def list_instruments(self) -> list[InstrumentRecord]:
        with self._session_factory() as s:
            rows = s.scalars(select(Instrument).order_by(Instrument.instrument_id)).all()
            return [
                InstrumentRecord(
                    instrument_id=r.instrument_id,
                    institute=r.institute,
                    microscope_model=r.microscope_model,
                    notes=r.notes,
                )
                for r in rows
            ]

    def upsert_imaging_configuration(
        self, item: ImagingConfigurationRecord
    ) -> ImagingConfigurationRecord:
        expected_id = f"{item.instrument_id}__{item.zoom}"
        if item.config_id != expected_id:
            raise RegistrationError(
                f"imaging_configuration config_id must be {expected_id!r}, got {item.config_id!r}"
            )
        with self._session_factory.begin() as s:
            if s.get(Instrument, item.instrument_id) is None:
                raise RegistrationError(f"instrument {item.instrument_id!r} is not registered")
            existing = s.get(ImagingConfiguration, item.config_id)
            if existing is None:
                s.add(
                    ImagingConfiguration(
                        config_id=item.config_id,
                        instrument_id=item.instrument_id,
                        zoom=item.zoom,
                        pixel_size_um=item.pixel_size_um,
                        fov_width_mm=item.fov_width_mm,
                        fov_height_mm=item.fov_height_mm,
                        notes=item.notes,
                    )
                )
            else:
                for field in ("pixel_size_um", "fov_width_mm", "fov_height_mm"):
                    old_v, new_v = getattr(existing, field), getattr(item, field)
                    if old_v is not None and new_v is not None and old_v != new_v:
                        raise RegistrationError(
                            f"imaging_configuration {item.config_id!r} already registered with different {field}"
                        )
                    if old_v is None and new_v is not None:
                        setattr(existing, field, new_v)
                if item.notes is not None and existing.notes is None:
                    existing.notes = item.notes
        return item

    def list_imaging_configurations(
        self,
        *,
        instrument_id: str | None = None,
        zoom: str | None = None,
    ) -> list[ImagingConfigurationRecord]:
        with self._session_factory() as s:
            q = select(ImagingConfiguration)
            if instrument_id is not None:
                q = q.where(ImagingConfiguration.instrument_id == instrument_id)
            if zoom is not None:
                q = q.where(ImagingConfiguration.zoom == zoom)
            rows = s.scalars(q.order_by(ImagingConfiguration.config_id)).all()
            return [
                ImagingConfigurationRecord(
                    config_id=r.config_id,
                    instrument_id=r.instrument_id,
                    zoom=r.zoom,
                    pixel_size_um=r.pixel_size_um,
                    fov_width_mm=r.fov_width_mm,
                    fov_height_mm=r.fov_height_mm,
                    notes=r.notes,
                )
                for r in rows
            ]

    # --- fullframes & lineage -------------------------------------------------

    def register_fullframe(self, reg: FullframeRegistration) -> FullframeRecord:
        ssid = expected_ssid(reg.site, reg.sample, reg.nof, reg.internal_id)
        want_ffid = f"{ssid}{'' if reg.focus_area is None else f'_fa{reg.focus_area}'}_{reg.zoom}"
        if reg.ffid != want_ffid:
            raise RegistrationError(
                f"ffid {reg.ffid!r} is not {{ssid}}[_fa{{n}}]_{{zoom}} = {want_ffid!r}"
            )
        sample_id = f"{reg.site}__{reg.sample}"

        with self._session_factory.begin() as s:
            inst = s.get(Instrument, reg.instrument_id)
            if inst is None:
                raise RegistrationError(
                    f"instrument {reg.instrument_id!r} is not in the instruments table"
                )

            cfg: ImagingConfiguration | None = None
            if reg.imaging_configuration_id is not None:
                cfg = s.get(ImagingConfiguration, reg.imaging_configuration_id)
                if cfg is None:
                    raise RegistrationError(
                        f"imaging_configuration {reg.imaging_configuration_id!r} is not registered"
                    )
                if cfg.instrument_id != reg.instrument_id or cfg.zoom != reg.zoom:
                    raise RegistrationError(
                        f"imaging_configuration {cfg.config_id!r} ({cfg.instrument_id}, {cfg.zoom}) "
                        f"does not match ({reg.instrument_id}, {reg.zoom})"
                    )
            else:
                candidate_cfg_id = f"{reg.instrument_id}__{reg.zoom}"
                cfg = s.get(ImagingConfiguration, candidate_cfg_id)

            resolved_cfg_id = cfg.config_id if cfg is not None else None
            resolved_pixel_size = (
                reg.pixel_size_um
                if reg.pixel_size_um is not None
                else (cfg.pixel_size_um if cfg is not None else None)
            )

            site_row = s.get(Site, reg.site)
            if site_row is None:
                site_row = Site(site=reg.site, **(reg.site_parts or {}))
                s.add(site_row)

            sample_row = s.get(Sample, sample_id)
            if sample_row is None:
                sample_row = Sample(
                    sample_id=sample_id,
                    site=reg.site,
                    sample=reg.sample,
                    **(reg.sample_parts or {}),
                )
                s.add(sample_row)

            section_row = s.get(SlideSection, ssid)
            if section_row is None:
                section_row = SlideSection(
                    ssid=ssid,
                    sample_id=sample_id,
                    internal_id=reg.internal_id,
                    nof=reg.nof,
                )
                s.add(section_row)

            wanted: dict[str, Any] = dict(
                ssid=ssid,
                zoom=reg.zoom,
                focus_area=reg.focus_area,
                instrument_id=reg.instrument_id,
                imaging_configuration_id=resolved_cfg_id,
                acquired_at=_utc(reg.acquired_at),
                pixel_size_um=resolved_pixel_size,
                width=reg.width,
                height=reg.height,
                slide_id=reg.slide_id,
                ff_original_file=reg.ff_original_file,
                ff_key=reg.ff_key,
                heightmap_key=reg.heightmap_key,
                raw_done_key=reg.raw_done_key,
                raw_done_sha256=reg.raw_done_sha256,
                heightmap_done_key=reg.heightmap_done_key,
                heightmap_done_sha256=reg.heightmap_done_sha256,
                config_done_key=reg.config_done_key,
                config_done_sha256=reg.config_done_sha256,
            )

            existing = s.get(Fullframe, reg.ffid)
            if existing is not None:
                diffs = {
                    k: (getattr(existing, k), v)
                    for k, v in wanted.items()
                    if v is not None
                    and getattr(existing, k) is not None
                    and _norm(getattr(existing, k)) != _norm(v)
                }
                if diffs:
                    raise RegistrationError(
                        f"{reg.ffid} already registered with different facts: {diffs}"
                    )
                for k, v in wanted.items():
                    if v is not None and getattr(existing, k) is None:
                        setattr(existing, k, v)
                s.flush()
                return _fullframe_to_record(existing, sample_row)

            row = Fullframe(ffid=reg.ffid, **wanted)
            s.add(row)
            s.flush()
            return _fullframe_to_record(row, sample_row)

    def get_fullframe(self, ffid: str) -> FullframeRecord | None:
        with self._session_factory() as s:
            stmt = (
                select(Fullframe, Sample)
                .join(SlideSection, Fullframe.ssid == SlideSection.ssid)
                .join(Sample, SlideSection.sample_id == Sample.sample_id)
                .where(Fullframe.ffid == ffid)
            )
            pair = s.execute(stmt).first()
            if pair is None:
                return None
            return _fullframe_to_record(pair[0], pair[1])

    def require_fullframe(self, ffid: str) -> FullframeRecord:
        rec = self.get_fullframe(ffid)
        if rec is None:
            raise RegistrationError(f"{ffid} is not registered; register it before writing products")
        return rec

    def list_fullframes(
        self,
        *,
        ssid: str | None = None,
        site: str | None = None,
        core_hole: str | None = None,
    ) -> list[FullframeRecord]:
        with self._session_factory() as s:
            stmt = (
                select(Fullframe, Sample)
                .join(SlideSection, Fullframe.ssid == SlideSection.ssid)
                .join(Sample, SlideSection.sample_id == Sample.sample_id)
            )
            if ssid is not None:
                stmt = stmt.where(Fullframe.ssid == ssid)
            if site is not None:
                stmt = stmt.where(Sample.site == site)
            if core_hole is not None:
                stmt = stmt.where(Sample.core_hole == core_hole)
            stmt = stmt.order_by(Fullframe.registered_at, Fullframe.ffid)
            return [_fullframe_to_record(ff, samp) for ff, samp in s.execute(stmt).all()]

    def list_slide_sections(
        self,
        *,
        site: str | None = None,
        core_hole: str | None = None,
    ) -> list[SlideSectionRecord]:
        with self._session_factory() as s:
            stmt = (
                select(SlideSection, Sample, Site)
                .join(Sample, SlideSection.sample_id == Sample.sample_id)
                .join(Site, Sample.site == Site.site)
            )
            if site is not None:
                stmt = stmt.where(Sample.site == site)
            if core_hole is not None:
                stmt = stmt.where(Sample.core_hole == core_hole)
            stmt = stmt.order_by(SlideSection.ssid)
            return [
                SlideSectionRecord(
                    ssid=ss.ssid,
                    sample_id=ss.sample_id,
                    site=samp.site,
                    site_type=st.site_type,
                    site_number=st.site_number,
                    sample=samp.sample,
                    core_hole=samp.core_hole,
                    core_type=samp.core_type,
                    core_section_half=samp.core_section_half,
                    core_topbottom_depth=samp.core_topbottom_depth,
                    internal_id=ss.internal_id,
                    nof=ss.nof,
                )
                for ss, samp, st in s.execute(stmt).all()
            ]

    # --- ML models ------------------------------------------------------------

    def register_model(self, reg: ModelRegistration) -> ModelRecord:
        with self._session_factory.begin() as s:
            existing = s.scalars(select(Model).where(Model.sha256 == reg.sha256)).first()
            if existing is not None:
                if (
                    existing.name != reg.name
                    or existing.size_bytes != reg.size_bytes
                    or existing.s3_key != reg.s3_key
                    or existing.task != reg.task.value
                    or existing.framework != reg.framework
                ):
                    raise RegistrationError(
                        f"model sha256 {reg.sha256[:12]} already registered with different facts"
                    )
                if reg.notes is not None and existing.notes is None:
                    existing.notes = reg.notes
                s.flush()
                return _model_to_record(existing)

            row = Model(
                name=reg.name,
                sha256=reg.sha256,
                size_bytes=reg.size_bytes,
                s3_key=reg.s3_key,
                task=reg.task.value,
                framework=reg.framework,
                notes=reg.notes,
                retired=False,
            )
            s.add(row)
            s.flush()
            return _model_to_record(row)

    def retire_model(self, sha256: str) -> ModelRecord:
        with self._session_factory.begin() as s:
            row = s.scalars(select(Model).where(Model.sha256 == sha256)).first()
            if row is None:
                raise LookupError(f"model with sha256 {sha256!r} is not registered")
            row.retired = True
            s.flush()
            return _model_to_record(row)

    def get_model(self, sha256: str) -> ModelRecord | None:
        with self._session_factory() as s:
            row = s.scalars(select(Model).where(Model.sha256 == sha256)).first()
            return _model_to_record(row) if row is not None else None

    def get_model_by_ref(self, name: str, sha256: str) -> ModelRecord | None:
        with self._session_factory() as s:
            row = s.scalars(
                select(Model).where(Model.name == name, Model.sha256 == sha256)
            ).first()
            return _model_to_record(row) if row is not None else None

    def list_models(
        self,
        *,
        task: ModelTask | str | None = None,
        include_retired: bool = False,
    ) -> list[ModelRecord]:
        with self._session_factory() as s:
            q = select(Model)
            if task is not None:
                task_val = task.value if isinstance(task, ModelTask) else ModelTask(task).value
                q = q.where(Model.task == task_val)
            if not include_retired:
                q = q.where(Model.retired.is_(False))
            rows = s.scalars(q.order_by(Model.registered_at, Model.id)).all()
            return [_model_to_record(r) for r in rows]

    # --- object links ---------------------------------------------------------

    def create_object_link(self, req: ObjectLinkCreate) -> ObjectLinkRecord:
        try:
            roi_parts = parse_roiid(req.roiid)
            obj_parts = parse_objid(req.objid)
        except ValueError as exc:
            raise RegistrationError(str(exc)) from exc

        if roi_parts.ssid != obj_parts.ssid:
            raise RegistrationError(
                f"object link must stay within one ssid: roiid {req.roiid!r} has ssid "
                f"{roi_parts.ssid!r}, objid {req.objid!r} has ssid {obj_parts.ssid!r}"
            )
        ssid = roi_parts.ssid
        link_id = req.link_id or f"link_{uuid.uuid4().hex[:16]}"

        try:
            with self._session_factory.begin() as s:
                if s.get(SlideSection, ssid) is None:
                    raise RegistrationError(f"slide section {ssid!r} is not registered")

                if req.supersedes_link_id is not None:
                    old = s.get(ObjectLink, req.supersedes_link_id)
                    if old is None:
                        raise RegistrationError(
                            f"supersedes_link_id {req.supersedes_link_id!r} does not exist"
                        )
                    if old.superseded_at is not None:
                        raise RegistrationError(
                            f"link {req.supersedes_link_id!r} is already superseded"
                        )
                    if old.kind != req.kind.value:
                        raise RegistrationError(
                            f"link {req.supersedes_link_id!r} has kind {old.kind!r}, "
                            f"cannot be superseded by {req.kind.value!r}"
                        )
                    if req.kind is ObjectLinkKind.REASSIGNED and old.roiid != req.roiid:
                        raise RegistrationError(
                            f"reassigned link {old.link_id!r} belongs to {old.roiid!r}, not {req.roiid!r}"
                        )
                    if req.kind is ObjectLinkKind.CANONICAL and old.objid != req.objid:
                        raise RegistrationError(
                            f"canonical link {old.link_id!r} belongs to {old.objid!r}, not {req.objid!r}"
                        )
                    old.superseded_at = _utc(req.decided_at)
                    s.flush()

                row = ObjectLink(
                    link_id=link_id,
                    ssid=ssid,
                    roiid=req.roiid,
                    objid=req.objid,
                    kind=req.kind.value,
                    decided_by=req.decided_by,
                    decided_at=_utc(req.decided_at),
                    review_ref=req.review_ref,
                    supersedes_link_id=req.supersedes_link_id,
                    superseded_at=None,
                )
                s.add(row)
                s.flush()
                return _object_link_to_record(row)
        except IntegrityError as exc:
            raise RegistrationError(f"object_link constraint violated: {exc.orig}") from exc

    def list_object_links(
        self,
        *,
        roiid: str | None = None,
        objid: str | None = None,
        ssid: str | None = None,
        kind: ObjectLinkKind | str | None = None,
        current_only: bool = True,
    ) -> list[ObjectLinkRecord]:
        with self._session_factory() as s:
            q = select(ObjectLink)
            if roiid is not None:
                q = q.where(ObjectLink.roiid == roiid)
            if objid is not None:
                q = q.where(ObjectLink.objid == objid)
            if ssid is not None:
                q = q.where(ObjectLink.ssid == ssid)
            if kind is not None:
                kind_val = kind.value if isinstance(kind, ObjectLinkKind) else ObjectLinkKind(kind).value
                q = q.where(ObjectLink.kind == kind_val)
            if current_only:
                q = q.where(ObjectLink.superseded_at.is_(None))
            rows = s.scalars(q.order_by(ObjectLink.decided_at, ObjectLink.link_id)).all()
            return [_object_link_to_record(r) for r in rows]

    def object_link_resolution(self, objid: str) -> tuple[str, set[str], set[str], set[str]]:
        """Return ``(ssid, reassigned_to, additional_to, reassigned_away)`` for *objid*.

        - ``reassigned_to``: ``roiid``s currently reassigned to ``objid``.
        - ``additional_to``: ``roiid``s with a current ``additional_object`` link to ``objid``.
        - ``reassigned_away``: ``roiid``s in ``ssid`` currently reassigned to a DIFFERENT ``objid``.
        """
        ssid = parse_objid(objid).ssid
        with self._session_factory() as s:
            rows = s.scalars(
                select(ObjectLink).where(
                    ObjectLink.ssid == ssid,
                    ObjectLink.superseded_at.is_(None),
                )
            ).all()
        reassigned_to: set[str] = set()
        additional_to: set[str] = set()
        reassigned_away: set[str] = set()
        for link in rows:
            if link.kind == ObjectLinkKind.REASSIGNED.value:
                if link.objid == objid:
                    reassigned_to.add(link.roiid)
                else:
                    reassigned_away.add(link.roiid)
            elif link.kind == ObjectLinkKind.ADDITIONAL_OBJECT.value and link.objid == objid:
                additional_to.add(link.roiid)
        return ssid, reassigned_to, additional_to, reassigned_away

    # --- transactional mark allocation ----------------------------------------

    def allocate_marks(self, requests: Sequence[MarkRequest]) -> dict[str, int]:
        """Allocate marks for a batch of ``MarkRequest``s in one transaction.

        A ``revision_id`` already present in ``mark_allocation`` returns its
        existing mark (verified against its scope). Concurrent writers retry
        cleanly on unique-constraint conflicts across SQLite and PostgreSQL.
        """
        if not requests:
            return {}

        # Deduplicate duplicate revision_ids inside the same batch, checking consistency.
        unique_reqs: list[MarkRequest] = []
        seen_in_batch: dict[str, MarkRequest] = {}
        for req in requests:
            prev = seen_in_batch.get(req.revision_id)
            if prev is not None:
                if (prev.entity_id, prev.obj_key, prev.mark_kind) != (
                    req.entity_id,
                    req.obj_key,
                    req.mark_kind,
                ):
                    raise RegistrationError(
                        f"revision_id {req.revision_id!r} used with conflicting mark scopes in one batch"
                    )
                continue
            seen_in_batch[req.revision_id] = req
            unique_reqs.append(req)

        max_attempts = 25
        for attempt in range(max_attempts):
            try:
                with self._session_factory.begin() as s:
                    allocated: dict[str, int] = {}
                    # Preload existing allocations for these revision_ids.
                    rev_ids = [r.revision_id for r in unique_reqs]
                    existing_rows = {
                        row.revision_id: row
                        for row in s.scalars(
                            select(MarkAllocation).where(MarkAllocation.revision_id.in_(rev_ids))
                        ).all()
                    }
                    # Track running max per (entity_id, obj_key, mark_kind) within this txn.
                    scope_max: dict[tuple[str, str, str], int] = {}

                    for req in unique_reqs:
                        existing = existing_rows.get(req.revision_id)
                        if existing is not None:
                            if (existing.entity_id, existing.obj_key, existing.mark_kind) != (
                                req.entity_id,
                                req.obj_key,
                                req.mark_kind,
                            ):
                                raise RegistrationError(
                                    f"revision_id {req.revision_id!r} already allocated for a different scope"
                                )
                            allocated[req.revision_id] = existing.mark
                            continue

                        scope = (req.entity_id, req.obj_key, req.mark_kind)
                        if scope not in scope_max:
                            cur_max = s.execute(
                                select(func.max(MarkAllocation.mark)).where(
                                    MarkAllocation.entity_id == req.entity_id,
                                    MarkAllocation.obj_key == req.obj_key,
                                    MarkAllocation.mark_kind == req.mark_kind,
                                )
                            ).scalar_one()
                            scope_max[scope] = -1 if cur_max is None else int(cur_max)

                        next_mark = scope_max[scope] + 1
                        scope_max[scope] = next_mark
                        s.add(
                            MarkAllocation(
                                revision_id=req.revision_id,
                                entity_id=req.entity_id,
                                obj_key=req.obj_key,
                                mark_kind=req.mark_kind,
                                mark=next_mark,
                            )
                        )
                        allocated[req.revision_id] = next_mark

                    s.flush()
                    return allocated
            except (IntegrityError, OperationalError):
                if attempt + 1 >= max_attempts:
                    raise
                time.sleep(0.005 * (attempt + 1) * random.uniform(0.5, 1.5))

        raise RuntimeError("unreachable")
