"""FastAPI router for ``/ichthyolith`` write and read routes."""

from __future__ import annotations

from collections import defaultdict
from contextlib import nullcontext
from datetime import timezone
from typing import Any

from amplify_db_utils import DuckDBParquetStore
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from improv.api.auth import READ, WRITE, require_scope
from improv.api.deps import get_service
from improv.hashing import canonical_data_hash
from improv.models.image import ImageRecord
from improv.models.provenance import ProvenanceEnvelope
from improv.service import ImageService
from improv.store.images import get_image, write_images
from pydantic import BaseModel, Field, ValidationError

from ichthyolith_db.dedup import (
    current_canonical_publications,
    current_mask_states,
    current_roi_state,
    current_roi_states,
    dedup_geometry_rows,
    dedup_index_rows,
)
from ichthyolith_db.ids import extract_ffid, obj_number, parse_roiid, roi_number
from ichthyolith_db.index import (
    INDEX_SCHEMAS,
    MASK_GEOMETRY_TABLE,
    CanonicalPublicationIndex,
    MaskGeometryRow,
    MaskStateIndex,
    RoiStateIndex,
)
from ichthyolith_db.records import (
    AllocatedMark,
    CanonicalPublication,
    DraftIdentity,
    FullframeRecord,
    FullframeRegistration,
    ImagingConfigurationRecord,
    InstrumentRecord,
    MarginMode,
    MaskStateRecord,
    ModelRecord,
    ModelRegistration,
    ModelTask,
    NumberingHistorySummary,
    ObjectLinkCreate,
    ObjectLinkKind,
    ObjectLinkRecord,
    RecordType,
    RoiStateRecord,
    SlideSectionRecord,
    UnindexedProvenanceRecord,
    entity_id,
)
from ichthyolith_db.sql.registry import IchthyolithRegistry, MarkRequest, RegistrationError

router = APIRouter(prefix="/ichthyolith", tags=["ichthyolith"])

_PAYLOAD_MODELS: dict[RecordType, type[BaseModel]] = {
    RecordType.ROI_STATE: RoiStateRecord,
    RecordType.MASK_STATE: MaskStateRecord,
    RecordType.CANONICAL_PUBLICATION: CanonicalPublication,
    RecordType.MASK_FEATURES: UnindexedProvenanceRecord,
    RecordType.MORPHOTYPE_TOOTH: UnindexedProvenanceRecord,
    RecordType.MORPHOTYPE_DENTICLE: UnindexedProvenanceRecord,
}

_MARK_SPECS: dict[RecordType, tuple[str, str]] = {
    RecordType.ROI_STATE: ("roi_mark", "roi_mark"),
    RecordType.MASK_STATE: ("roi_mask_mark", "roi_mask_mark"),
    RecordType.CANONICAL_PUBLICATION: ("publication_mark", "publication_mark"),
}


class RecordBatchRequest(BaseModel):
    records: list[dict[str, Any]] = Field(default_factory=list)


class RecordBatchResponse(BaseModel):
    kind: str
    written: list[AllocatedMark]


class GeometryBatchRequest(BaseModel):
    items: list[dict[str, Any]] = Field(default_factory=list)


class GeometryBatchResponse(BaseModel):
    written: int
    skipped: int


def _registry(request: Request) -> IchthyolithRegistry:
    return request.app.state.registry


def _write_guard(request: Request):
    if isinstance(request.app.state.store, DuckDBParquetStore):
        return request.app.state.columnar_write_lock
    return nullcontext()


def _record_identity_and_prov(rec: BaseModel):
    if isinstance(rec, MaskStateRecord):
        return rec.roi.identity, rec.provenance
    return rec.identity, rec.provenance  # type: ignore[attr-defined]


def _utc(dt):
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _geometry_row_exists(store: Any, mask_sha256: str) -> dict | None:
    rows = dedup_geometry_rows(
        store.read(MASK_GEOMETRY_TABLE, filters={"mask_sha256": mask_sha256})
    )
    if not rows:
        return None
    if len(rows) > 1:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"conflicting geometry rows stored for mask_sha256 {mask_sha256[:12]}",
        )
    return rows[0]


# --- Instruments & imaging configurations -------------------------------------


