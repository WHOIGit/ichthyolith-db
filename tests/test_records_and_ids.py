"""Tests for shared catalogue record types, ID parsing, index schemas, geometry, and dedup (Tasks 2.1-2.5)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from ichthyolith_db.dedup import (
    current_canonical_publications,
    current_mask_states,
    current_roi_state,
    current_roi_states,
    dedup_index_rows,
)
from ichthyolith_db.ids import (
    BoundingBox,
    decode_roi_coords,
    draft_id,
    encode_roi_coords,
    extract_ffid,
    obj_id,
    parse_draft_id,
    parse_ffid,
    parse_objid,
    parse_roiid,
    roi_id,
    roi_number,
)
from ichthyolith_db.index import (
    INDEX_SCHEMAS,
    MASK_GEOMETRY_ENCODING,
    CanonicalPublicationIndex,
    IndexCommon,
    MaskGeometryRow,
    MaskStateIndex,
    RoiStateIndex,
    compute_mask_sha256,
)
from ichthyolith_db.records import (
    CanonicalPublication,
    CatalogueAction,
    CatalogueIdentity,
    DraftIdentity,
    MarginMode,
    MaskStateRecord,
    ModelRef,
    ProcessingProvenance,
    ProducerKind,
    PublicationAction,
    PublishedFile,
    RecordType,
    ResolvedMargin,
    RoiCatalogueRecord,
    RoiClass,
    RoiStateRecord,
    RoiStateRef,
    S3ObjectRef,
)

T0 = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
SITE = "TN449-3GC"
SSID = "TN449-3GC__104-106cm__N1of1"
FFID = f"{SSID}_Z200"
ROIID = f"{FFID}__roi00042"
OBJID = f"{SSID}__obj00042"
BOX = BoundingBox(x1=9814, y1=960, x2=10197, y2=1288)
SHA_A = "a" * 64
SHA_B = "b" * 64
MODEL_REF = ModelRef(name="yolo26s.pt", sha256=SHA_A)


def identity() -> CatalogueIdentity:
    return CatalogueIdentity(site=SITE, ssid=SSID, ffid=FFID, roiid=ROIID, objid=OBJID)


def inf_prov(
    rev: str = "rev-1",
    *,
    minutes: int = 0,
    parent: str | None = None,
    param_hash: str | None = SHA_B,
    tool_versions: dict[str, str] | None = None,
) -> ProcessingProvenance:
    return ProcessingProvenance(
        producer_kind=ProducerKind.INFERENCE,
        producer_id="detector",
        revision_id=rev,
        recorded_at=T0 + timedelta(minutes=minutes),
        model_ref=MODEL_REF,
        inference_parameter_hash=param_hash,
        tool_versions=tool_versions or {"sati": "0.4.0"},
        parent_revision_id=parent,
    )


def human_prov(rev: str = "rev-h", *, minutes: int = 1, parent: str | None = None) -> ProcessingProvenance:
    return ProcessingProvenance(
        producer_kind=ProducerKind.HUMAN,
        producer_id="reviewer-a",
        revision_id=rev,
        recorded_at=T0 + timedelta(minutes=minutes),
        parent_revision_id=parent,
    )


# --- Task 2.1: shared record types -------------------------------------------


def test_canonical_catalogue_record_validates() -> None:
    record = RoiCatalogueRecord(
        entity_id=identity().roiid,
        mark=0,
        action=CatalogueAction.INFERRED,
        provenance=inf_prov(),
        identity=identity(),
        bbox=BOX,
    )
    assert record.identity.objid == OBJID
    assert record.mark == 0


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("ssid", "whoi/sample_N1of2"),
        ("ffid", "other__104-106cm__N1of1_Z200"),
        ("roiid", f"{FFID}__roi00042 bad"),
        ("objid", "other__104-106cm__N1of1__obj00042"),
    ],
)
def test_malformed_identifier_or_lineage_is_rejected(field: str, value: str) -> None:
    data = identity().model_dump()
    data[field] = value
    with pytest.raises(ValidationError):
        CatalogueIdentity(**data)


def test_box_convention_rejects_zero_or_negative_extent() -> None:
    with pytest.raises(ValidationError):
        BoundingBox(x1=10, y1=10, x2=10, y2=20)
    with pytest.raises(ValidationError):
        BoundingBox(x1=10, y1=20, x2=20, y2=15)
    with pytest.raises(ValidationError):
        BoundingBox(x1=-1, y1=0, x2=10, y2=10)


def test_s3_reference_rejects_traversal() -> None:
    with pytest.raises(ValidationError):
        S3ObjectRef(bucket="paleofishes", key="rois/../outside.png")


@pytest.mark.parametrize("action", [CatalogueAction.DELETED, CatalogueAction.RETIRED])
def test_deleted_and_retired_records_cannot_carry_a_box(action: CatalogueAction) -> None:
    with pytest.raises(ValidationError):
        RoiStateRecord(
            identity=identity(),
            action=action,
            roi_class=RoiClass.TOOTH,
            bbox=BOX,
            provenance=human_prov(),
        )
    ok = RoiStateRecord(
        identity=identity(),
        action=action,
        roi_class=RoiClass.TOOTH,
        bbox=None,
        provenance=human_prov(),
    )
    assert ok.bbox is None and ok.action is action


def test_active_roi_requires_box_and_no_staging_key_field() -> None:
    assert "chip" not in RoiStateRecord.model_fields
    with pytest.raises(ValidationError):
        RoiStateRecord(
            identity=identity(),
            action=CatalogueAction.INFERRED,
            roi_class=RoiClass.TOOTH,
            bbox=None,
            provenance=inf_prov(),
        )


def test_human_rows_reject_recipe_fields_and_confidence() -> None:
    with pytest.raises(ValidationError):
        ProcessingProvenance(
            producer_kind=ProducerKind.HUMAN,
            producer_id="reviewer-a",
            revision_id="h-1",
            recorded_at=T0,
            model_ref=MODEL_REF,
        )
    with pytest.raises(ValidationError):
        RoiStateRecord(
            identity=identity(),
            action=CatalogueAction.ACCEPTED,
            roi_class=RoiClass.TOOTH,
            bbox=BOX,
            confidence=0.9,
            provenance=human_prov(),
        )


def test_model_ref_rejects_directory_paths() -> None:
    with pytest.raises(ValidationError):
        ModelRef(name="models/yolo26s.pt", sha256=SHA_A)


def test_canonical_publication_validation() -> None:
    pub_file = {"chip": PublishedFile(key="roi_chips/s/ss/r.chip.png", sha256=SHA_A)}
    resolved = ResolvedMargin(top=4, right=4, bottom=4, left=4)
    crop = BoundingBox(x1=9810, y1=956, x2=10201, y2=1292)

    roi_only = CanonicalPublication(
        identity=identity(),
        action=PublicationAction.CREATED,
        roi_mark=2,
        margin=0.1,
        margin_mode=MarginMode.BOX_HWAVG_FRACTION,
        resolved_margin=resolved,
        crop_box=crop,
        files=pub_file,
        provenance=human_prov("pub-1"),
    )
    assert roi_only.mask_sha256 is None and roi_only.publication_mark is None

    # Pairing mismatch rejected
    with pytest.raises(ValidationError):
        CanonicalPublication(
            identity=identity(),
            roi_mark=2,
            roi_mask_mark=1,
            resolved_margin=resolved,
            crop_box=crop,
            files=pub_file,
            provenance=human_prov("pub-2"),
        )

    # mask_hwavg_fraction requires mask_mark and mask_sha256
    with pytest.raises(ValidationError):
        CanonicalPublication(
            identity=identity(),
            roi_mark=2,
            margin=0.1,
            margin_mode=MarginMode.MASK_HWAVG_FRACTION,
            resolved_margin=resolved,
            crop_box=crop,
            files=pub_file,
            provenance=human_prov("pub-3"),
        )

    # Non-integer pixels margin rejected
    with pytest.raises(ValidationError):
        CanonicalPublication(
            identity=identity(),
            roi_mark=2,
            margin=2.5,
            margin_mode=MarginMode.PIXELS,
            resolved_margin=resolved,
            crop_box=crop,
            files=pub_file,
            provenance=human_prov("pub-4"),
        )

    # Clipped crop records actual per-side pixels applied
    clipped = CanonicalPublication(
        identity=identity(),
        action=PublicationAction.UPDATED,
        roi_mark=2,
        roi_mask_mark=1,
        mask_sha256=SHA_A,
        margin=0.1,
        margin_mode=MarginMode.MASK_HWAVG_FRACTION,
        resolved_margin=ResolvedMargin(top=2, right=4, bottom=4, left=0),
        crop_box=BoundingBox(x1=0, y1=0, x2=104, y2=64),
        files=pub_file,
        provenance=human_prov("pub-5"),
    )
    assert clipped.resolved_margin.left == 0 and clipped.crop_box.x1 == 0


# --- Task 2.2: ID parsing & roi_coords ---------------------------------------


def test_parse_ffid_variants() -> None:
    p = parse_ffid("105__ODP-886__C_7H_5W_65-68cm__N2of3_Z200")
    assert (p.internal_id, p.site, p.sample, p.nof, p.zoom, p.focus_area) == (
        "105",
        "ODP-886",
        "C_7H_5W_65-68cm",
        "N2of3",
        "Z200",
        None,
    )
    assert p.site_parts == {"site_type": "ODP", "site_number": "886"}
    assert p.sample_parts == {
        "core_hole": "C",
        "core_type": "7H",
        "core_section_half": "5W",
        "core_topbottom_depth": "65-68cm",
    }

    fa = parse_ffid("TN449-3GC__104-106cm__N1of2_fa2_Z500")
    assert (fa.ssid, fa.focus_area, fa.zoom) == ("TN449-3GC__104-106cm__N1of2", 2, "Z500")

    legacy = parse_ffid("069__DSDP-596__3H_3W_80-83cm__N1of2_fa1_X5")
    assert (legacy.ssid, legacy.focus_area, legacy.zoom) == (
        "069__DSDP-596__3H_3W_80-83cm__N1of2",
        1,
        "X5",
    )


def test_parse_roiid_and_objid() -> None:
    rp = parse_roiid("TN449-3GC__104-106cm__N1of1_Z200__roi00042")
    assert (rp.ffid, rp.ssid, rp.roi_number) == (FFID, SSID, 42)
    assert roi_id(FFID, 42) == ROIID
    assert obj_id(SSID, 42) == OBJID
    op = parse_objid(OBJID)
    assert (op.ssid, op.obj_number) == (SSID, 42)


def test_parse_draft_id_and_no_roi_number() -> None:
    did = draft_id(FFID, BOX)
    assert did == f"{FFID}__draft_265603c027d50508"
    dp = parse_draft_id(did)
    assert (dp.ffid, dp.ssid, dp.bbox) == (FFID, SSID, BOX)
    assert extract_ffid(did) == FFID
    with pytest.raises(ValueError, match="no ROI number"):
        roi_number(did)


@pytest.mark.parametrize(
    "bad",
    [
        "no-zoom__N1of1",
        "a__b__N1of1_Q200",
        "x__y__z__w__N1of1_Z200",
        f"{FFID}__draft_0000000000000000",  # zero-area box
        f"{FFID}__draft_0010001000050020",  # inverted box (x2 < x1)
        f"{FFID}__draft_265603C027D50508",  # uppercase hex
        f"{FFID}__roi00000",  # ROI 0 invalid
        f"{FFID}__roi42",  # not 5 digits
    ],
)
def test_malformed_ids_rejected(bad: str) -> None:
    if "__draft_" in bad:
        with pytest.raises(ValueError):
            parse_draft_id(bad)
    elif "__roi" in bad:
        with pytest.raises(ValueError):
            parse_roiid(bad)
    else:
        with pytest.raises(ValueError):
            parse_ffid(bad)


def test_roi_coords_encoding_bounds() -> None:
    assert encode_roi_coords(BOX) == "265603c027d50508"
    for b in (BoundingBox(x1=0, y1=0, x2=1, y2=1), BoundingBox(x1=0, y1=0, x2=0xFFFF, y2=0xFFFF)):
        assert decode_roi_coords(encode_roi_coords(b)) == b
    with pytest.raises(ValueError):
        encode_roi_coords(BoundingBox(x1=0, y1=0, x2=0x10000, y2=1))


# --- Task 2.3 & 2.4: index schemas & mask_geometry ---------------------------


def test_common_columns_on_every_index_schema() -> None:
    common_fields = set(IndexCommon.model_fields)
    expected_common = {
        "site",
        "ssid",
        "ffid",
        "entity_id",
        "roiid",
        "objid",
        "revision_id",
        "parent_revision_id",
        "action",
        "producer_kind",
        "producer_id",
        "recorded_at",
        "model_name",
        "model_sha256",
        "inference_parameter_hash",
        "tool_versions",
        "prefect_flow_run_id",
        "prefect_task_run_id",
        "data_hash",
    }
    assert expected_common <= common_fields
    assert set(INDEX_SCHEMAS) == {"roi_state", "mask_state", "canonical_publication"}
    for schema in INDEX_SCHEMAS.values():
        assert common_fields <= set(schema.model_fields)


def test_version_bump_with_unchanged_options_keeps_parameter_hash() -> None:
    p1 = inf_prov("rev-1", param_hash=SHA_B, tool_versions={"sam2plus": "0.1.0", "sam2": "abc"})
    p2 = inf_prov("rev-2", param_hash=SHA_B, tool_versions={"sam2plus": "0.2.0", "sam2": "abc"})
    assert p1.inference_parameter_hash == p2.inference_parameter_hash
    assert p1.tool_versions_json() != p2.tool_versions_json()


def test_mask_geometry_schema_and_not_a_provenance_kind() -> None:
    assert "mask_geometry" not in {r.value for r in RecordType}
    assert "mask_geometry" not in INDEX_SCHEMAS
    rle = "abc123"
    sha = compute_mask_sha256(FFID, 10, 20, 50, 60, rle)
    row = MaskGeometryRow(
        mask_sha256=sha,
        mask_hash=sha[:8],
        site=SITE,
        ssid=SSID,
        ffid=FFID,
        x1=10,
        y1=20,
        x2=50,
        y2=60,
        area_px=120,
        encoding=MASK_GEOMETRY_ENCODING,
        rle=rle,
    )
    assert row.mask_sha256 == sha

    with pytest.raises(ValidationError, match="mask_sha256 mismatch"):
        MaskGeometryRow(
            mask_sha256="0" * 64,
            mask_hash="0" * 8,
            site=SITE,
            ssid=SSID,
            ffid=FFID,
            x1=10,
            y1=20,
            x2=50,
            y2=60,
            area_px=120,
            encoding=MASK_GEOMETRY_ENCODING,
            rle=rle,
        )


# --- Task 2.5: dedup and current-state resolution ----------------------------


def _roi_row(
    eid: str,
    mark: int,
    rev: str,
    *,
    kind: str = "inference",
    action: str = "inferred",
    roi_class: str = "tooth",
    written_at: datetime | None = None,
) -> dict:
    row = {
        "site": SITE,
        "ssid": SSID,
        "ffid": FFID,
        "entity_id": eid,
        "roiid": None if "__draft_" in eid else eid,
        "objid": None if "__draft_" in eid else OBJID,
        "revision_id": rev,
        "parent_revision_id": None,
        "action": action,
        "producer_kind": kind,
        "producer_id": "p",
        "recorded_at": T0 + timedelta(minutes=mark),
        "model_name": None if kind == "human" else "yolo26s.pt",
        "model_sha256": None if kind == "human" else SHA_A,
        "inference_parameter_hash": None,
        "tool_versions": None,
        "prefect_flow_run_id": None,
        "prefect_task_run_id": None,
        "data_hash": f"hash-{rev}-{roi_class}",
        "roi_mark": mark,
        "roi_class": roi_class,
        "x1": None if action in ("deleted", "retired") else 10,
        "y1": None if action in ("deleted", "retired") else 20,
        "x2": None if action in ("deleted", "retired") else 30,
        "y2": None if action in ("deleted", "retired") else 40,
        "confidence": None if kind == "human" else 0.9,
    }
    if written_at is not None:
        row["written_at"] = written_at
    return row


def test_dedup_collapses_retries_and_keeps_changed_payload() -> None:
    r1 = _roi_row(ROIID, 0, "rev-1", written_at=T0)
    r1_retry = _roi_row(ROIID, 0, "rev-1", written_at=T0 + timedelta(seconds=5))
    r1_changed = _roi_row(ROIID, 0, "rev-1", roi_class="denticle")
    assert len(dedup_index_rows([r1, r1_retry])) == 1
    assert len(dedup_index_rows([r1, r1_changed])) == 2


def test_human_outranks_later_inference_and_retired_deleted_excluded() -> None:
    d_active = draft_id(FFID, BoundingBox(x1=1, y1=1, x2=10, y2=10))
    d_retired = draft_id(FFID, BoundingBox(x1=20, y1=20, x2=30, y2=30))
    roi_del = roi_id(FFID, 99)

    rows = [
        _roi_row(ROIID, 0, "r0"),
        _roi_row(ROIID, 1, "r1", kind="human", action="corrected"),
        _roi_row(ROIID, 2, "r2", kind="inference", action="inferred"),  # later higher mark!
        _roi_row(d_active, 0, "da0"),
        _roi_row(d_retired, 0, "dr0"),
        _roi_row(d_retired, 1, "dr1", kind="human", action="retired"),
        _roi_row(roi_del, 0, "rd0"),
        _roi_row(roi_del, 1, "rd1", kind="human", action="deleted"),
    ]

    cur = current_roi_states(rows)
    assert set(cur) == {ROIID, d_active}
    assert cur[ROIID]["revision_id"] == "r1"
    assert current_roi_state([r for r in rows if r["entity_id"] == roi_del]) is None
    assert current_roi_state([r for r in rows if r["entity_id"] == roi_del], include_inactive=True)["action"] == "deleted"


def test_current_mask_states_per_entity_and_objid_including_drafts() -> None:
    did = draft_id(FFID, BOX)
    obj1 = obj_id(SSID, 42)
    obj2 = obj_id(SSID, 43)

    def mrow(eid: str, oid: str | None, mark: int, rev: str, kind: str = "inference") -> dict:
        return {
            "site": SITE,
            "ssid": SSID,
            "ffid": FFID,
            "entity_id": eid,
            "roiid": None if oid is None else eid,
            "objid": oid,
            "revision_id": rev,
            "parent_revision_id": None,
            "action": None,
            "producer_kind": kind,
            "producer_id": "p",
            "recorded_at": T0 + timedelta(minutes=mark),
            "model_name": None,
            "model_sha256": None,
            "inference_parameter_hash": None,
            "tool_versions": None,
            "prefect_flow_run_id": None,
            "prefect_task_run_id": None,
            "data_hash": f"h-{rev}",
            "roi_mask_mark": mark,
            "roi_revision_id": "r0",
            "roi_mark": 0,
            "mask_sha256": SHA_A,
            "review_status": "verified" if kind == "human" else "inferred",
            "confidence": None,
        }

    rows = [
        mrow(ROIID, obj1, 0, "m1-0"),
        mrow(ROIID, obj1, 1, "m1-1", kind="human"),
        mrow(ROIID, obj1, 2, "m1-2"),
        mrow(ROIID, obj2, 0, "m2-0"),
        mrow(ROIID, obj2, 1, "m2-1"),
        mrow(did, None, 0, "md-0"),
    ]
    cur = current_mask_states(rows)
    assert set(cur) == {(ROIID, obj1), (ROIID, obj2), (did, None)}
    assert cur[(ROIID, obj1)]["revision_id"] == "m1-1"
    assert cur[(ROIID, obj2)]["revision_id"] == "m2-1"
    assert cur[(did, None)]["revision_id"] == "md-0"


def test_current_canonical_publications() -> None:
    base = {
        "site": SITE,
        "ssid": SSID,
        "ffid": FFID,
        "entity_id": ROIID,
        "roiid": ROIID,
        "objid": OBJID,
        "parent_revision_id": None,
        "action": "created",
        "producer_kind": "system",
        "producer_id": "pub",
        "model_name": None,
        "model_sha256": None,
        "inference_parameter_hash": None,
        "tool_versions": None,
        "prefect_flow_run_id": None,
        "prefect_task_run_id": None,
        "roi_mark": 0,
        "roi_mask_mark": None,
        "mask_sha256": None,
        "margin": 0.1,
        "margin_mode": "box_hwavg_fraction",
        "margin_top": 4,
        "margin_right": 4,
        "margin_bottom": 4,
        "margin_left": 4,
        "crop_x1": 0,
        "crop_y1": 0,
        "crop_x2": 100,
        "crop_y2": 100,
    }
    p0 = {**base, "revision_id": "p0", "recorded_at": T0, "data_hash": "h0", "publication_mark": 0}
    p1 = {
        **base,
        "revision_id": "p1",
        "action": "updated",
        "recorded_at": T0 + timedelta(minutes=1),
        "data_hash": "h1",
        "publication_mark": 1,
    }
    cur = current_canonical_publications([p0, p1])
    assert cur[ROIID]["publication_mark"] == 1
