"""Improv provenance plugins and image ID parser for ichthyolith records."""

from __future__ import annotations

from typing import Any, ClassVar

from improv.hashing import canonical_data_hash
from improv.ids import ImageIdParts
from improv.models.provenance import ProvenanceEnvelope
from pydantic import BaseModel

from ichthyolith_db.ids import extract_ffid
from ichthyolith_db.index import (
    INDEX_PARTITION_BY,
    CanonicalPublicationIndex,
    MaskStateIndex,
    RoiStateIndex,
)
from ichthyolith_db.records import (
    CanonicalPublication,
    CatalogueIdentity,
    DraftIdentity,
    MaskStateRecord,
    ProcessingProvenance,
    RecordType,
    RoiStateRecord,
    entity_id,
)

ICHTHYOLITH_PLUGIN_NAMES: tuple[str, ...] = (
    RecordType.ROI_STATE.value,
    RecordType.MASK_STATE.value,
    RecordType.CANONICAL_PUBLICATION.value,
)


def _common_columns(
    identity: CatalogueIdentity | DraftIdentity,
    prov: ProcessingProvenance,
    data_hash: str,
    *,
    revision_id: str,
    parent_revision_id: str | None,
    action: str | None,
    objid_override: str | None = None,
) -> dict[str, Any]:
    is_draft = isinstance(identity, DraftIdentity)
    resolved_objid = None if is_draft else (objid_override or identity.objid)
    return {
        "site": identity.site,
        "ssid": identity.ssid,
        "ffid": identity.ffid,
        "entity_id": entity_id(identity),
        "roiid": None if is_draft else identity.roiid,
        "objid": resolved_objid,
        "revision_id": revision_id,
        "parent_revision_id": parent_revision_id,
        "action": action,
        "producer_kind": prov.producer_kind.value,
        "producer_id": prov.producer_id,
        "recorded_at": prov.recorded_at,
        "model_name": prov.model_ref.name if prov.model_ref is not None else None,
        "model_sha256": prov.model_ref.sha256 if prov.model_ref is not None else None,
        "inference_parameter_hash": prov.inference_parameter_hash,
        "tool_versions": prov.tool_versions_json(),
        "prefect_flow_run_id": prov.prefect_flow_run_id,
        "prefect_task_run_id": prov.prefect_task_run_id,
        "data_hash": data_hash,
    }


class _IchthyolithPluginBase:
    """Base ProvenancePlugin projecting one envelope to one index row."""

    kind: ClassVar[str]
    payload_model: ClassVar[type[BaseModel]]
    index_schema: ClassVar[type[BaseModel]]
    partition_by: ClassVar[list[str]] = list(INDEX_PARTITION_BY)

    @property
    def index_table(self) -> str:
        return self.kind

    def create_index(self, store: Any) -> None:
        store.create_table(self.index_table, self.index_schema, partition_by=self.partition_by)

    def extract_index_record(self, envelope: ProvenanceEnvelope) -> dict | None:
        payload = self.payload_model.model_validate(envelope.data)
        data_hash = envelope.data_hash or canonical_data_hash(envelope.data)
        row = self.project(payload, data_hash)
        return self.index_schema(**row).model_dump()

    def project(self, payload: Any, data_hash: str) -> dict[str, Any]:
        raise NotImplementedError


class RoiStatePlugin(_IchthyolithPluginBase):
    kind = RecordType.ROI_STATE.value
    payload_model = RoiStateRecord
    index_schema = RoiStateIndex

    def project(self, p: RoiStateRecord, data_hash: str) -> dict[str, Any]:
        if p.roi_mark is None:
            raise ValueError("roi_state envelope is missing service-allocated roi_mark")
        box = p.bbox
        return {
            **_common_columns(
                p.identity,
                p.provenance,
                data_hash,
                revision_id=p.roi_revision_id or p.provenance.revision_id,
                parent_revision_id=p.parent_roi_revision_id or p.provenance.parent_revision_id,
                action=p.action.value,
            ),
            "roi_mark": p.roi_mark,
            "roi_class": p.roi_class.value,
            "x1": box.x1 if box is not None else None,
            "y1": box.y1 if box is not None else None,
            "x2": box.x2 if box is not None else None,
            "y2": box.y2 if box is not None else None,
            "confidence": p.confidence,
        }


class MaskStatePlugin(_IchthyolithPluginBase):
    kind = RecordType.MASK_STATE.value
    payload_model = MaskStateRecord
    index_schema = MaskStateIndex

    def project(self, p: MaskStateRecord, data_hash: str) -> dict[str, Any]:
        if p.roi_mask_mark is None:
            raise ValueError("mask_state envelope is missing service-allocated roi_mask_mark")
        return {
            **_common_columns(
                p.roi.identity,
                p.provenance,
                data_hash,
                revision_id=p.mask_revision_id or p.provenance.revision_id,
                parent_revision_id=p.parent_mask_revision_id or p.provenance.parent_revision_id,
                action=None,
                objid_override=p.objid,
            ),
            "roi_mask_mark": p.roi_mask_mark,
            "roi_revision_id": p.roi.roi_revision_id,
            "roi_mark": p.roi.roi_mark,
            "mask_sha256": p.mask_sha256,
            "review_status": p.review_status,
            "confidence": p.confidence,
        }


class CanonicalPublicationPlugin(_IchthyolithPluginBase):
    kind = RecordType.CANONICAL_PUBLICATION.value
    payload_model = CanonicalPublication
    index_schema = CanonicalPublicationIndex

    def project(self, p: CanonicalPublication, data_hash: str) -> dict[str, Any]:
        if p.publication_mark is None:
            raise ValueError(
                "canonical_publication envelope is missing service-allocated publication_mark"
            )
        return {
            **_common_columns(
                p.identity,
                p.provenance,
                data_hash,
                revision_id=p.provenance.revision_id,
                parent_revision_id=p.provenance.parent_revision_id,
                action=p.action.value,
            ),
            "publication_mark": p.publication_mark,
            "roi_mark": p.roi_mark,
            "roi_mask_mark": p.roi_mask_mark,
            "mask_sha256": p.mask_sha256,
            "margin": p.margin,
            "margin_mode": p.margin_mode.value,
            "margin_top": p.resolved_margin.top,
            "margin_right": p.resolved_margin.right,
            "margin_bottom": p.resolved_margin.bottom,
            "margin_left": p.resolved_margin.left,
            "crop_x1": p.crop_box.x1,
            "crop_y1": p.crop_box.y1,
            "crop_x2": p.crop_box.x2,
            "crop_y2": p.crop_box.y2,
        }


class IchthyolithImageIdParser:
    """Improv ``ImageIdParser`` for ichthyolith identifiers.

    Ichthyolith ids carry no acquisition timestamp, so ``parse()`` returns
    ``None`` and improv derives partition keys from each record's registered
    SQL ``instrument_id`` (passed as ``instrument``) plus the record's own
    ``timestamp`` (``recorded_at`` or ``acquired_at``).
    """

    def parse(self, image_id: str) -> ImageIdParts | None:
        return None

    def matches(self, image_id: str) -> bool:
        try:
            extract_ffid(image_id)
            return True
        except ValueError:
            return False


ICHTHYOLITH_PLUGINS: tuple[_IchthyolithPluginBase, ...] = (
    RoiStatePlugin(),
    MaskStatePlugin(),
    CanonicalPublicationPlugin(),
)


def register_improv_extensions() -> None:
    """Register the ichthyolith plugins and parser into improv's static registries."""
    from improv.config import PARSER_REGISTRY, PLUGIN_REGISTRY

    PLUGIN_REGISTRY.setdefault(RecordType.ROI_STATE.value, RoiStatePlugin)
    PLUGIN_REGISTRY.setdefault(RecordType.MASK_STATE.value, MaskStatePlugin)
    PLUGIN_REGISTRY.setdefault(
        RecordType.CANONICAL_PUBLICATION.value, CanonicalPublicationPlugin
    )
    PARSER_REGISTRY.setdefault("ichthyolith", IchthyolithImageIdParser)