@router.post(
    "/instruments",
    response_model=InstrumentRecord,
    dependencies=[Depends(require_scope(WRITE))],
)
def upsert_instrument(
    body: InstrumentRecord,
    registry: IchthyolithRegistry = Depends(_registry),
) -> InstrumentRecord:
    try:
        return registry.upsert_instrument(body)
    except RegistrationError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None


@router.get(
    "/instruments",
    response_model=list[InstrumentRecord],
    dependencies=[Depends(require_scope(READ))],
)
def list_instruments(
    registry: IchthyolithRegistry = Depends(_registry),
) -> list[InstrumentRecord]:
    return registry.list_instruments()


@router.post(
    "/imaging-configurations",
    response_model=ImagingConfigurationRecord,
    dependencies=[Depends(require_scope(WRITE))],
)
def upsert_imaging_configuration(
    body: ImagingConfigurationRecord,
    registry: IchthyolithRegistry = Depends(_registry),
) -> ImagingConfigurationRecord:
    try:
        return registry.upsert_imaging_configuration(body)
    except RegistrationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.get(
    "/imaging-configurations",
    response_model=list[ImagingConfigurationRecord],
    dependencies=[Depends(require_scope(READ))],
)
def list_imaging_configurations(
    instrument_id: str | None = None,
    zoom: str | None = None,
    registry: IchthyolithRegistry = Depends(_registry),
) -> list[ImagingConfigurationRecord]:
    return registry.list_imaging_configurations(instrument_id=instrument_id, zoom=zoom)


# --- Fullframes & slide sections ----------------------------------------------


@router.post(
    "/fullframes",
    response_model=FullframeRecord,
    dependencies=[Depends(require_scope(WRITE))],
)
def register_fullframe(
    body: FullframeRegistration,
    request: Request,
    registry: IchthyolithRegistry = Depends(_registry),
) -> FullframeRecord:
    try:
        rec = registry.register_fullframe(body)
    except RegistrationError as exc:
        raise HTTPException(
            status_code=422, detail=str(exc)
        ) from None

    store = request.app.state.store
    parsers = request.app.state.config.parsers
    with _write_guard(request):
        if get_image(store, rec.ffid, parsers=parsers, instrument_hint=rec.instrument_id) is None:
            write_images(
                store,
                [
                    ImageRecord(
                        image_id=rec.ffid,
                        timestamp=_utc(rec.acquired_at),
                        instrument=rec.instrument_id,
                    )
                ],
                parsers=parsers,
            )
    return rec


@router.get(
    "/fullframes",
    response_model=list[FullframeRecord],
    dependencies=[Depends(require_scope(READ))],
)
def list_fullframes(
    ssid: str | None = None,
    site: str | None = None,
    core_hole: str | None = None,
    registry: IchthyolithRegistry = Depends(_registry),
) -> list[FullframeRecord]:
    return registry.list_fullframes(ssid=ssid, site=site, core_hole=core_hole)


@router.get(
    "/fullframes/{ffid}",
    response_model=FullframeRecord,
    dependencies=[Depends(require_scope(READ))],
)
def get_fullframe(
    ffid: str,
    registry: IchthyolithRegistry = Depends(_registry),
) -> FullframeRecord:
    rec = registry.get_fullframe(ffid)
    if rec is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"fullframe {ffid!r} not found"
        )
    return rec


@router.get(
    "/slide-sections",
    response_model=list[SlideSectionRecord],
    dependencies=[Depends(require_scope(READ))],
)
def list_slide_sections(
    site: str | None = None,
    core_hole: str | None = None,
    registry: IchthyolithRegistry = Depends(_registry),
) -> list[SlideSectionRecord]:
    return registry.list_slide_sections(site=site, core_hole=core_hole)


# --- ML Models ----------------------------------------------------------------


@router.post(
    "/models",
    response_model=ModelRecord,
    dependencies=[Depends(require_scope(WRITE))],
)
def register_model(
    body: ModelRegistration,
    registry: IchthyolithRegistry = Depends(_registry),
) -> ModelRecord:
    try:
        return registry.register_model(body)
    except RegistrationError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None


@router.post(
    "/models/{sha256}/retire",
    response_model=ModelRecord,
    dependencies=[Depends(require_scope(WRITE))],
)
def retire_model(
    sha256: str,
    registry: IchthyolithRegistry = Depends(_registry),
) -> ModelRecord:
    try:
        return registry.retire_model(sha256)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None


@router.get(
    "/models",
    response_model=list[ModelRecord],
    dependencies=[Depends(require_scope(READ))],
)
def list_models(
    task: ModelTask | None = None,
    include_retired: bool = False,
    registry: IchthyolithRegistry = Depends(_registry),
) -> list[ModelRecord]:
    return registry.list_models(task=task, include_retired=include_retired)


@router.get(
    "/models/{sha256}",
    response_model=ModelRecord,
    dependencies=[Depends(require_scope(READ))],
)
def get_model(
    sha256: str,
    registry: IchthyolithRegistry = Depends(_registry),
) -> ModelRecord:
    rec = registry.get_model(sha256)
    if rec is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"model {sha256!r} not found"
        )
    return rec


# --- Object links -------------------------------------------------------------


@router.post(
    "/object-links",
    response_model=ObjectLinkRecord,
    dependencies=[Depends(require_scope(WRITE))],
)
def create_object_link(
    body: ObjectLinkCreate,
    registry: IchthyolithRegistry = Depends(_registry),
) -> ObjectLinkRecord:
    try:
        return registry.create_object_link(body)
    except RegistrationError as exc:
        raise HTTPException(
            status_code=422, detail=str(exc)
        ) from None


@router.get(
    "/object-links",
    response_model=list[ObjectLinkRecord],
    dependencies=[Depends(require_scope(READ))],
)
def list_object_links(
    roiid: str | None = None,
    objid: str | None = None,
    ssid: str | None = None,
    kind: ObjectLinkKind | None = None,
    current_only: bool = True,
    registry: IchthyolithRegistry = Depends(_registry),
) -> list[ObjectLinkRecord]:
    return registry.list_object_links(
        roiid=roiid, objid=objid, ssid=ssid, kind=kind, current_only=current_only
    )


# --- Geometry write & read ----------------------------------------------------


@router.post(
    "/geometry",
    response_model=GeometryBatchResponse,
    dependencies=[Depends(require_scope(WRITE))],
)
def write_geometry(
    body: GeometryBatchRequest,
    request: Request,
    registry: IchthyolithRegistry = Depends(_registry),
) -> GeometryBatchResponse:
    if not body.items:
        return GeometryBatchResponse(written=0, skipped=0)

    validated: list[MaskGeometryRow] = []
    for idx, raw in enumerate(body.items):
        try:
            validated.append(MaskGeometryRow.model_validate(raw))
        except ValidationError as exc:
            raise HTTPException(
                status_code=422,
                detail={"index": idx, "errors": exc.errors(include_context=False)},
            ) from None

    # Validate ffid registration and check for intra-batch conflicts first.
    seen_in_batch: dict[str, MaskGeometryRow] = {}
    unique_items: list[MaskGeometryRow] = []
    checked_ffids: set[str] = set()
    for item in validated:
        if item.ffid not in checked_ffids:
            try:
                registry.require_fullframe(item.ffid)
            except RegistrationError as exc:
                raise HTTPException(
                    status_code=422, detail=str(exc)
                ) from None
            checked_ffids.add(item.ffid)

        prior = seen_in_batch.get(item.mask_sha256)
        if prior is not None:
            if prior != item:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"conflicting geometry for mask_sha256 {item.mask_sha256[:12]} in batch",
                )
            continue
        seen_in_batch[item.mask_sha256] = item
        unique_items.append(item)

    store = request.app.state.store
    to_write: list[dict[str, Any]] = []
    skipped = len(validated) - len(unique_items)

    with _write_guard(request):
        for item in unique_items:
            existing = _geometry_row_exists(store, item.mask_sha256)
            if existing is not None:
                existing_key = (
                    existing["ffid"],
                    existing["site"],
                    existing["ssid"],
                    existing["x1"],
                    existing["y1"],
                    existing["x2"],
                    existing["y2"],
                    existing["area_px"],
                    existing["encoding"],
                    existing["rle"],
                )
                item_key = (
                    item.ffid,
                    item.site,
                    item.ssid,
                    item.x1,
                    item.y1,
                    item.x2,
                    item.y2,
                    item.area_px,
                    item.encoding,
                    item.rle,
                )
                if existing_key != item_key:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"mask_sha256 {item.mask_sha256[:12]} already stored with different content",
                    )
                skipped += 1
            else:
                to_write.append(item.model_dump())

        if to_write:
            store.write(MASK_GEOMETRY_TABLE, to_write)

    return GeometryBatchResponse(written=len(to_write), skipped=skipped)


