"""In-process API, plugin partitioning, init, geometry, read routes, CLI, and direct Parquet reader tests (Tasks 4.1-4.7)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from amplify_db_utils import DuckDBParquetConfig
from fastapi.testclient import TestClient
from improv.config import ImprovConfig
from improv.store.tables import service_tables

from ichthyolith_db.cli import main as cli_main
from ichthyolith_db.ids import BoundingBox, draft_id, obj_id, roi_id
from ichthyolith_db.index import MaskGeometryRow, compute_mask_sha256
from ichthyolith_db.reader import ParquetCatalogueReader
from ichthyolith_db.records import (
    CanonicalPublication,
    CatalogueAction,
    CatalogueIdentity,
    DraftIdentity,
    FullframeRegistration,
    MarginMode,
    MaskStateRecord,
    ModelRef,
    ModelRegistration,
    ModelTask,
    ObjectLinkCreate,
    ObjectLinkKind,
    ProcessingProvenance,
    ProducerKind,
    PublicationAction,
    PublishedFile,
    RecordType,
    ResolvedMargin,
    RoiClass,
    RoiStateRecord,
    RoiStateRef,
)
from ichthyolith_db.service.app import create_ichthyolith_app
from ichthyolith_db.service.init import init_catalogue
from ichthyolith_db.service.plugins import ICHTHYOLITH_PLUGINS, IchthyolithImageIdParser

TOKEN = "test-secret-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
T0 = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
SITE = "ODP-1260"
SAMPLE = "B_17R_7W_131-132cm"
SSID = f"137__{SITE}__{SAMPLE}__N1of1"
FFID = f"{SSID}_Z200"
FFID_HARV = "TN449-3GC__104-106cm__N1of1_Z200"
BOX = BoundingBox(x1=100, y1=60, x2=200, y2=120)
SHA_M = "a" * 64
SHA_P = "b" * 64


def _make_config(tmp_path: Path, *, token: str | None = TOKEN) -> ImprovConfig:
    return ImprovConfig(
        db_config=DuckDBParquetConfig(root=str(tmp_path / "parquet")),
        database_url=f"sqlite:///{tmp_path / 'improv.sqlite'}",
        parsers=[IchthyolithImageIdParser()],
        plugins=list(ICHTHYOLITH_PLUGINS),
        api_token=token,
    )


@pytest.fixture
def provisioned_app(tmp_path: Path):
    cfg = _make_config(tmp_path)
    init_catalogue(cfg)
    app = create_ichthyolith_app(cfg)
    with TestClient(app) as client:
        yield client, tmp_path, cfg


def _register_default_ff(client: TestClient) -> None:
    resp = client.post(
        "/ichthyolith/fullframes",
        headers=AUTH,
        json=FullframeRegistration(
            site=SITE,
            sample=SAMPLE,
            nof="N1of1",
            internal_id="137",
            ffid=FFID,
            zoom="Z200",
            instrument_id="whoi_keyence",
            acquired_at=T0,
            width=4691,
            height=3520,
            ff_key=f"fullframe_fullres/{SITE}/{FFID}.png",
        ).model_dump(mode="json"),
    )
    assert resp.status_code == 200, resp.text


def _register_default_model(client: TestClient) -> ModelRef:
    resp = client.post(
        "/ichthyolith/models",
        headers=AUTH,
        json=ModelRegistration(
            name="yolo26s.pt",
            sha256=SHA_M,
            size_bytes=512,
            s3_key="models/yolo26s.pt",
            task=ModelTask.DETECTOR,
            framework="ultralytics",
        ).model_dump(mode="json"),
    )
    assert resp.status_code == 200, resp.text
    return ModelRef(name="yolo26s.pt", sha256=SHA_M)


def _geom(ffid: str = FFID, site: str = SITE, ssid: str = SSID, rle: str = "rle-1") -> MaskGeometryRow:
    sha = compute_mask_sha256(ffid, 105, 65, 195, 115, rle)
    return MaskGeometryRow(
        mask_sha256=sha,
        mask_hash=sha[:8],
        site=site,
        ssid=ssid,
        ffid=ffid,
        x1=105,
        y1=65,
        x2=195,
        y2=115,
        area_px=1200,
        rle=rle,
    )


# --- Task 4.1 & 4.2: plugins, partitioning, init, startup fail-fast ----------


def test_service_tables_lists_three_index_tables() -> None:
    names = [t.name for t in service_tables(list(ICHTHYOLITH_PLUGINS))]
    assert names == ["images", "provenance", "roi_state", "mask_state", "canonical_publication"]


def test_init_idempotent_and_startup_fails_without_init(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    # Startup before init must fail naming the missing table / init command
    app_uninit = create_ichthyolith_app(cfg)
    with pytest.raises(RuntimeError, match="missing|init|sync"):
        with TestClient(app_uninit):
            pass

    # Running init twice succeeds both times
    s1 = init_catalogue(cfg)
    s2 = init_catalogue(cfg)
    assert "mask_geometry" in s1["columnar_tables"]
    assert s1["columnar_tables"] == s2["columnar_tables"]

    # Refuses to start with no API token
    with pytest.raises(RuntimeError, match="IMPROV_API_TOKEN"):
        create_ichthyolith_app(_make_config(tmp_path, token=None))


def test_init_never_creates_vast_schema(tmp_path: Path) -> None:
    from amplify_db_utils.vastdb_store import VastDBConfig

    cfg = ImprovConfig(
        db_config=VastDBConfig(
            endpoint="http://vast.local",
            access_key="k",
            secret_key="s",
            bucket="paleofishes-db",
            schema="nonexistent-schema",
            add_written_at=True,
        ),
        database_url=f"sqlite:///{tmp_path / 'vast_check.sqlite'}",
        parsers=[IchthyolithImageIdParser()],
        plugins=list(ICHTHYOLITH_PLUGINS),
        api_token=TOKEN,
    )

    fake_schema = MagicMock()
    fake_schema.name = "ichthyolith-improv-dev"
    fake_bucket = MagicMock()
    fake_bucket.schemas.return_value = [fake_schema]
    fake_tx = MagicMock()
    fake_tx.__enter__.return_value = fake_tx
    fake_tx.bucket.return_value = fake_bucket
    fake_session = MagicMock()
    fake_session.transaction.return_value = fake_tx

    with patch("vastdb.connect", return_value=fake_session):
        with pytest.raises(RuntimeError, match=r"nonexistent-schema.*vast-schema\.py create"):
            init_catalogue(cfg)
    fake_bucket.create_schema.assert_not_called()


def test_two_instruments_land_in_distinct_partitions(provisioned_app) -> None:
    client, tmp_path, _ = provisioned_app
    _register_default_ff(client)
    model_ref = _register_default_model(client)
    # Register a Harvard fullframe too
    resp = client.post(
        "/ichthyolith/fullframes",
        headers=AUTH,
        json=FullframeRegistration(
            site="TN449-3GC",
            sample="104-106cm",
            nof="N1of1",
            internal_id=None,
            ffid=FFID_HARV,
            zoom="Z200",
            instrument_id="harvard_keyence",
            acquired_at=T0,
            width=1600,
            height=1200,
            ff_key=f"fullframe_fullres/TN449-3GC/{FFID_HARV}.png",
        ).model_dump(mode="json"),
    )
    assert resp.status_code == 200

    # Write a batch containing BOTH instruments in one request
    rec_whoi = RoiStateRecord(
        identity=CatalogueIdentity(
            site=SITE, ssid=SSID, ffid=FFID, roiid=roi_id(FFID, 1), objid=obj_id(SSID, 1)
        ),
        action=CatalogueAction.INFERRED,
        roi_class=RoiClass.TOOTH,
        bbox=BOX,
        confidence=0.9,
        provenance=ProcessingProvenance(
            producer_kind=ProducerKind.INFERENCE,
            producer_id="sati",
            revision_id="rev-whoi-1",
            recorded_at=T0,
            model_ref=model_ref,
        ),
    )
    rec_harv = RoiStateRecord(
        identity=CatalogueIdentity(
            site="TN449-3GC",
            ssid="TN449-3GC__104-106cm__N1of1",
            ffid=FFID_HARV,
            roiid=roi_id(FFID_HARV, 1),
            objid=obj_id("TN449-3GC__104-106cm__N1of1", 1),
        ),
        action=CatalogueAction.INFERRED,
        roi_class=RoiClass.DENTICLE,
        bbox=BOX,
        confidence=0.8,
        provenance=ProcessingProvenance(
            producer_kind=ProducerKind.INFERENCE,
            producer_id="sati",
            revision_id="rev-harv-1",
            recorded_at=T0,
            model_ref=model_ref,
        ),
    )
    w = client.post(
        "/ichthyolith/records/roi_state",
        headers=AUTH,
        json={"records": [rec_whoi.model_dump(mode="json"), rec_harv.model_dump(mode="json")]},
    )
    assert w.status_code == 200, w.text

    prov_root = tmp_path / "parquet" / "provenance"
    assert list((prov_root / "instrument=whoi_keyence" / "year=2026" / "month=12").glob("*.parquet"))
    assert list((prov_root / "instrument=harvard_keyence" / "year=2026" / "month=12").glob("*.parquet"))


# --- Task 4.3 & 4.4: auth, validation, geometry, masks, publications ---------


def test_auth_and_validation_reject_before_storing(provisioned_app) -> None:
    client, _, _ = provisioned_app
    _register_default_ff(client)

    # 401 without token on write & read routes
    assert client.get("/ichthyolith/instruments").status_code == 401
    assert client.post("/ichthyolith/records/roi_state", json={"records": []}).status_code == 401
    # Healthz stays open
    assert client.get("/healthz").status_code == 200

    # Invalid payload -> 422, nothing stored (even if another item in batch was valid)
    good = RoiStateRecord(
        identity=CatalogueIdentity(
            site=SITE, ssid=SSID, ffid=FFID, roiid=roi_id(FFID, 1), objid=obj_id(SSID, 1)
        ),
        action=CatalogueAction.CREATED,
        roi_class=RoiClass.TOOTH,
        bbox=BOX,
        provenance=ProcessingProvenance(
            producer_kind=ProducerKind.HUMAN, producer_id="alice", revision_id="good-1", recorded_at=T0
        ),
    ).model_dump(mode="json")
    bad = {**good, "bbox": None}  # active ROI missing bbox
    r = client.post("/ichthyolith/records/roi_state", headers=AUTH, json={"records": [good, bad]})
    assert r.status_code == 422
    assert client.get("/ichthyolith/roi-states/current", headers=AUTH, params={"ffid": FFID}).json() == []

    # Unregistered ffid rejected
    unreg_ff = f"{SSID}_Z150"
    unreg = RoiStateRecord(
        identity=CatalogueIdentity(
            site=SITE,
            ssid=SSID,
            ffid=unreg_ff,
            roiid=roi_id(unreg_ff, 1),
            objid=obj_id(SSID, 1),
        ),
        action=CatalogueAction.CREATED,
        roi_class=RoiClass.TOOTH,
        bbox=BOX,
        provenance=ProcessingProvenance(
            producer_kind=ProducerKind.HUMAN, producer_id="alice", revision_id="u-1", recorded_at=T0
        ),
    )
    r_unreg = client.post(
        "/ichthyolith/records/roi_state",
        headers=AUTH,
        json={"records": [unreg.model_dump(mode="json")]},
    )
    assert r_unreg.status_code == 422
    assert "not registered" in r_unreg.text

    # Unknown model_ref rejected
    unknown_model = RoiStateRecord(
        identity=CatalogueIdentity(
            site=SITE, ssid=SSID, ffid=FFID, roiid=roi_id(FFID, 1), objid=obj_id(SSID, 1)
        ),
        action=CatalogueAction.INFERRED,
        roi_class=RoiClass.TOOTH,
        bbox=BOX,
        confidence=0.9,
        provenance=ProcessingProvenance(
            producer_kind=ProducerKind.INFERENCE,
            producer_id="sati",
            revision_id="um-1",
            recorded_at=T0,
            model_ref=ModelRef(name="unknown.pt", sha256="f" * 64),
        ),
    )
    r_um = client.post(
        "/ichthyolith/records/roi_state",
        headers=AUTH,
        json={"records": [unknown_model.model_dump(mode="json")]},
    )
    assert r_um.status_code == 422
    assert "not registered" in r_um.text


def test_geometry_mask_state_and_publication_routes(provisioned_app) -> None:
    client, _, _ = provisioned_app
    _register_default_ff(client)
    model_ref = _register_default_model(client)

    ident = CatalogueIdentity(
        site=SITE, ssid=SSID, ffid=FFID, roiid=roi_id(FFID, 4), objid=obj_id(SSID, 4)
    )
    # Write ROI state first
    roi_rec = RoiStateRecord(
        identity=ident,
        action=CatalogueAction.CREATED,
        roi_class=RoiClass.TOOTH,
        bbox=BOX,
        provenance=ProcessingProvenance(
            producer_kind=ProducerKind.HUMAN, producer_id="alice", revision_id="roi-4-0", recorded_at=T0
        ),
    )
    w_roi = client.post(
        "/ichthyolith/records/roi_state", headers=AUTH, json={"records": [roi_rec.model_dump(mode="json")]}
    )
    assert w_roi.status_code == 200
    assert w_roi.json()["written"][0]["mark"] == 0

    # Retry same revision_id keeps mark 0
    w_roi_retry = client.post(
        "/ichthyolith/records/roi_state", headers=AUTH, json={"records": [roi_rec.model_dump(mode="json")]}
    )
    assert w_roi_retry.status_code == 200
    assert w_roi_retry.json()["written"][0]["mark"] == 0

    geom = _geom()
    # Mask state before geometry is rejected
    ref = RoiStateRef(identity=ident, roi_revision_id="roi-4-0", roi_mark=0, bbox=BOX)
    ms_inf = MaskStateRecord(
        roi=ref,
        mask_sha256=geom.mask_sha256,
        provenance=ProcessingProvenance(
            producer_kind=ProducerKind.INFERENCE,
            producer_id="sam2plus",
            revision_id="ms-4-0",
            recorded_at=T0,
            model_ref=model_ref,
        ),
    )
    r_before = client.post(
        "/ichthyolith/records/mask_state",
        headers=AUTH,
        json={"records": [ms_inf.model_dump(mode="json")]},
    )
    assert r_before.status_code == 422

    # Checksum mismatch on geometry -> 422
    bad_geom = {**geom.model_dump(mode="json"), "mask_sha256": "0" * 64, "mask_hash": "0" * 8}
    assert client.post("/ichthyolith/geometry", headers=AUTH, json={"items": [bad_geom]}).status_code == 422

    # Unknown geometry read -> 404
    assert client.get(f"/ichthyolith/geometry/{geom.mask_sha256}", headers=AUTH).status_code == 404

    # Write geometry, then identical rewrite is a no-op
    g1 = client.post("/ichthyolith/geometry", headers=AUTH, json={"items": [geom.model_dump(mode="json")]})
    assert g1.status_code == 200 and g1.json() == {"written": 1, "skipped": 0}
    g2 = client.post("/ichthyolith/geometry", headers=AUTH, json={"items": [geom.model_dump(mode="json")]})
    assert g2.status_code == 200 and g2.json() == {"written": 0, "skipped": 1}

    # Conflicting content for an already-stored key -> 409 (simulate stored corruption/collision)
    conflict = {**geom.model_dump(mode="json"), "area_px": 9999}
    assert client.post("/ichthyolith/geometry", headers=AUTH, json={"items": [conflict]}).status_code == 409

    # Now write 3 mask_state rows referencing the same geometry (inferred, verified, later inferred)
    ms_ver = MaskStateRecord(
        roi=ref,
        mask_sha256=geom.mask_sha256,
        parent_mask_revision_id="ms-4-0",
        provenance=ProcessingProvenance(
            producer_kind=ProducerKind.HUMAN,
            producer_id="alice",
            revision_id="ms-4-1",
            recorded_at=T0 + timedelta(minutes=1),
            parent_revision_id="ms-4-0",
        ),
    )
    ms_inf2 = MaskStateRecord(
        roi=ref,
        mask_sha256=geom.mask_sha256,
        provenance=ProcessingProvenance(
            producer_kind=ProducerKind.INFERENCE,
            producer_id="sam2plus",
            revision_id="ms-4-2",
            recorded_at=T0 + timedelta(minutes=2),
            model_ref=model_ref,
        ),
    )
    w_ms = client.post(
        "/ichthyolith/records/mask_state",
        headers=AUTH,
        json={
            "records": [
                ms_inf.model_dump(mode="json"),
                ms_ver.model_dump(mode="json"),
                ms_inf2.model_dump(mode="json"),
            ]
        },
    )
    assert w_ms.status_code == 200, w_ms.text
    assert [w["mark"] for w in w_ms.json()["written"]] == [0, 1, 2]

    # Geometry stored once, mask_state rows carry only mask_sha256 (no rle)
    ms_rows = client.get(f"/ichthyolith/mask-states/{ident.roiid}", headers=AUTH).json()
    assert len(ms_rows) == 3
    assert all("rle" not in r for r in ms_rows)
    cur_ms = client.get(
        f"/ichthyolith/mask-states/{ident.roiid}", headers=AUTH, params={"current_only": True}
    ).json()
    assert len(cur_ms) == 1 and cur_ms[0]["roi_mask_mark"] == 1 and cur_ms[0]["review_status"] == "verified"

    # Canonical publication with mask_hwavg_fraction rejects unverified mark 0, accepts verified mark 1
    pub_base = dict(
        identity=ident,
        action=PublicationAction.CREATED,
        roi_mark=0,
        mask_sha256=geom.mask_sha256,
        margin=0.1,
        margin_mode=MarginMode.MASK_HWAVG_FRACTION,
        resolved_margin=ResolvedMargin(top=3, right=3, bottom=3, left=3),
        crop_box=BoundingBox(x1=102, y1=62, x2=198, y2=118),
        files={"chip": PublishedFile(key="roi_chips/s/ss/r.chip.png", sha256=SHA_P)},
        provenance=ProcessingProvenance(
            producer_kind=ProducerKind.SYSTEM, producer_id="pub", revision_id="pub-bad", recorded_at=T0
        ),
    )
    r_pub_bad = client.post(
        "/ichthyolith/records/canonical_publication",
        headers=AUTH,
        json={"records": [CanonicalPublication(roi_mask_mark=0, **pub_base).model_dump(mode="json")]},
    )
    assert r_pub_bad.status_code == 422

    pub_ok = CanonicalPublication(
        roi_mask_mark=1,
        **{
            **pub_base,
            "provenance": ProcessingProvenance(
                producer_kind=ProducerKind.SYSTEM,
                producer_id="pub",
                revision_id="pub-ok",
                recorded_at=T0,
            ),
        },
    )
    r_pub_ok = client.post(
        "/ichthyolith/records/canonical_publication",
        headers=AUTH,
        json={"records": [pub_ok.model_dump(mode="json")]},
    )
    assert r_pub_ok.status_code == 200
    assert r_pub_ok.json()["written"][0]["mark"] == 0

    # Unindexed kind (mask_features) stored as envelope and retrievable via provenance
    feat = {
        "identity": ident.model_dump(mode="json"),
        "mask_sha256": geom.mask_sha256,
        "features": {"area": 1200, "eccentricity": 0.42},
        "provenance": ProcessingProvenance(
            producer_kind=ProducerKind.SYSTEM,
            producer_id="feat-v1",
            revision_id="feat-1",
            recorded_at=T0,
        ).model_dump(mode="json"),
    }
    w_feat = client.post(
        "/ichthyolith/records/mask_features", headers=AUTH, json={"records": [feat]}
    )
    assert w_feat.status_code == 200
    assert w_feat.json()["written"][0]["mark"] is None
    envs = client.get(
        f"/ichthyolith/provenance/{ident.roiid}", headers=AUTH, params={"kind": "mask_features"}
    ).json()
    assert len(envs) == 1 and envs[0]["data"]["features"]["area"] == 1200


# --- Task 4.6 & 4.7: object_link query resolution, numbering, Parquet reader --


def test_objid_query_resolves_object_link_and_direct_reader_matches(provisioned_app) -> None:
    client, tmp_path, _ = provisioned_app
    _register_default_ff(client)

    # Write ROIs 3, 17, 290, 1241, and token 1178 (then deleted) + a draft
    def write_roi(n: int | None, rev: str, action: CatalogueAction = CatalogueAction.CREATED, box=BOX):
        if n is None:
            ident = DraftIdentity(site=SITE, ssid=SSID, ffid=FFID, draft_id=draft_id(FFID, BOX))
        else:
            ident = CatalogueIdentity(
                site=SITE, ssid=SSID, ffid=FFID, roiid=roi_id(FFID, n), objid=obj_id(SSID, n)
            )
        rec = RoiStateRecord(
            identity=ident,
            action=action,
            roi_class=RoiClass.TOOTH,
            bbox=box,
            provenance=ProcessingProvenance(
                producer_kind=ProducerKind.HUMAN, producer_id="alice", revision_id=rev, recorded_at=T0
            ),
        )
        r = client.post(
            "/ichthyolith/records/roi_state", headers=AUTH, json={"records": [rec.model_dump(mode="json")]}
        )
        assert r.status_code == 200, r.text

    for n in (3, 17, 290, 1241, 1178):
        write_roi(n, f"r-{n}-0")
    write_roi(1178, "r-1178-del", action=CatalogueAction.DELETED, box=None)
    write_roi(None, "r-draft-0")

    # Reassign roi01241 -> obj00290 via object_link
    r_link = client.post(
        "/ichthyolith/object-links",
        headers=AUTH,
        json=ObjectLinkCreate(
            link_id="lnk-1",
            roiid=roi_id(FFID, 1241),
            objid=obj_id(SSID, 290),
            kind=ObjectLinkKind.REASSIGNED,
            decided_by="alice",
            decided_at=T0,
        ).model_dump(mode="json"),
    )
    assert r_link.status_code == 200, r_link.text

    # Querying index by obj00290 returns BOTH roi00290 and reassigned roi01241
    by_obj = client.get(
        "/ichthyolith/index/roi_state", headers=AUTH, params={"objid": obj_id(SSID, 290)}
    ).json()
    assert {r["entity_id"] for r in by_obj} == {roi_id(FFID, 290), roi_id(FFID, 1241)}

    # Querying by obj01241 excludes roi01241 because it was reassigned away!
    by_old = client.get(
        "/ichthyolith/index/roi_state", headers=AUTH, params={"objid": obj_id(SSID, 1241)}
    ).json()
    assert by_old == []

    # Numbering history includes deleted token 1178; current_roi_states excludes 1178 and includes active draft
    hist = client.get(f"/ichthyolith/numbering-history/{SSID}", headers=AUTH).json()
    assert hist["roi_numbers"] == [3, 17, 290, 1178, 1241]
    cur_http = client.get(
        "/ichthyolith/roi-states/current", headers=AUTH, params={"ffid": FFID}
    ).json()
    assert roi_id(FFID, 1178) not in {r["entity_id"] for r in cur_http}
    assert draft_id(FFID, BOX) in {r["entity_id"] for r in cur_http}

    # Direct read-only Parquet reader matches HTTP read routes
    reader = ParquetCatalogueReader(tmp_path / "parquet")
    cur_direct = reader.current_roi_states(FFID)
    assert set(cur_direct) == {r["entity_id"] for r in cur_http}
    assert reader.numbering_history(SSID).roi_numbers == hist["roi_numbers"]


def test_cli_model_commands(provisioned_app, tmp_path: Path, monkeypatch, capsys) -> None:
    client, _, _ = provisioned_app
    model_file = tmp_path / "seg.pt"
    model_file.write_bytes(b"fake-model-weights")

    # Patch IchthyolithImprovClient to wrap our in-process TestClient
    from ichthyolith_db.client import IchthyolithImprovClient

    client.headers.update(AUTH)

    def _patched_client(*args, **kwargs):
        return IchthyolithImprovClient(_client=client)

    monkeypatch.setattr("ichthyolith_db.cli.IchthyolithImprovClient", _patched_client)
    with pytest.raises(SystemExit) as exc:
        cli_main(
            [
                "model",
                "register",
                "--file",
                str(model_file),
                "--s3-key",
                "models/seg.pt",
                "--task",
                "segmenter",
                "--framework",
                "sam2",
            ]
        )
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert '"name": "seg.pt"' in out

    import json

    sha = json.loads(out)["sha256"]
    with pytest.raises(SystemExit) as exc2:
        cli_main(["model", "retire", sha])
    assert exc2.value.code == 0
    assert '"retired": true' in capsys.readouterr().out

    with pytest.raises(SystemExit) as exc3:
        cli_main(["model", "list"])
    assert exc3.value.code == 0
    assert json.loads(capsys.readouterr().out) == []
