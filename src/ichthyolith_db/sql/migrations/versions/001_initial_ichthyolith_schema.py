"""Initial ichthyolith-db SQL schema.

Revision ID: 001_initial_ichthyolith
Revises:
Create Date: 2026-12-04
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "001_initial_ichthyolith"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "instrument",
        sa.Column("instrument_id", sa.String(), primary_key=True),
        sa.Column("institute", sa.String(), nullable=False),
        sa.Column("microscope_model", sa.String(), nullable=False),
        sa.Column("notes", sa.String(), nullable=True),
    )

    op.create_table(
        "imaging_configuration",
        sa.Column("config_id", sa.String(), primary_key=True),
        sa.Column(
            "instrument_id",
            sa.String(),
            sa.ForeignKey("instrument.instrument_id"),
            nullable=False,
        ),
        sa.Column("zoom", sa.String(), nullable=False),
        sa.Column("pixel_size_um", sa.Float(), nullable=True),
        sa.Column("fov_width_mm", sa.Float(), nullable=True),
        sa.Column("fov_height_mm", sa.Float(), nullable=True),
        sa.Column("notes", sa.String(), nullable=True),
        sa.UniqueConstraint("instrument_id", "zoom", name="uq_imaging_configuration_instrument_zoom"),
    )

    op.create_table(
        "site",
        sa.Column("site", sa.String(), primary_key=True),
        sa.Column("site_type", sa.String(), nullable=True),
        sa.Column("site_number", sa.String(), nullable=True),
    )

    op.create_table(
        "sample",
        sa.Column("sample_id", sa.String(), primary_key=True),
        sa.Column("site", sa.String(), sa.ForeignKey("site.site"), nullable=False),
        sa.Column("sample", sa.String(), nullable=False),
        sa.Column("core_hole", sa.String(), nullable=True),
        sa.Column("core_type", sa.String(), nullable=True),
        sa.Column("core_section_half", sa.String(), nullable=True),
        sa.Column("core_topbottom_depth", sa.String(), nullable=True),
        sa.UniqueConstraint("site", "sample", name="uq_sample_site_sample"),
    )

    op.create_table(
        "slide_section",
        sa.Column("ssid", sa.String(), primary_key=True),
        sa.Column("sample_id", sa.String(), sa.ForeignKey("sample.sample_id"), nullable=False),
        sa.Column("internal_id", sa.String(), nullable=True),
        sa.Column("nof", sa.String(), nullable=False),
    )

    op.create_table(
        "fullframe",
        sa.Column("ffid", sa.String(), primary_key=True),
        sa.Column("ssid", sa.String(), sa.ForeignKey("slide_section.ssid"), nullable=False),
        sa.Column("zoom", sa.String(), nullable=False),
        sa.Column("focus_area", sa.Integer(), nullable=True),
        sa.Column(
            "instrument_id",
            sa.String(),
            sa.ForeignKey("instrument.instrument_id"),
            nullable=False,
        ),
        sa.Column(
            "imaging_configuration_id",
            sa.String(),
            sa.ForeignKey("imaging_configuration.config_id"),
            nullable=True,
        ),
        sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("pixel_size_um", sa.Float(), nullable=True),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("slide_id", sa.String(), nullable=True),
        sa.Column("ff_original_file", sa.String(), nullable=True),
        sa.Column("ff_key", sa.String(), nullable=False),
        sa.Column("heightmap_key", sa.String(), nullable=True),
        sa.Column("raw_done_key", sa.String(), nullable=True),
        sa.Column("raw_done_sha256", sa.String(), nullable=True),
        sa.Column("heightmap_done_key", sa.String(), nullable=True),
        sa.Column("heightmap_done_sha256", sa.String(), nullable=True),
        sa.Column("config_done_key", sa.String(), nullable=True),
        sa.Column("config_done_sha256", sa.String(), nullable=True),
        sa.Column("registered_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("width > 0 AND height > 0", name="ck_fullframe_positive_size"),
    )

    op.create_table(
        "model",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False, unique=True),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("s3_key", sa.String(), nullable=False),
        sa.Column("task", sa.String(), nullable=False),
        sa.Column("framework", sa.String(), nullable=False),
        sa.Column("registered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("notes", sa.String(), nullable=True),
        sa.Column("retired", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.CheckConstraint(
            "task IN ('detector', 'segmenter', 'tooth_classifier', 'denticle_classifier')",
            name="ck_model_task",
        ),
        sa.CheckConstraint("size_bytes >= 0", name="ck_model_size_nonnegative"),
    )

    op.create_table(
        "object_link",
        sa.Column("link_id", sa.String(), primary_key=True),
        sa.Column("ssid", sa.String(), sa.ForeignKey("slide_section.ssid"), nullable=False),
        sa.Column("roiid", sa.String(), nullable=False),
        sa.Column("objid", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("decided_by", sa.String(), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("review_ref", sa.String(), nullable=True),
        sa.Column(
            "supersedes_link_id",
            sa.String(),
            sa.ForeignKey("object_link.link_id"),
            nullable=True,
            unique=True,
        ),
        sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "kind IN ('additional_object', 'reassigned', 'canonical')",
            name="ck_object_link_kind",
        ),
    )
    op.create_index("ix_object_link_roiid", "object_link", ["roiid"])
    op.create_index("ix_object_link_objid", "object_link", ["objid"])
    op.create_index(
        "uq_object_link_current_triple",
        "object_link",
        ["roiid", "objid", "kind"],
        unique=True,
        sqlite_where=sa.text("superseded_at IS NULL"),
        postgresql_where=sa.text("superseded_at IS NULL"),
    )
    op.create_index(
        "uq_object_link_current_reassigned",
        "object_link",
        ["roiid"],
        unique=True,
        sqlite_where=sa.text("kind = 'reassigned' AND superseded_at IS NULL"),
        postgresql_where=sa.text("kind = 'reassigned' AND superseded_at IS NULL"),
    )
    op.create_index(
        "uq_object_link_current_canonical",
        "object_link",
        ["objid"],
        unique=True,
        sqlite_where=sa.text("kind = 'canonical' AND superseded_at IS NULL"),
        postgresql_where=sa.text("kind = 'canonical' AND superseded_at IS NULL"),
    )

    op.create_table(
        "mark_allocation",
        sa.Column("revision_id", sa.String(), primary_key=True),
        sa.Column("entity_id", sa.String(), nullable=False),
        sa.Column("obj_key", sa.String(), nullable=False, server_default=""),
        sa.Column("mark_kind", sa.String(), nullable=False),
        sa.Column("mark", sa.Integer(), nullable=False),
        sa.Column("allocated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "mark_kind IN ('roi_mark', 'roi_mask_mark', 'publication_mark')",
            name="ck_mark_allocation_kind",
        ),
        sa.CheckConstraint("mark >= 0", name="ck_mark_allocation_nonnegative"),
        sa.UniqueConstraint(
            "entity_id",
            "obj_key",
            "mark_kind",
            "mark",
            name="uq_mark_allocation_scope_mark",
        ),
    )
    op.create_index("ix_mark_allocation_entity_id", "mark_allocation", ["entity_id"])


def downgrade() -> None:
    op.drop_index("ix_mark_allocation_entity_id", table_name="mark_allocation")
    op.drop_table("mark_allocation")
    op.drop_index("uq_object_link_current_canonical", table_name="object_link")
    op.drop_index("uq_object_link_current_reassigned", table_name="object_link")
    op.drop_index("uq_object_link_current_triple", table_name="object_link")
    op.drop_index("ix_object_link_objid", table_name="object_link")
    op.drop_index("ix_object_link_roiid", table_name="object_link")
    op.drop_table("object_link")
    op.drop_table("model")
    op.drop_table("fullframe")
    op.drop_table("slide_section")
    op.drop_table("sample")
    op.drop_table("site")
    op.drop_table("imaging_configuration")
    op.drop_table("instrument")