@router.get(
    "/geometry/{mask_sha256}",
    response_model=MaskGeometryRow,
    dependencies=[Depends(require_scope(READ))],
)
def get_geometry(mask_sha256: str, request: Request) -> MaskGeometryRow:
    row = _geometry_row_exists(request.app.state.store, mask_sha256)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"mask geometry {mask_sha256!r} not found",
        )
    row_clean = {k: v for k, v in row.items() if k != "written_at"}
    return MaskGeometryRow.model_validate(row_clean)


# --- Scientific record writes -------------------------------------------------


@router.post(
    "/records/{kind}",
    response_model=RecordBatchResponse,
    dependencies=[Depends(require_scope(WRITE))],
)
def write_records(
    kind: str,
    body: RecordBatchRequest,
    request: Request,
    registry: IchthyolithRegistry = Depends(_registry),
    service: ImageService = Depends(get_service),
) -> RecordBatchResponse:
    try:
        record_type = RecordType(kind)
    except ValueError:
        raise HTTPException(
            status_code=422,
            detail=f"unknown record kind {kind!r}",
        ) from None

    if not body.records:
        return RecordBatchResponse(kind=record_type.value, written=[])

    payload_cls = _PAYLOAD_MODELS[record_type]
    mark_spec = _MARK_SPECS.get(record_type)

    # 1. Validate every payload before touching SQL or the columnar store.
    validated: list[BaseModel] = []
    for idx, raw in enumerate(body.records):
        try:
            rec = payload_cls.model_validate(raw)
        except ValidationError as exc:
            raise HTTPException(
                status_code=422,
                detail={"index": idx, "errors": exc.errors(include_context=False)},
            ) from None

        if mark_spec is not None:
            mark_field, _ = mark_spec
            if getattr(rec, mark_field) is not None:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"record at index {idx} must omit {mark_field}; "
                        "marks are allocated by the service"
                    ),
                )
        validated.append(rec)

    # 2. Check ffid registrations, model registrations, geometry, and publication prerequisites.
    ff_cache: dict[str, FullframeRecord] = {}
    store = request.app.state.store

    for idx, rec in enumerate(validated):
        ident, prov = _record_identity_and_prov(rec)
        if ident.ffid not in ff_cache:
            ff = registry.get_fullframe(ident.ffid)
            if ff is None:
                raise HTTPException(
                    status_code=422,
                    detail=f"ffid {ident.ffid!r} is not registered (index {idx})",
                )
            ff_cache[ident.ffid] = ff

        if prov.model_ref is not None:
            model_row = registry.get_model_by_ref(prov.model_ref.name, prov.model_ref.sha256)
            if model_row is None:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"model_ref ({prov.model_ref.name!r}, {prov.model_ref.sha256[:12]}) "
                        f"is not registered (index {idx})"
                    ),
                )

        if isinstance(rec, MaskStateRecord):
            if _geometry_row_exists(store, rec.mask_sha256) is None:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"mask_sha256 {rec.mask_sha256!r} is not stored in mask_geometry "
                        f"(index {idx}); write geometry first"
                    ),
                )

        if (
            isinstance(rec, CanonicalPublication)
            and rec.margin_mode is MarginMode.MASK_HWAVG_FRACTION
        ):
            mask_rows = dedup_index_rows(
                store.read(
                    RecordType.MASK_STATE.value,
                    filters={"entity_id": rec.identity.roiid},
                )
            )
            matching_verified = any(
                r["roi_mask_mark"] == rec.roi_mask_mark
                and r["mask_sha256"] == rec.mask_sha256
                and r["review_status"] == "verified"
                for r in mask_rows
            )
            if not matching_verified:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"canonical_publication with mask_hwavg_fraction at index {idx} "
                        f"requires a verified mask_state for {rec.identity.roiid!r} "
                        f"at roi_mask_mark={rec.roi_mask_mark} with matching mask_sha256"
                    ),
                )

    # 3. Allocate marks in SQL for indexed kinds.
    allocated_marks: dict[str, int] = {}
    if mark_spec is not None:
        mark_field, mark_kind = mark_spec
        mark_requests: list[MarkRequest] = []
        for rec in validated:
            ident, prov = _record_identity_and_prov(rec)
            eid = entity_id(ident)
            obj_key = ""
            if isinstance(rec, MaskStateRecord) and not isinstance(ident, DraftIdentity):
                obj_key = rec.objid or ""
            mark_requests.append(
                MarkRequest(
                    revision_id=prov.revision_id,
                    entity_id=eid,
                    obj_key=obj_key,
                    mark_kind=mark_kind,
                )
            )
        try:
            allocated_marks = registry.allocate_marks(mark_requests)
        except RegistrationError as exc:
            raise HTTPException(
                status_code=422, detail=str(exc)
            ) from None

    # 4. Stamp marks, build envelopes grouped by instrument, register missing ROI images, ingest.
    envelopes_by_instrument: dict[str, list[ProvenanceEnvelope]] = defaultdict(list)
    roi_images_by_instrument: dict[str, dict[str, tuple[FullframeRecord, int | None]]] = (
        defaultdict(dict)
    )
    results: list[AllocatedMark] = []

    for rec in validated:
        ident, prov = _record_identity_and_prov(rec)
        eid = entity_id(ident)
        ff = ff_cache[ident.ffid]
        mark_val: int | None = None
        stamped = rec
        if mark_spec is not None:
            mark_field, _ = mark_spec
            mark_val = allocated_marks[prov.revision_id]
            stamped = rec.model_copy(update={mark_field: mark_val})

        data = stamped.model_dump(mode="json")
        data_hash = canonical_data_hash(data)
        env = ProvenanceEnvelope(
            image_id=eid,
            kind=record_type.value,
            source=prov.producer_id,
            timestamp=_utc(prov.recorded_at),
            data=data,
            instrument=ff.instrument_id,
            data_hash=data_hash,
        )
        envelopes_by_instrument[ff.instrument_id].append(env)

        roi_idx: int | None = None
        if not isinstance(ident, DraftIdentity):
            try:
                roi_idx = roi_number(eid)
            except ValueError:
                roi_idx = None
        roi_images_by_instrument[ff.instrument_id][eid] = (ff, roi_idx)

        objid_val = (
            rec.objid
            if isinstance(rec, MaskStateRecord)
            else (None if isinstance(ident, DraftIdentity) else ident.objid)
        )
        results.append(
            AllocatedMark(
                revision_id=prov.revision_id,
                entity_id=eid,
                objid=objid_val,
                mark=mark_val,
                data_hash=data_hash,
            )
        )

    parsers = request.app.state.config.parsers
    with _write_guard(request):
        for instrument_id, img_map in roi_images_by_instrument.items():
            missing_imgs: list[ImageRecord] = []
            for eid, (ff, roi_idx) in img_map.items():
                if get_image(store, eid, parsers=parsers, instrument_hint=instrument_id) is None:
                    missing_imgs.append(
                        ImageRecord(
                            image_id=eid,
                            timestamp=_utc(ff.acquired_at),
                            instrument=instrument_id,
                            parent_image_id=ff.ffid,
                            roi_index=roi_idx,
                        )
                    )
            if missing_imgs:
                write_images(store, missing_imgs, parsers=parsers)

        for _instrument_id, envs in envelopes_by_instrument.items():
            service.ingest_provenance(envs)

    return RecordBatchResponse(kind=record_type.value, written=results)


