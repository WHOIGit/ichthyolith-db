"""SQLAlchemy ORM models for the ``ichthyolith-db`` service database.

These tables live in the same SQL database as improv's OLTP tables, managed
under a separate Alembic version table (``ichthyolith_alembic_version``).
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


# --- instruments & imaging configurations -------------------------------------


class Instrument(Base):
    __tablename__ = "instrument"

    instrument_id: Mapped[str] = mapped_column(String, primary_key=True)
    institute: Mapped[str] = mapped_column(String, nullable=False)
    microscope_model: Mapped[str] = mapped_column(String, nullable=False)
    notes: Mapped[str | None] = mapped_column(String)


class ImagingConfiguration(Base):
    __tablename__ = "imaging_configuration"
    __table_args__ = (
        UniqueConstraint("instrument_id", "zoom", name="uq_imaging_configuration_instrument_zoom"),
    )

    config_id: Mapped[str] = mapped_column(String, primary_key=True)  # "{instrument_id}__{zoom}"
    instrument_id: Mapped[str] = mapped_column(
        ForeignKey("instrument.instrument_id"), nullable=False
    )
    zoom: Mapped[str] = mapped_column(String, nullable=False)
    pixel_size_um: Mapped[float | None] = mapped_column(Float)
    fov_width_mm: Mapped[float | None] = mapped_column(Float)
    fov_height_mm: Mapped[float | None] = mapped_column(Float)
    notes: Mapped[str | None] = mapped_column(String)


# --- reference lineage --------------------------------------------------------


class Site(Base):
    __tablename__ = "site"

    site: Mapped[str] = mapped_column(String, primary_key=True)
    site_type: Mapped[str | None] = mapped_column(String)
    site_number: Mapped[str | None] = mapped_column(String)


class Sample(Base):
    __tablename__ = "sample"
    __table_args__ = (UniqueConstraint("site", "sample", name="uq_sample_site_sample"),)

    sample_id: Mapped[str] = mapped_column(String, primary_key=True)  # "{site}__{sample}"
    site: Mapped[str] = mapped_column(ForeignKey("site.site"), nullable=False)
    sample: Mapped[str] = mapped_column(String, nullable=False)
    core_hole: Mapped[str | None] = mapped_column(String)
    core_type: Mapped[str | None] = mapped_column(String)
    core_section_half: Mapped[str | None] = mapped_column(String)
    core_topbottom_depth: Mapped[str | None] = mapped_column(String)


class SlideSection(Base):
    __tablename__ = "slide_section"

    ssid: Mapped[str] = mapped_column(String, primary_key=True)
    sample_id: Mapped[str] = mapped_column(ForeignKey("sample.sample_id"), nullable=False)
    internal_id: Mapped[str | None] = mapped_column(String)
    nof: Mapped[str] = mapped_column(String, nullable=False)


class Fullframe(Base):
    __tablename__ = "fullframe"
    __table_args__ = (
        CheckConstraint("width > 0 AND height > 0", name="ck_fullframe_positive_size"),
    )

    ffid: Mapped[str] = mapped_column(String, primary_key=True)
    ssid: Mapped[str] = mapped_column(ForeignKey("slide_section.ssid"), nullable=False)
    zoom: Mapped[str] = mapped_column(String, nullable=False)
    focus_area: Mapped[int | None] = mapped_column(Integer)
    instrument_id: Mapped[str] = mapped_column(
        ForeignKey("instrument.instrument_id"), nullable=False
    )
    imaging_configuration_id: Mapped[str | None] = mapped_column(
        ForeignKey("imaging_configuration.config_id"), nullable=True
    )
    acquired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    pixel_size_um: Mapped[float | None] = mapped_column(Float)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    slide_id: Mapped[str | None] = mapped_column(String)
    ff_original_file: Mapped[str | None] = mapped_column(String)
    ff_key: Mapped[str] = mapped_column(String, nullable=False)
    heightmap_key: Mapped[str | None] = mapped_column(String)
    raw_done_key: Mapped[str | None] = mapped_column(String)
    raw_done_sha256: Mapped[str | None] = mapped_column(String)
    heightmap_done_key: Mapped[str | None] = mapped_column(String)
    heightmap_done_sha256: Mapped[str | None] = mapped_column(String)
    config_done_key: Mapped[str | None] = mapped_column(String)
    config_done_sha256: Mapped[str | None] = mapped_column(String)
    registered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )


# --- ML model registry --------------------------------------------------------


class Model(Base):
    __tablename__ = "model"
    __table_args__ = (
        CheckConstraint(
            "task IN ('detector', 'segmenter', 'tooth_classifier', 'denticle_classifier')",
            name="ck_model_task",
        ),
        CheckConstraint("size_bytes >= 0", name="ck_model_size_nonnegative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    s3_key: Mapped[str] = mapped_column(String, nullable=False)
    task: Mapped[str] = mapped_column(String, nullable=False)
    framework: Mapped[str] = mapped_column(String, nullable=False)
    registered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )
    notes: Mapped[str | None] = mapped_column(String)
    retired: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


# --- exceptional ROI-object links (append-only with supersession) -------------


class ObjectLink(Base):
    __tablename__ = "object_link"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('additional_object', 'reassigned', 'canonical')",
            name="ck_object_link_kind",
        ),
        Index(
            "uq_object_link_current_triple",
            "roiid",
            "objid",
            "kind",
            unique=True,
            sqlite_where=text("superseded_at IS NULL"),
            postgresql_where=text("superseded_at IS NULL"),
        ),
        Index(
            "uq_object_link_current_reassigned",
            "roiid",
            unique=True,
            sqlite_where=text("kind = 'reassigned' AND superseded_at IS NULL"),
            postgresql_where=text("kind = 'reassigned' AND superseded_at IS NULL"),
        ),
        Index(
            "uq_object_link_current_canonical",
            "objid",
            unique=True,
            sqlite_where=text("kind = 'canonical' AND superseded_at IS NULL"),
            postgresql_where=text("kind = 'canonical' AND superseded_at IS NULL"),
        ),
    )

    link_id: Mapped[str] = mapped_column(String, primary_key=True)
    ssid: Mapped[str] = mapped_column(ForeignKey("slide_section.ssid"), nullable=False)
    roiid: Mapped[str] = mapped_column(String, nullable=False, index=True)
    objid: Mapped[str] = mapped_column(String, nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String, nullable=False)
    decided_by: Mapped[str] = mapped_column(String, nullable=False)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    review_ref: Mapped[str | None] = mapped_column(String)
    supersedes_link_id: Mapped[str | None] = mapped_column(
        ForeignKey("object_link.link_id"), nullable=True, unique=True
    )
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# --- service-side mark allocation ---------------------------------------------


class MarkAllocation(Base):
    """Transactional mark sequence keyed by ``revision_id``.

    ``obj_key`` is ``objid`` for ``mask_state`` on a numbered ROI, and ``""``
    (empty string, never NULL) for ``roi_state``, ``canonical_publication``,
    and ``mask_state`` on drafts.
    """

    __tablename__ = "mark_allocation"
    __table_args__ = (
        CheckConstraint(
            "mark_kind IN ('roi_mark', 'roi_mask_mark', 'publication_mark')",
            name="ck_mark_allocation_kind",
        ),
        CheckConstraint("mark >= 0", name="ck_mark_allocation_nonnegative"),
        UniqueConstraint(
            "entity_id",
            "obj_key",
            "mark_kind",
            "mark",
            name="uq_mark_allocation_scope_mark",
        ),
    )

    revision_id: Mapped[str] = mapped_column(String, primary_key=True)
    entity_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    obj_key: Mapped[str] = mapped_column(String, nullable=False, default="")
    mark_kind: Mapped[str] = mapped_column(String, nullable=False)
    mark: Mapped[int] = mapped_column(Integer, nullable=False)
    allocated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )
