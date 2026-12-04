"""Tests for SQL ORM, separate Alembic migrations, calibration data, object links, and marks (Tasks 3.1-3.3)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from ichthyolith_db.records import (
    FullframeRegistration,
    ModelRegistration,
    ModelTask,
    ObjectLinkCreate,
    ObjectLinkKind,
)
from ichthyolith_db.service.init import _run_improv_migrations
from ichthyolith_db.sql.calibration import seed_calibration_data
from ichthyolith_db.sql.registry import (
    ICHTHYOLITH_ALEMBIC_VERSION_TABLE,
    IchthyolithRegistry,
    MarkRequest,
    RegistrationError,
    configure_sqlite_engine,
    run_ichthyolith_migrations,
)

T0 = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
SITE = "ODP-1260"
SAMPLE = "B_17R_7W_131-132cm"
SSID = f"137__{SITE}__{SAMPLE}__N1of1"
FFID = f"{SSID}_Z200"
SHA_1 = "1" * 64
SHA_2 = "2" * 64


@pytest.fixture
def sql_registry(tmp_path: Path):
    db_url = f"sqlite:///{tmp_path / 'registry.sqlite'}"
    _run_improv_migrations(db_url)
    run_ichthyolith_migrations(db_url)
    engine = create_engine(db_url)
    configure_sqlite_engine(engine)
    sf = sessionmaker(bind=engine)
    with sf.begin() as s:
        seed_calibration_data(s)
    yield IchthyolithRegistry(sf), engine, db_url
    engine.dispose()


def _ff_reg(**overrides) -> FullframeRegistration:
    defaults = dict(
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
        site_parts={"site_type": "ODP", "site_number": "1260"},
        sample_parts={
            "core_hole": "B",
            "core_type": "17R",
            "core_section_half": "7W",
            "core_topbottom_depth": "131-132cm",
        },
    )
    defaults.update(overrides)
    return FullframeRegistration(**defaults)


def test_separate_alembic_version_tables_and_idempotent_upgrade(sql_registry) -> None:
    _reg, engine, db_url = sql_registry
    tables = set(inspect(engine).get_table_names())
    assert "alembic_version" in tables
    assert ICHTHYOLITH_ALEMBIC_VERSION_TABLE in tables

    # Running both upgrades a second time is a no-op and keeps version tables independent.
    _run_improv_migrations(db_url)
    run_ichthyolith_migrations(db_url)

    with engine.connect() as conn:
        improv_ver = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        ich_ver = conn.execute(
            text(f"SELECT version_num FROM {ICHTHYOLITH_ALEMBIC_VERSION_TABLE}")
        ).scalar_one()
    assert improv_ver != ich_ver
    assert ich_ver == "001_initial_ichthyolith"


def test_calibration_data_and_pixel_size_inheritance(sql_registry) -> None:
    reg, engine, _ = sql_registry
    instruments = {i.instrument_id for i in reg.list_instruments()}
    assert {
        "whoi_keyence",
        "yale_keyence",
        "harvard_keyence",
        "yale_hull-lab-imaging",
        "birmingham_keyence",
    } <= instruments

    # Idempotent re-seed
    sf = sessionmaker(bind=engine)
    with sf.begin() as s:
        seed_calibration_data(s)

    # WHOI VHX-7100 Z200 -> 0.52, Z150 -> 0.69, Z300 -> 0.35, Z400 -> 0.26
    whoi_z200 = reg.register_fullframe(_ff_reg())
    assert whoi_z200.imaging_configuration_id == "whoi_keyence__Z200"
    assert whoi_z200.pixel_size_um == pytest.approx(0.52)

    for zoom, expected_px in (("Z150", 0.69), ("Z300", 0.35), ("Z400", 0.26)):
        ff = reg.register_fullframe(
            _ff_reg(ffid=f"{SSID}_{zoom}", zoom=zoom, instrument_id="yale_keyence")
        )
        assert ff.imaging_configuration_id == f"yale_keyence__{zoom}"
        assert ff.pixel_size_um == pytest.approx(expected_px)

    # Harvard Keyence Z200 -> 0.95
    harv = reg.register_fullframe(
        _ff_reg(
            site="TN449-3GC",
            sample="104-106cm",
            nof="N1of1",
            internal_id=None,
            ffid="TN449-3GC__104-106cm__N1of1_Z200",
            zoom="Z200",
            instrument_id="harvard_keyence",
            site_parts=None,
            sample_parts=None,
        )
    )
    assert harv.imaging_configuration_id == "harvard_keyence__Z200"
    assert harv.pixel_size_um == pytest.approx(0.95)

    # Yale Hull Lab X5 nominal 0.95 overridden by per-fullframe XML value 0.942
    hull = reg.register_fullframe(
        _ff_reg(
            ffid=f"{SSID}_X5",
            zoom="X5",
            instrument_id="yale_hull-lab-imaging",
            pixel_size_um=0.942,
        )
    )
    assert hull.imaging_configuration_id == "yale_hull-lab-imaging__X5"
    assert hull.pixel_size_um == pytest.approx(0.942)
    [cfg] = reg.list_imaging_configurations(instrument_id="yale_hull-lab-imaging", zoom="X5")
    assert cfg.pixel_size_um == pytest.approx(0.95)


def test_registration_validation_and_idempotency(sql_registry) -> None:
    reg, _, _ = sql_registry
    # Unknown instrument rejected
    with pytest.raises(RegistrationError, match="instruments table"):
        reg.register_fullframe(_ff_reg(instrument_id="unknown_scope"))

    # Mismatched instrument and imaging_configuration rejected
    with pytest.raises(RegistrationError, match="does not match"):
        reg.register_fullframe(
            _ff_reg(instrument_id="whoi_keyence", imaging_configuration_id="harvard_keyence__Z200")
        )
    with pytest.raises(RegistrationError, match="does not match"):
        reg.register_fullframe(
            _ff_reg(instrument_id="whoi_keyence", imaging_configuration_id="whoi_keyence__Z150")
        )

    # Lineage mismatch rejected
    with pytest.raises(RegistrationError, match="ffid"):
        reg.register_fullframe(_ff_reg(ffid=f"{SSID}_Z150"))

    # Idempotent re-registration + fill missing fact + reject conflict
    r1 = reg.register_fullframe(_ff_reg())
    r2 = reg.register_fullframe(_ff_reg())
    assert r1.ffid == r2.ffid
    r3 = reg.register_fullframe(_ff_reg(heightmap_key="fullframe_heightmaps/x.heightmap.npz"))
    assert r3.heightmap_key == "fullframe_heightmaps/x.heightmap.npz"
    with pytest.raises(RegistrationError, match="different facts"):
        reg.register_fullframe(_ff_reg(width=9999))

    # Filter slide sections by site + core_hole
    sections = reg.list_slide_sections(site=SITE, core_hole="B")
    assert [s.ssid for s in sections] == [SSID]


def test_model_registry_lifecycle(sql_registry) -> None:
    reg, _, _ = sql_registry
    m1 = reg.register_model(
        ModelRegistration(
            name="yolo26s.pt",
            sha256=SHA_1,
            size_bytes=1024,
            s3_key="models/yolo26s.pt",
            task=ModelTask.DETECTOR,
            framework="ultralytics",
        )
    )
    # Retrained file of same name with new sha256 registers as a new row
    m2 = reg.register_model(
        ModelRegistration(
            name="yolo26s.pt",
            sha256=SHA_2,
            size_bytes=2048,
            s3_key="models/yolo26s-v2.pt",
            task=ModelTask.DETECTOR,
            framework="ultralytics",
        )
    )
    assert m1.id != m2.id
    assert len(reg.list_models(task=ModelTask.DETECTOR)) == 2

    # Retiring hides from active list, still resolves by ref/sha256
    retired = reg.retire_model(SHA_1)
    assert retired.retired is True
    assert [m.sha256 for m in reg.list_models(task=ModelTask.DETECTOR)] == [SHA_2]
    assert len(reg.list_models(task=ModelTask.DETECTOR, include_retired=True)) == 2
    assert reg.get_model_by_ref("yolo26s.pt", SHA_1) is not None


def test_object_link_constraints_and_supersession(sql_registry) -> None:
    reg, _, _ = sql_registry
    reg.register_fullframe(_ff_reg())
    roi1 = f"{FFID}__roi01241"
    roi2 = f"{FFID}__roi00290"
    obj290 = f"{SSID}__obj00290"
    obj291 = f"{SSID}__obj00291"
    other_obj = "TN449-3GC__104-106cm__N1of1__obj00290"

    # Object from another ssid rejected
    with pytest.raises(RegistrationError, match="one ssid"):
        reg.create_object_link(
            ObjectLinkCreate(
                roiid=roi1,
                objid=other_obj,
                kind=ObjectLinkKind.REASSIGNED,
                decided_by="alice",
                decided_at=T0,
            )
        )

    # Reassigned ROI can ALSO be canonical (different kind)
    reassigned = reg.create_object_link(
        ObjectLinkCreate(
            link_id="lnk-re-1",
            roiid=roi1,
            objid=obj290,
            kind=ObjectLinkKind.REASSIGNED,
            decided_by="alice",
            decided_at=T0,
        )
    )
    canonical = reg.create_object_link(
        ObjectLinkCreate(
            link_id="lnk-can-1",
            roiid=roi1,
            objid=obj290,
            kind=ObjectLinkKind.CANONICAL,
            decided_by="alice",
            decided_at=T0,
        )
    )
    assert reassigned.link_id == "lnk-re-1" and canonical.link_id == "lnk-can-1"

    # Second current canonical without supersession rejected
    with pytest.raises(RegistrationError):
        reg.create_object_link(
            ObjectLinkCreate(
                link_id="lnk-can-2",
                roiid=roi2,
                objid=obj290,
                kind=ObjectLinkKind.CANONICAL,
                decided_by="bob",
                decided_at=T0,
            )
        )

    # Second current reassigned without supersession rejected
    with pytest.raises(RegistrationError):
        reg.create_object_link(
            ObjectLinkCreate(
                link_id="lnk-re-2",
                roiid=roi1,
                objid=obj291,
                kind=ObjectLinkKind.REASSIGNED,
                decided_by="bob",
                decided_at=T0,
            )
        )

    # Superseding canonical succeeds and retains history
    can2 = reg.create_object_link(
        ObjectLinkCreate(
            link_id="lnk-can-2",
            roiid=roi2,
            objid=obj290,
            kind=ObjectLinkKind.CANONICAL,
            decided_by="bob",
            decided_at=T0,
            supersedes_link_id="lnk-can-1",
        )
    )
    assert can2.supersedes_link_id == "lnk-can-1"
    cur_canon = reg.list_object_links(objid=obj290, kind=ObjectLinkKind.CANONICAL, current_only=True)
    all_canon = reg.list_object_links(objid=obj290, kind=ObjectLinkKind.CANONICAL, current_only=False)
    assert [l.link_id for l in cur_canon] == ["lnk-can-2"]
    assert len(all_canon) == 2


def test_mark_allocation_idempotency_scoping_and_concurrency(sql_registry) -> None:
    reg, _, _ = sql_registry
    roi1 = f"{FFID}__roi00001"
    draft1 = f"{FFID}__draft_000a000a00140014"
    obj1 = f"{SSID}__obj00001"
    obj2 = f"{SSID}__obj00002"

    # Retry returns the exact first mark
    m1 = reg.allocate_marks([MarkRequest("rev-1", roi1, "", "roi_mark")])
    m1_retry = reg.allocate_marks([MarkRequest("rev-1", roi1, "", "roi_mark")])
    assert m1 == {"rev-1": 0} and m1_retry == {"rev-1": 0}

    # Draft masks (obj_key="") and multi-object masks get independent sequences
    masks = reg.allocate_marks(
        [
            MarkRequest("m-d0", draft1, "", "roi_mask_mark"),
            MarkRequest("m-o1-0", roi1, obj1, "roi_mask_mark"),
            MarkRequest("m-o2-0", roi1, obj2, "roi_mask_mark"),
            MarkRequest("m-o1-1", roi1, obj1, "roi_mask_mark"),
            MarkRequest("p-0", roi1, "", "publication_mark"),
        ]
    )
    assert masks == {"m-d0": 0, "m-o1-0": 0, "m-o2-0": 0, "m-o1-1": 1, "p-0": 0}

    # Concurrent allocations on SQLite for one scope get distinct marks
    def worker(i: int) -> int:
        res = reg.allocate_marks([MarkRequest(f"conc-{i}", roi1, "", "roi_mark")])
        return res[f"conc-{i}"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        marks = list(pool.map(worker, range(16)))
    assert sorted(marks) == list(range(1, 17))
