"""Index row schemas and the ``mask_geometry`` content-table schema."""

from __future__ import annotations

import hashlib
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ichthyolith_db.records import Checksum, MaskHash

INDEX_PARTITION_BY = ["site"]
MASK_GEOMETRY_TABLE = "mask_geometry"
MASK_GEOMETRY_ENCODING = "coco_rle:v1"
MASK_GEOMETRY_PARTITION_BY = ["site"]


def compute_mask_sha256(
    ffid: str,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    rle: str,
    *,
    encoding: str = MASK_GEOMETRY_ENCODING,
) -> str:
    """Compute canonical ``mask_sha256`` from ``coco_rle:v1|{ffid}|{x1}|{y1}|{x2}|{y2}|{rle}``."""
    canonical = f"{encoding}|{ffid}|{x1}|{y1}|{x2}|{y2}|{rle}"
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class IndexCommon(BaseModel):
    """Columns shared by every ichthyolith plugin index table."""

    model_config = ConfigDict(frozen=True)

    site: str
    ssid: str
    ffid: str
    entity_id: str  # roiid, or {ffid}__draft_{roi_coords}; the envelope's image_id
    roiid: str | None = None
    objid: str | None = None
    revision_id: str
    parent_revision_id: str | None = None
    action: str | None = None
    producer_kind: str
    producer_id: str
    recorded_at: datetime
    model_name: str | None = None
    model_sha256: str | None = None
    inference_parameter_hash: str | None = None
    tool_versions: str | None = None
    prefect_flow_run_id: str | None = None
    prefect_task_run_id: str | None = None
    data_hash: str


class RoiStateIndex(IndexCommon):
    """Index row schema for ``roi_state``."""

    roi_mark: int
    roi_class: str
    x1: int | None = None  # null when deleted or retired
    y1: int | None = None
    x2: int | None = None
    y2: int | None = None
    confidence: float | None = None


class MaskStateIndex(IndexCommon):
    """Index row schema for ``mask_state`` (one row per ``(entity_id, objid)`` envelope)."""

    roi_mask_mark: int
    roi_revision_id: str
    roi_mark: int
    mask_sha256: str
    review_status: str  # inferred | verified
    confidence: float | None = None


class CanonicalPublicationIndex(IndexCommon):
    """Index row schema for ``canonical_publication``."""

    publication_mark: int
    roi_mark: int
    roi_mask_mark: int | None = None
    mask_sha256: str | None = None
    margin: float
    margin_mode: str
    margin_top: int
    margin_right: int
    margin_bottom: int
    margin_left: int
    crop_x1: int
    crop_y1: int
    crop_x2: int
    crop_y2: int


class MaskGeometryRow(BaseModel):
    """Content-addressed ``mask_geometry`` table row (NOT a provenance kind)."""

    model_config = ConfigDict(frozen=True)

    mask_sha256: Checksum
    mask_hash: MaskHash
    site: str
    ssid: str
    ffid: str
    x1: int = Field(ge=0)
    y1: int = Field(ge=0)
    x2: int = Field(gt=0)
    y2: int = Field(gt=0)
    area_px: int = Field(gt=0)
    encoding: str = MASK_GEOMETRY_ENCODING
    rle: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_geometry(self) -> "MaskGeometryRow":
        if self.x2 <= self.x1 or self.y2 <= self.y1:
            raise ValueError("mask bounding box must have positive width and height")
        if self.encoding != MASK_GEOMETRY_ENCODING:
            raise ValueError(f"unsupported mask geometry encoding: {self.encoding!r}")
        if self.mask_hash != self.mask_sha256[:8]:
            raise ValueError("mask_hash must equal the first 8 characters of mask_sha256")
        expected = compute_mask_sha256(
            self.ffid, self.x1, self.y1, self.x2, self.y2, self.rle, encoding=self.encoding
        )
        if self.mask_sha256 != expected:
            raise ValueError(
                f"mask_sha256 mismatch: got {self.mask_sha256}, computed {expected}"
            )
        return self


INDEX_SCHEMAS: dict[str, type[IndexCommon]] = {
    "roi_state": RoiStateIndex,
    "mask_state": MaskStateIndex,
    "canonical_publication": CanonicalPublicationIndex,
}
