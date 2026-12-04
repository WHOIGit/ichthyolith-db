"""Shared persisted record types for the ichthyolith catalogue.

Owned by ``ichthyolith-db`` and imported by ``ichthyoflow`` and downstream
readers. This module has no service dependencies (no FastAPI, SQLAlchemy,
uvicorn, or Alembic).
"""

from __future__ import annotations

import json
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from ichthyolith_db.ids import BoundingBox, decode_roi_coords

Identifier = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    ),
]
"""A path-safe pipeline identifier without whitespace or path separators."""

Checksum = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        pattern=r"^[0-9a-f]{64}$",
    ),
]
"""A lowercase hexadecimal SHA-256 digest."""

MaskHash = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        pattern=r"^[0-9a-f]{8}$",
    ),
]
"""The eight-character lowercase hexadecimal prefix of a mask's SHA-256."""

RoiCoords = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        pattern=r"^[0-9a-f]{16}$",
    ),
]
"""Canonical 16-character lowercase hex encoding of ``(x1, y1, x2, y2)``."""


class ProducerKind(StrEnum):
    """The actor type that produced a catalogue fact."""

    INFERENCE = "inference"
    HUMAN = "human"
    SYSTEM = "system"


class CatalogueAction(StrEnum):
    """Meaningful changes retained in append-only ROI history."""

    INFERRED = "inferred"
    ACCEPTED = "accepted"
    CORRECTED = "corrected"
    CREATED = "created"
    DELETED = "deleted"
    RETIRED = "retired"
    SPLIT = "split"
    MERGED = "merged"


class PublicationAction(StrEnum):
    """Actions recorded on canonical ROI publications."""

    CREATED = "created"
    UPDATED = "updated"


class RecordType(StrEnum):
    """Scientific record kinds (Improv provenance ``kind`` values)."""

    ROI_STATE = "roi_state"
    MASK_STATE = "mask_state"
    MASK_FEATURES = "mask_features"
    MORPHOTYPE_TOOTH = "morphotype_tooth"
    MORPHOTYPE_DENTICLE = "morphotype_denticle"
    CANONICAL_PUBLICATION = "canonical_publication"


class RoiClass(StrEnum):
    """The coarse class that routes downstream ROI processing."""

    TOOTH = "tooth"
    DENTICLE = "denticle"
    FRAGMENT = "fragment"
    OTHER = "other"


class MarginMode(StrEnum):
    """Margin semantics shared across mask postprocessing and canonical crops."""

    PIXELS = "pixels"
    BOX_HWAVG_FRACTION = "box_hwavg_fraction"
    MASK_HWAVG_FRACTION = "mask_hwavg_fraction"


class ModelTask(StrEnum):
    """Registered ML model task kinds."""

    DETECTOR = "detector"
    SEGMENTER = "segmenter"
    TOOTH_CLASSIFIER = "tooth_classifier"
    DENTICLE_CLASSIFIER = "denticle_classifier"


class ObjectLinkKind(StrEnum):
    """Exceptional ROI-to-object link kinds stored in SQL ``object_link``."""

    ADDITIONAL_OBJECT = "additional_object"
    REASSIGNED = "reassigned"
    CANONICAL = "canonical"


class ModelRef(BaseModel):
    """Content-identified reference to a registered single-file ML model."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1)
    sha256: Checksum

    @field_validator("name")
    @classmethod
    def validate_single_file_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped or "/" in stripped or "\\" in stripped or stripped in {".", ".."}:
            raise ValueError("model_ref.name must be a single file name, not a path or directory")
        return stripped


class ResolvedMargin(BaseModel):
    """Actual per-side pixel padding applied after clipping to the fullframe."""

    model_config = ConfigDict(frozen=True)

    top: int = Field(ge=0)
    right: int = Field(ge=0)
    bottom: int = Field(ge=0)
    left: int = Field(ge=0)


class CatalogueIdentity(BaseModel):
    """The identifier lineage for one numbered ROI and its physical object."""

    model_config = ConfigDict(frozen=True)

    site: Identifier
    ssid: Identifier
    ffid: Identifier
    roiid: Identifier
    objid: Identifier

    @model_validator(mode="after")
    def validate_lineage(self) -> "CatalogueIdentity":
        if not self.ffid.startswith(self.ssid):
            raise ValueError("ffid must begin with ssid")
        if not self.roiid.startswith(self.ffid):
            raise ValueError("roiid must begin with ffid")
        if not self.objid.startswith(self.ssid):
            raise ValueError("objid must begin with ssid")
        return self

    @property
    def entity_id(self) -> str:
        return self.roiid


class DraftIdentity(BaseModel):
    """Identity of an unvalidated ROI: no ROI number, ``roiid``, or ``objid`` yet.

    ``draft_id`` is ``{ffid}__draft_{roi_coords}`` of the draft's box.
    """

    model_config = ConfigDict(frozen=True)

    site: Identifier
    ssid: Identifier
    ffid: Identifier
    draft_id: Identifier

    @model_validator(mode="after")
    def validate_lineage(self) -> "DraftIdentity":
        if not self.ffid.startswith(self.ssid):
            raise ValueError("ffid must begin with ssid")
        prefix = f"{self.ffid}__draft_"
        if not self.draft_id.startswith(prefix):
            raise ValueError("draft_id must be {ffid}__draft_{roi_coords}")
        decode_roi_coords(self.draft_id[len(prefix) :])
        return self

    @property
    def entity_id(self) -> str:
        return self.draft_id


def entity_id(identity: CatalogueIdentity | DraftIdentity) -> str:
    """The id a record's history is kept under: ``roiid``, or ``draft_id``."""
    return identity.draft_id if isinstance(identity, DraftIdentity) else identity.roiid


def _validate_relative_s3_key(value: str) -> str:
    if value != value.strip() or value.startswith("/"):
        raise ValueError("S3 key must be relative and must not have whitespace")
    if "//" in value or any(part in {"", ".", ".."} for part in value.split("/")):
        raise ValueError("S3 key must not contain empty or traversal segments")
    return value


class S3ObjectRef(BaseModel):
    """An immutable object-store reference retained by the catalogue."""

    model_config = ConfigDict(frozen=True)

    bucket: Identifier
    key: str = Field(min_length=1)
    checksum_sha256: Checksum | None = None
    media_type: str | None = Field(default=None, min_length=1)

    @field_validator("key")
    @classmethod
    def validate_key(cls, value: str) -> str:
        return _validate_relative_s3_key(value)


class PublishedFile(BaseModel):
    """One canonical file written by a publication, with its key and SHA-256."""

    model_config = ConfigDict(frozen=True)

    key: str = Field(min_length=1)
    sha256: Checksum
    media_type: str | None = Field(default=None, min_length=1)

    @field_validator("key")
    @classmethod
    def validate_key(cls, value: str) -> str:
        return _validate_relative_s3_key(value)


class ProcessingProvenance(BaseModel):
    """Who or what produced a revision, independent of storage location."""

    model_config = ConfigDict(frozen=True)

    producer_kind: ProducerKind
    producer_id: Identifier
    revision_id: Identifier
    recorded_at: datetime
    model_ref: ModelRef | None = None
    inference_parameter_hash: Checksum | None = None
    tool_versions: dict[str, str] | None = None
    parent_revision_id: Identifier | None = None
    prefect_flow_run_id: str | None = Field(default=None, min_length=1)
    prefect_task_run_id: str | None = Field(default=None, min_length=1)

    @field_validator("tool_versions", mode="before")
    @classmethod
    def parse_tool_versions(cls, value: Any) -> Any:
        if isinstance(value, str):
            parsed = json.loads(value)
            if not isinstance(parsed, dict):
                raise ValueError("tool_versions JSON must be an object mapping tool names to versions")
            return parsed
        return value

    @model_validator(mode="after")
    def validate_human_recipe_null(self) -> "ProcessingProvenance":
        if self.producer_kind is ProducerKind.HUMAN:
            if (
                self.model_ref is not None
                or self.inference_parameter_hash is not None
                or self.tool_versions is not None
            ):
                raise ValueError("human rows must have null model_ref, inference_parameter_hash, and tool_versions")
        return self

    def tool_versions_json(self) -> str | None:
        if self.tool_versions is None:
            return None
        return json.dumps(self.tool_versions, sort_keys=True, separators=(",", ":"))


class MarkedRevision(BaseModel):
    """A generic append-only state revision ordered within one entity stream."""

    model_config = ConfigDict(frozen=True)

    entity_id: Identifier
    mark: int = Field(ge=0)
    action: CatalogueAction
    provenance: ProcessingProvenance


class RoiCatalogueRecord(MarkedRevision):
    """Shared catalogue state for an ROI before process-specific fields apply."""

    identity: CatalogueIdentity | DraftIdentity
    bbox: BoundingBox | None = None

    @model_validator(mode="after")
    def validate_entity_identity(self) -> "RoiCatalogueRecord":
        if self.entity_id != entity_id(self.identity):
            raise ValueError("entity_id must equal the identity's entity_id")
        if self.action in (CatalogueAction.DELETED, CatalogueAction.RETIRED):
            if self.bbox is not None:
                raise ValueError(f"{self.action.value} ROI records must not carry a bounding box")
        elif self.bbox is None:
            raise ValueError("active ROI records require a bounding box")
        return self


class RoiStateRef(BaseModel):
    """Catalogue recipe for one ROI state (numbered ROI or draft)."""

    model_config = ConfigDict(frozen=True)

    identity: CatalogueIdentity | DraftIdentity
    roi_revision_id: Identifier
    roi_mark: int = Field(ge=0)
    bbox: BoundingBox


class RoiStateRecord(BaseModel):
    """Persisted payload for a ``roi_state`` provenance envelope.

    Clients omit ``roi_mark`` (leave ``None``); the catalogue service allocates
    and stamps it keyed by ``provenance.revision_id``.
    """

    model_config = ConfigDict(frozen=True)

    identity: CatalogueIdentity | DraftIdentity
    roi_mark: int | None = Field(default=None, ge=0)
    roi_revision_id: Identifier | None = None
    parent_roi_revision_id: Identifier | None = None
    action: CatalogueAction
    roi_class: RoiClass
    bbox: BoundingBox | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    options: dict[str, Any] | None = None
    provenance: ProcessingProvenance

    @model_validator(mode="after")
    def validate_state(self) -> "RoiStateRecord":
        if self.roi_revision_id is None:
            object.__setattr__(self, "roi_revision_id", self.provenance.revision_id)
        elif self.roi_revision_id != self.provenance.revision_id:
            raise ValueError("roi_revision_id must equal provenance.revision_id")

        if self.parent_roi_revision_id is None and self.provenance.parent_revision_id is not None:
            object.__setattr__(self, "parent_roi_revision_id", self.provenance.parent_revision_id)

        if self.action in (CatalogueAction.DELETED, CatalogueAction.RETIRED):
            if self.bbox is not None:
                raise ValueError(f"{self.action.value} ROI revisions must not carry a bounding box")
        elif self.bbox is None:
            raise ValueError("active ROI revisions require a bounding box")

        if self.provenance.producer_kind is ProducerKind.HUMAN and self.confidence is not None:
            raise ValueError("human ROI revisions cannot carry a detection confidence")
        return self


class MaskStateRecord(BaseModel):
    """Persisted payload for one ``mask_state`` envelope covering one ``(entity_id, objid)``.

    Clients omit ``roi_mask_mark``; the service allocates and stamps it keyed by
    ``provenance.revision_id`` within ``(entity_id, objid or "")``.
    """

    model_config = ConfigDict(frozen=True)

    roi: RoiStateRef
    objid: Identifier | None = None
    roi_mask_mark: int | None = Field(default=None, ge=0)
    mask_revision_id: Identifier | None = None
    parent_mask_revision_id: Identifier | None = None
    mask_sha256: Checksum
    review_status: Literal["inferred", "verified"] | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    options: dict[str, Any] | None = None
    provenance: ProcessingProvenance

    @model_validator(mode="after")
    def validate_mask_state(self) -> "MaskStateRecord":
        if self.mask_revision_id is None:
            object.__setattr__(self, "mask_revision_id", self.provenance.revision_id)
        elif self.mask_revision_id != self.provenance.revision_id:
            raise ValueError("mask_revision_id must equal provenance.revision_id")

        if self.parent_mask_revision_id is None and self.provenance.parent_revision_id is not None:
            object.__setattr__(self, "parent_mask_revision_id", self.provenance.parent_revision_id)

        ident = self.roi.identity
        if isinstance(ident, DraftIdentity):
            if self.objid is not None:
                raise ValueError("draft mask_state records must have objid=None")
        else:
            if self.objid is None:
                object.__setattr__(self, "objid", ident.objid)
            elif not self.objid.startswith(ident.ssid):
                raise ValueError("mask_state objid must belong to roi.identity.ssid")

        if self.review_status is None:
            derived = "verified" if self.provenance.producer_kind is ProducerKind.HUMAN else "inferred"
            object.__setattr__(self, "review_status", derived)
        elif self.provenance.producer_kind is ProducerKind.HUMAN and self.review_status != "verified":
            raise ValueError("human mask_state records must have review_status='verified'")

        if self.provenance.producer_kind is ProducerKind.HUMAN and self.confidence is not None:
            raise ValueError("human mask_state records cannot carry a confidence")
        return self


class CanonicalPublication(BaseModel):
    """Persisted payload for one ``canonical_publication`` provenance envelope."""

    model_config = ConfigDict(frozen=True)

    identity: CatalogueIdentity
    publication_mark: int | None = Field(default=None, ge=0)
    action: PublicationAction = PublicationAction.CREATED
    roi_mark: int = Field(ge=0)
    roi_mask_mark: int | None = Field(default=None, ge=0)
    mask_sha256: Checksum | None = None
    margin: float = Field(default=0.1, ge=0)
    margin_mode: MarginMode = MarginMode.BOX_HWAVG_FRACTION
    resolved_margin: ResolvedMargin
    crop_box: BoundingBox
    files: dict[str, PublishedFile] = Field(min_length=1)
    provenance: ProcessingProvenance

    @model_validator(mode="after")
    def validate_publication(self) -> "CanonicalPublication":
        if (self.roi_mask_mark is None) != (self.mask_sha256 is None):
            raise ValueError("roi_mask_mark and mask_sha256 must be published together")
        if self.margin_mode is MarginMode.MASK_HWAVG_FRACTION:
            if self.roi_mask_mark is None or self.mask_sha256 is None:
                raise ValueError(
                    "mask_hwavg_fraction publications require roi_mask_mark and mask_sha256 of a verified mask"
                )
        if self.margin_mode is MarginMode.PIXELS and self.margin != int(self.margin):
            raise ValueError("pixels margin_mode requires an integer margin")
        return self


class UnindexedProvenanceRecord(BaseModel):
    """Generic validated payload for unindexed kinds (``mask_features``, ``morphotype_*``)."""

    model_config = ConfigDict(frozen=True, extra="allow")

    identity: CatalogueIdentity | DraftIdentity
    provenance: ProcessingProvenance


# --- Registry & API DTOs (shared between service and client) -----------------


class InstrumentRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    instrument_id: Identifier
    institute: str = Field(min_length=1)
    microscope_model: str = Field(min_length=1)
    notes: str | None = None


class ImagingConfigurationRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    config_id: str = Field(min_length=1)
    instrument_id: Identifier
    zoom: str = Field(min_length=1)
    pixel_size_um: float | None = Field(default=None, gt=0)
    fov_width_mm: float | None = Field(default=None, gt=0)
    fov_height_mm: float | None = Field(default=None, gt=0)
    notes: str | None = None


class FullframeRegistration(BaseModel):
    """Input to register a fullframe (and any missing site/sample/slide_section)."""

    model_config = ConfigDict(frozen=True)

    site: Identifier
    sample: str = Field(min_length=1)
    nof: str = Field(min_length=1)
    internal_id: Identifier | None = None
    ffid: Identifier
    zoom: str = Field(min_length=1)
    instrument_id: Identifier
    imaging_configuration_id: str | None = None
    focus_area: int | None = Field(default=None, ge=1)
    acquired_at: datetime
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    ff_key: str = Field(min_length=1)
    heightmap_key: str | None = None
    pixel_size_um: float | None = Field(default=None, gt=0)
    slide_id: str | None = None
    ff_original_file: str | None = None
    raw_done_key: str | None = None
    raw_done_sha256: Checksum | None = None
    heightmap_done_key: str | None = None
    heightmap_done_sha256: Checksum | None = None
    config_done_key: str | None = None
    config_done_sha256: Checksum | None = None
    site_parts: dict[str, str | None] | None = None
    sample_parts: dict[str, str | None] | None = None


class FullframeRecord(BaseModel):
    """Registered fullframe returned by the service."""

    model_config = ConfigDict(frozen=True)

    ffid: str
    ssid: str
    site: str
    sample: str
    zoom: str
    focus_area: int | None = None
    instrument_id: str
    imaging_configuration_id: str | None = None
    acquired_at: datetime
    pixel_size_um: float | None = None
    width: int
    height: int
    slide_id: str | None = None
    ff_original_file: str | None = None
    ff_key: str
    heightmap_key: str | None = None
    raw_done_key: str | None = None
    raw_done_sha256: str | None = None
    heightmap_done_key: str | None = None
    heightmap_done_sha256: str | None = None
    config_done_key: str | None = None
    config_done_sha256: str | None = None
    registered_at: datetime


class SlideSectionRecord(BaseModel):
    """Registered slide section with sample and site parts."""

    model_config = ConfigDict(frozen=True)

    ssid: str
    sample_id: str
    site: str
    site_type: str | None = None
    site_number: str | None = None
    sample: str
    core_hole: str | None = None
    core_type: str | None = None
    core_section_half: str | None = None
    core_topbottom_depth: str | None = None
    internal_id: str | None = None
    nof: str


class ModelRegistration(BaseModel):
    """Input to register an ML model file under ``s3://paleofishes/models/``."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1)
    sha256: Checksum
    size_bytes: int = Field(ge=0)
    s3_key: str = Field(min_length=1)
    task: ModelTask
    framework: str = Field(min_length=1)
    notes: str | None = None

    @field_validator("name")
    @classmethod
    def validate_single_file(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped or "/" in stripped or "\\" in stripped or stripped in {".", ".."}:
            raise ValueError("model name must be a single file name")
        return stripped

    @field_validator("s3_key")
    @classmethod
    def validate_s3_key(cls, value: str) -> str:
        return _validate_relative_s3_key(value)


class ModelRecord(BaseModel):
    """Registered ML model returned by the service."""

    model_config = ConfigDict(frozen=True)

    id: int
    name: str
    sha256: Checksum
    size_bytes: int
    s3_key: str
    task: ModelTask
    framework: str
    registered_at: datetime
    notes: str | None = None
    retired: bool = False

    @property
    def ref(self) -> ModelRef:
        return ModelRef(name=self.name, sha256=self.sha256)


class ObjectLinkCreate(BaseModel):
    """Input to append an exceptional ROI-object link."""

    model_config = ConfigDict(frozen=True)

    link_id: Identifier | None = None
    roiid: Identifier
    objid: Identifier
    kind: ObjectLinkKind
    decided_by: Identifier
    decided_at: datetime
    review_ref: str | None = None
    supersedes_link_id: Identifier | None = None


class ObjectLinkRecord(BaseModel):
    """Stored ROI-object link returned by the service."""

    model_config = ConfigDict(frozen=True)

    link_id: str
    ssid: str
    roiid: str
    objid: str
    kind: ObjectLinkKind
    decided_by: str
    decided_at: datetime
    review_ref: str | None = None
    supersedes_link_id: str | None = None
    superseded_at: datetime | None = None


class AllocatedMark(BaseModel):
    """One written record's allocated mark returned by batch write routes."""

    model_config = ConfigDict(frozen=True)

    revision_id: str
    entity_id: str
    objid: str | None = None
    mark: int | None = None
    data_hash: str


class NumberingHistorySummary(BaseModel):
    """All ROI and object numbers ever used in a slide section."""

    model_config = ConfigDict(frozen=True)

    ssid: str
    roi_numbers: list[int]
    obj_numbers: list[int]

    def next_free(self) -> int:
        highest = max((*self.roi_numbers, *self.obj_numbers), default=0)
        return highest + 1
