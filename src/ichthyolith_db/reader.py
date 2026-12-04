"""Direct read-only reader for a DuckDB/Parquet catalogue root.

Applies the exact same deduplication and current-state resolution rules as the
HTTP read routes and never writes to the store.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from amplify_db_utils import DuckDBParquetConfig, DuckDBParquetStore
from improv.models.image import ImageRecord
from improv.models.provenance import ProvenanceEnvelope

from ichthyolith_db.dedup import (
    current_canonical_publications,
    current_mask_states,
    current_roi_state,
    current_roi_states,
    dedup_geometry_rows,
    dedup_index_rows,
)
from ichthyolith_db.ids import obj_number, roi_number
from ichthyolith_db.index import (
    INDEX_PARTITION_BY,
    INDEX_SCHEMAS,
    MASK_GEOMETRY_PARTITION_BY,
    MASK_GEOMETRY_TABLE,
    CanonicalPublicationIndex,
    MaskGeometryRow,
    MaskStateIndex,
    RoiStateIndex,
)
from ichthyolith_db.records import NumberingHistorySummary, RecordType


class ParquetCatalogueReader:
    """Read-only reader over a local or S3 DuckDB/Parquet catalogue root."""

    def __init__(self, root: str | Path) -> None:
        self._store = DuckDBParquetStore(DuckDBParquetConfig(root=str(root)))
        self._store.register_table("images", ImageRecord, partition_by=["instrument", "year", "month"])
        self._store.register_table(
            "provenance", ProvenanceEnvelope, partition_by=["instrument", "year", "month"]
        )
        for name, schema in INDEX_SCHEMAS.items():
            self._store.register_table(name, schema, partition_by=list(INDEX_PARTITION_BY))
        self._store.register_table(
            MASK_GEOMETRY_TABLE, MaskGeometryRow, partition_by=list(MASK_GEOMETRY_PARTITION_BY)
        )

    def index_rows(self, kind: RecordType | str, **filters: Any) -> list[dict[str, Any]]:
        table = RecordType(kind).value if isinstance(kind, RecordType) else str(kind)
        if table not in INDEX_SCHEMAS:
            raise ValueError(f"unknown or unindexed record kind {kind!r}")
        active = {k: v for k, v in filters.items() if v is not None}
        return [
            {k: v for k, v in r.items() if k != "written_at"}
            for r in dedup_index_rows(self._store.read(table, filters=active or None))
        ]

    def roi_states(self, entity_id: str) -> list[RoiStateIndex]:
        rows = self.index_rows(RecordType.ROI_STATE, entity_id=entity_id)
        rows.sort(key=lambda r: (r["roi_mark"], r["revision_id"]))
        return [RoiStateIndex.model_validate(r) for r in rows]

    def current_roi_state(
        self, entity_id: str, *, include_inactive: bool = False
    ) -> RoiStateIndex | None:
        rows = self.index_rows(RecordType.ROI_STATE, entity_id=entity_id)
        winner = current_roi_state(rows, include_inactive=include_inactive)
        return RoiStateIndex.model_validate(winner) if winner is not None else None

    def current_roi_states(
        self, ffid: str, *, include_inactive: bool = False
    ) -> dict[str, RoiStateIndex]:
        rows = self.index_rows(RecordType.ROI_STATE, ffid=ffid)
        winners = current_roi_states(rows, include_inactive=include_inactive)
        return {eid: RoiStateIndex.model_validate(row) for eid, row in sorted(winners.items())}

    def numbering_history(self, ssid: str) -> NumberingHistorySummary:
        rows = self.index_rows(RecordType.ROI_STATE, ssid=ssid)
        roi_nums: set[int] = set()
        obj_nums: set[int] = set()
        for row in rows:
            if row.get("roiid"):
                try:
                    roi_nums.add(roi_number(row["roiid"]))
                except ValueError:
                    pass
            if row.get("objid"):
                try:
                    obj_nums.add(obj_number(row["objid"]))
                except ValueError:
                    pass
        return NumberingHistorySummary(
            ssid=ssid, roi_numbers=sorted(roi_nums), obj_numbers=sorted(obj_nums)
        )

    def mask_states(
        self,
        entity_id: str,
        *,
        objid: str | None = None,
        current_only: bool = False,
    ) -> list[MaskStateIndex]:
        rows = self.index_rows(RecordType.MASK_STATE, entity_id=entity_id, objid=objid)
        if current_only:
            winners = current_mask_states(rows)
            rows = [
                winners[k]
                for k in sorted(winners, key=lambda pair: (pair[0], pair[1] or ""))
            ]
        else:
            rows.sort(key=lambda r: (r.get("objid") or "", r["roi_mask_mark"], r["revision_id"]))
        return [MaskStateIndex.model_validate(r) for r in rows]

    def canonical_publications(
        self, entity_id: str, *, current_only: bool = False
    ) -> list[CanonicalPublicationIndex]:
        rows = self.index_rows(RecordType.CANONICAL_PUBLICATION, entity_id=entity_id)
        if current_only:
            rows = list(current_canonical_publications(rows).values())
        else:
            rows.sort(key=lambda r: (r["publication_mark"], r["revision_id"]))
        return [CanonicalPublicationIndex.model_validate(r) for r in rows]

    def geometry(self, mask_sha256: str) -> MaskGeometryRow | None:
        rows = dedup_geometry_rows(
            self._store.read(MASK_GEOMETRY_TABLE, filters={"mask_sha256": mask_sha256})
        )
        if not rows:
            return None
        if len(rows) > 1:
            raise RuntimeError(f"conflicting geometry rows stored for {mask_sha256[:12]}")
        return MaskGeometryRow.model_validate(
            {k: v for k, v in rows[0].items() if k != "written_at"}
        )