# --- Read routes --------------------------------------------------------------


def _filter_rows_for_objid(
    kind: str,
    rows: list[dict[str, Any]],
    objid: str,
    reassigned_to: set[str],
    additional_to: set[str],
    reassigned_away: set[str],
) -> list[dict[str, Any]]:
    matched: list[dict[str, Any]] = []
    for row in rows:
        eid = row["entity_id"]
        if eid in reassigned_to:
            # Reassigned ROI belongs to objid even when historical rows hold its original objid.
            if kind == RecordType.MASK_STATE.value:
                # Keep rows that aren't explicitly owned by an unrelated additional_object.
                if row.get("objid") == objid or row.get("objid") is None or _is_default_objid_of(eid, row.get("objid")):
                    matched.append(row)
            else:
                matched.append(row)
        elif eid in additional_to:
            if kind == RecordType.MASK_STATE.value:
                if row.get("objid") == objid:
                    matched.append(row)
            else:
                matched.append(row)
        elif row.get("objid") == objid and eid not in reassigned_away:
            matched.append(row)
    return matched


def _is_default_objid_of(roiid: str, row_objid: str | None) -> bool:
    if row_objid is None:
        return False
    try:
        rp = parse_roiid(roiid)
    except ValueError:
        return False
    return row_objid == f"{rp.ssid}__obj{rp.roi_number:05d}"


@router.get(
    "/index/{kind}",
    dependencies=[Depends(require_scope(READ))],
)
def read_index(
    kind: str,
    request: Request,
    entity_id: str | None = None,
    ffid: str | None = None,
    ssid: str | None = None,
    site: str | None = None,
    objid: str | None = None,
    registry: IchthyolithRegistry = Depends(_registry),
) -> list[dict[str, Any]]:
    schema_cls = INDEX_SCHEMAS.get(kind)
    if schema_cls is None:
        raise HTTPException(
            status_code=422,
            detail=f"unknown or unindexed record kind {kind!r}",
        )
    store = request.app.state.store

    if objid is not None:
        try:
            obj_ssid, reassigned_to, additional_to, reassigned_away = (
                registry.object_link_resolution(objid)
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=422, detail=str(exc)
            ) from None
        if ssid is not None and ssid != obj_ssid:
            return []
        filters: dict[str, Any] = {"ssid": obj_ssid}
        if entity_id is not None:
            filters["entity_id"] = entity_id
        if ffid is not None:
            filters["ffid"] = ffid
        if site is not None:
            filters["site"] = site
        rows = dedup_index_rows(store.read(kind, filters=filters))
        rows = _filter_rows_for_objid(
            kind, rows, objid, reassigned_to, additional_to, reassigned_away
        )
    else:
        filters = {}
        if entity_id is not None:
            filters["entity_id"] = entity_id
        if ffid is not None:
            filters["ffid"] = ffid
        if ssid is not None:
            filters["ssid"] = ssid
        if site is not None:
            filters["site"] = site
        rows = dedup_index_rows(store.read(kind, filters=filters or None))

    return [
        schema_cls.model_validate({k: v for k, v in r.items() if k != "written_at"}).model_dump(
            mode="json"
        )
        for r in rows
    ]


@router.get(
    "/roi-states/current",
    response_model=list[RoiStateIndex],
    dependencies=[Depends(require_scope(READ))],
)
def get_current_roi_states(
    request: Request,
    ffid: str = Query(..., min_length=1),
    include_inactive: bool = False,
) -> list[RoiStateIndex]:
    rows = dedup_index_rows(
        request.app.state.store.read(RecordType.ROI_STATE.value, filters={"ffid": ffid})
    )
    winners = current_roi_states(rows, include_inactive=include_inactive)
    return [
        RoiStateIndex.model_validate({k: v for k, v in r.items() if k != "written_at"})
        for _, r in sorted(winners.items())
    ]


@router.get(
    "/roi-states/{target_entity_id}/current",
    response_model=RoiStateIndex,
    dependencies=[Depends(require_scope(READ))],
)
def get_current_roi_state(
    target_entity_id: str,
    request: Request,
    include_inactive: bool = False,
) -> RoiStateIndex:
    rows = dedup_index_rows(
        request.app.state.store.read(
            RecordType.ROI_STATE.value, filters={"entity_id": target_entity_id}
        )
    )
    winner = current_roi_state(rows, include_inactive=include_inactive)
    if winner is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"no active roi_state for {target_entity_id!r}",
        )
    return RoiStateIndex.model_validate({k: v for k, v in winner.items() if k != "written_at"})


@router.get(
    "/roi-states/{target_entity_id}",
    response_model=list[RoiStateIndex],
    dependencies=[Depends(require_scope(READ))],
)
def get_roi_states(target_entity_id: str, request: Request) -> list[RoiStateIndex]:
    rows = dedup_index_rows(
        request.app.state.store.read(
            RecordType.ROI_STATE.value, filters={"entity_id": target_entity_id}
        )
    )
    rows.sort(key=lambda r: (r["roi_mark"], r["revision_id"]))
    return [
        RoiStateIndex.model_validate({k: v for k, v in r.items() if k != "written_at"})
        for r in rows
    ]


@router.get(
    "/numbering-history/{ssid}",
    response_model=NumberingHistorySummary,
    dependencies=[Depends(require_scope(READ))],
)
def get_numbering_history(
    ssid: str,
    request: Request,
    registry: IchthyolithRegistry = Depends(_registry),
) -> NumberingHistorySummary:
    rows = dedup_index_rows(
        request.app.state.store.read(RecordType.ROI_STATE.value, filters={"ssid": ssid})
    )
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
    for link in registry.list_object_links(ssid=ssid, current_only=False):
        try:
            roi_nums.add(roi_number(link.roiid))
        except ValueError:
            pass
        try:
            obj_nums.add(obj_number(link.objid))
        except ValueError:
            pass
    return NumberingHistorySummary(
        ssid=ssid,
        roi_numbers=sorted(roi_nums),
        obj_numbers=sorted(obj_nums),
    )


@router.get(
    "/mask-states/{target_entity_id}",
    response_model=list[MaskStateIndex],
    dependencies=[Depends(require_scope(READ))],
)
def get_mask_states(
    target_entity_id: str,
    request: Request,
    objid: str | None = None,
    current_only: bool = False,
) -> list[MaskStateIndex]:
    filters: dict[str, Any] = {"entity_id": target_entity_id}
    if objid is not None:
        filters["objid"] = objid
    rows = dedup_index_rows(
        request.app.state.store.read(RecordType.MASK_STATE.value, filters=filters)
    )
    if current_only:
        winners = current_mask_states(rows)
        rows = [
            winners[k]
            for k in sorted(winners, key=lambda pair: (pair[0], pair[1] or ""))
        ]
    else:
        rows.sort(key=lambda r: (r.get("objid") or "", r["roi_mask_mark"], r["revision_id"]))
    return [
        MaskStateIndex.model_validate({k: v for k, v in r.items() if k != "written_at"})
        for r in rows
    ]


@router.get(
    "/canonical-publications/{target_entity_id}",
    response_model=list[CanonicalPublicationIndex],
    dependencies=[Depends(require_scope(READ))],
)
def get_canonical_publications(
    target_entity_id: str,
    request: Request,
    current_only: bool = False,
) -> list[CanonicalPublicationIndex]:
    rows = dedup_index_rows(
        request.app.state.store.read(
            RecordType.CANONICAL_PUBLICATION.value,
            filters={"entity_id": target_entity_id},
        )
    )
    if current_only:
        winners = current_canonical_publications(rows)
        rows = list(winners.values())
    else:
        rows.sort(key=lambda r: (r["publication_mark"], r["revision_id"]))
    return [
        CanonicalPublicationIndex.model_validate(
            {k: v for k, v in r.items() if k != "written_at"}
        )
        for r in rows
    ]


@router.get(
    "/provenance/{target_entity_id}",
    dependencies=[Depends(require_scope(READ))],
)
def get_provenance_envelopes(
    target_entity_id: str,
    kind: str | None = None,
    data_hash: str | None = None,
    registry: IchthyolithRegistry = Depends(_registry),
    service: ImageService = Depends(get_service),
) -> list[dict[str, Any]]:
    try:
        ffid = extract_ffid(target_entity_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail=str(exc)
        ) from None
    ff = registry.get_fullframe(ffid)
    if ff is None:
        return []
    envelopes = service.get_provenance(
        target_entity_id, kind=kind, instrument=ff.instrument_id
    )
    if data_hash is not None:
        envelopes = [e for e in envelopes if e.data_hash == data_hash]
    return [e.model_dump(mode="json") for e in envelopes]
