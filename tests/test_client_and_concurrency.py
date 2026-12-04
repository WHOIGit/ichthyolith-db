"""Client, retry, concurrency, footprint, and idempotent fixture seeding tests (Tasks 4.5, 5.1-5.3, 7.1)."""

from __future__ import annotations

import multiprocessing
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from amplify_db_utils import DuckDBParquetConfig
from fastapi.testclient import TestClient
from improv.config import ImprovConfig

from ichthyolith_db.client import CatalogueClientError, IchthyolithImprovClient
from ichthyolith_db.ids import BoundingBox, draft_id, obj_id, parse_ffid, roi_id
from ichthyolith_db.index import MaskGeometryRow, compute_mask_sha256
from ichthyolith_db.reader import ParquetCatalogueReader
from ichthyolith_db.records import (
    CatalogueAction,
    CatalogueIdentity,
    FullframeRegistration,
    ModelRef,
    ModelRegistration,
    ModelTask,
    ProcessingProvenance,
    ProducerKind,
    RecordType,
    RoiClass,
    RoiStateRecord,
)
from ichthyolith_db.service.app import create_ichthyolith_app
from ichthyolith_db.service.init import init_catalogue
from ichthyolith_db.service.plugins import ICHTHYOLITH_PLUGINS, IchthyolithImageIdParser

TOKEN = "client-test-token"
T0 = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
SITE = "ODP-1260"
SAMPLE = "B_17R_7W_131-132cm"
SSID = f"137__{SITE}__{SAMPLE}__N1of1"
FFID = f"{SSID}_Z200"
BOX = BoundingBox(x1=100, y1=60, x2=200, y2=120)
SHA_M = "c" * 64


def _make_config(tmp_path: Path) -> ImprovConfig:
    return ImprovConfig(
        db_config=DuckDBParquetConfig(root=str(tmp_path / "parquet")),
        database_url=f"sqlite:///{tmp_path / 'improv.sqlite'}",
        parsers=[IchthyolithImageIdParser()],
        plugins=list(ICHTHYOLITH_PLUGINS),
        api_token=TOKEN,
    )


@pytest.fixture
def inprocess_client(tmp_path: Path):
    cfg = _make_config(tmp_path)
    init_catalogue(cfg)
    app = create_ichthyolith_app(cfg)
    with TestClient(app, headers={"Authorization": f"Bearer {TOKEN}"}) as tc:
        client = IchthyolithImprovClient(_client=tc, retry_backoff_s=0.0)
        yield client, tc, tmp_path


# --- Task 5.1: client configuration & typed round-trip -----------------------


def test_client_env_configuration_and_missing_vars(monkeypatch) -> None:
    monkeypatch.delenv("ICHTHYOLITH_DB_URL", raising=False)
    monkeypatch.delenv("ICHTHYOLITH_DB_TOKEN", raising=False)
    with pytest.raises(ValueError, match="ICHTHYOLITH_DB_URL"):
        IchthyolithImprovClient()

    monkeypatch.setenv("ICHTHYOLITH_DB_URL", "http://127.0.0.1:8000")
    with pytest.raises(ValueError, match="ICHTHYOLITH_DB_TOKEN"):
        IchthyolithImprovClient()

    monkeypatch.setenv("ICHTHYOLITH_DB_TOKEN", "abc")
    with IchthyolithImprovClient() as c:
        assert str(c._client.base_url).rstrip("/") == "http://127.0.0.1:8000"


def test_client_typed_reads_and_writes(inprocess_client) -> None:
    client, _, _ = inprocess_client
    assert client.get_fullframe(FFID) is None
    assert client.current_roi_state(roi_id(FFID, 1)) is None
    assert client.get_geometry("0" * 64) is None

    ff = client.register_fullframe(
        FullframeRegistration(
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
        )
    )
    assert ff.pixel_size_um == pytest.approx(0.52)
    assert client.get_fullframe(FFID) == ff

    ident = CatalogueIdentity(
        site=SITE, ssid=SSID, ffid=FFID, roiid=roi_id(FFID, 1), objid=obj_id(SSID, 1)
    )
    rec = RoiStateRecord(
        identity=ident,
        action=CatalogueAction.CREATED,
        roi_class=RoiClass.TOOTH,
        bbox=BOX,
        provenance=ProcessingProvenance(
            producer_kind=ProducerKind.HUMAN, producer_id="alice", revision_id="rev-1", recorded_at=T0
        ),
    )
    alloc = client.write_roi_state(rec)
    assert alloc.mark == 0
    cur = client.current_roi_state(ident.roiid)
    assert cur is not None and cur.roi_mark == 0 and cur.x2 == 200
    assert client.has_human_state(FFID) is True


# --- Task 5.2: bounded retries resending identical bytes, no retry on 4xx ----


def test_client_retries_timeout_after_write_and_does_not_retry_4xx(inprocess_client) -> None:
    client, tc, _ = inprocess_client
    client.register_fullframe(
        FullframeRegistration(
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
        )
    )

    ident = CatalogueIdentity(
        site=SITE, ssid=SSID, ffid=FFID, roiid=roi_id(FFID, 7), objid=obj_id(SSID, 7)
    )
    rec = RoiStateRecord(
        identity=ident,
        action=CatalogueAction.CREATED,
        roi_class=RoiClass.TOOTH,
        bbox=BOX,
        provenance=ProcessingProvenance(
            producer_kind=ProducerKind.HUMAN,
            producer_id="alice",
            revision_id="rev-timeout-7",
            recorded_at=T0,
        ),
    )

    seen_bodies: list[bytes] = []
    real_request = tc.request
    calls = {"n": 0}

    def flaky_request(method, url, **kwargs):
        if method == "POST" and url == "/ichthyolith/records/roi_state":
            seen_bodies.append(kwargs["content"])
            calls["n"] += 1
            resp = real_request(method, url, **kwargs)
            if calls["n"] == 1:
                # Write actually succeeded on the server, then response timed out!
                assert resp.status_code == 200
                raise httpx.ReadTimeout("simulated post-write timeout")
            return resp
        return real_request(method, url, **kwargs)

    tc.request = flaky_request  # type: ignore[method-assign]
    alloc = client.write_roi_state(rec)
    assert calls["n"] == 2
    assert seen_bodies[0] == seen_bodies[1]  # byte-identical resend
    assert alloc.mark == 0
    rows = client.roi_states(ident.roiid)
    assert len(rows) == 1 and rows[0].roi_mark == 0

    # 4xx must NOT be retried
    tc.request = real_request  # type: ignore[method-assign]
    bad_calls = {"n": 0}

    def counting_request(method, url, **kwargs):
        bad_calls["n"] += 1
        return real_request(method, url, **kwargs)

    tc.request = counting_request  # type: ignore[method-assign]
    bad_ident = CatalogueIdentity(
        site=SITE,
        ssid=SSID,
        ffid=f"{SSID}_Z150",
        roiid=roi_id(f"{SSID}_Z150", 1),
        objid=obj_id(SSID, 1),
    )
    bad_rec = RoiStateRecord(
        identity=bad_ident,
        action=CatalogueAction.CREATED,
        roi_class=RoiClass.TOOTH,
        bbox=BOX,
        provenance=ProcessingProvenance(
            producer_kind=ProducerKind.HUMAN,
            producer_id="alice",
            revision_id="rev-4xx",
            recorded_at=T0,
        ),
    )
    with pytest.raises(CatalogueClientError, match="not registered"):
        client.write_roi_state(bad_rec)
    assert bad_calls["n"] == 1


# --- Task 4.5: concurrent-write test (threads + two client processes) --------


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _client_process_worker(base_url: str, token: str, worker_idx: int, count: int) -> list[int]:
    marks: list[int] = []
    with IchthyolithImprovClient(base_url=base_url, token=token) as client:
        for i in range(count):
            roi_n = 1 + (i % 4)
            ident = CatalogueIdentity(
                site=SITE,
                ssid=SSID,
                ffid=FFID,
                roiid=roi_id(FFID, roi_n),
                objid=obj_id(SSID, roi_n),
            )
            rec = RoiStateRecord(
                identity=ident,
                action=CatalogueAction.CREATED,
                roi_class=RoiClass.TOOTH,
                bbox=BoundingBox(x1=10 + i, y1=10, x2=50 + i, y2=50),
                provenance=ProcessingProvenance(
                    producer_kind=ProducerKind.HUMAN,
                    producer_id=f"proc-{worker_idx}",
                    revision_id=f"proc-{worker_idx}-rev-{i}",
                    recorded_at=T0 + timedelta(seconds=worker_idx * 100 + i),
                ),
            )
            alloc = client.write_roi_state(rec)
            marks.append(alloc.mark)

            rle = f"rle-proc-{worker_idx}-{i}"
            sha = compute_mask_sha256(FFID, 10, 10, 30, 30, rle)
            client.put_geometry(
                MaskGeometryRow(
                    mask_sha256=sha,
                    mask_hash=sha[:8],
                    site=SITE,
                    ssid=SSID,
                    ffid=FFID,
                    x1=10,
                    y1=10,
                    x2=30,
                    y2=30,
                    area_px=100,
                    rle=rle,
                )
            )
    return marks


def test_concurrent_threads_and_two_client_processes_against_dev_backend(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    init_catalogue(cfg)
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"

    import os

    env = {
        **os.environ,
        "IMPROV_DB_BACKEND": "duckdb",
        "IMPROV_DB_ROOT": str(tmp_path / "parquet"),
        "IMPROV_DATABASE_URL": f"sqlite:///{tmp_path / 'improv.sqlite'}",
        "IMPROV_API_TOKEN": TOKEN,
    }
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "ichthyolith_db.service.asgi:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--workers",
            "1",
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        # Wait for /healthz
        for _ in range(50):
            try:
                r = httpx.get(f"{base_url}/healthz", timeout=1.0)
                if r.status_code == 200:
                    break
            except Exception:
                time.sleep(0.1)
        else:
            out, err = proc.communicate(timeout=2)
            raise RuntimeError(f"uvicorn failed to start: {out!r} {err!r}")

        with IchthyolithImprovClient(base_url=base_url, token=TOKEN) as setup_client:
            setup_client.register_fullframe(
                FullframeRegistration(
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
                )
            )

        # Spawn 2 separate client processes + 4 concurrent threads all writing simultaneously
        ctx = multiprocessing.get_context("spawn")
        p1_pool = ctx.Pool(2)
        async_p1 = p1_pool.apply_async(_client_process_worker, (base_url, TOKEN, 1, 6))
        async_p2 = p1_pool.apply_async(_client_process_worker, (base_url, TOKEN, 2, 6))

        def thread_worker(tid: int) -> None:
            with IchthyolithImprovClient(base_url=base_url, token=TOKEN) as c:
                for i in range(4):
                    ident = CatalogueIdentity(
                        site=SITE,
                        ssid=SSID,
                        ffid=FFID,
                        roiid=roi_id(FFID, 1),
                        objid=obj_id(SSID, 1),
                    )
                    c.write_roi_state(
                        RoiStateRecord(
                            identity=ident,
                            action=CatalogueAction.CREATED,
                            roi_class=RoiClass.DENTICLE,
                            bbox=BoundingBox(x1=100 + tid, y1=100 + i, x2=140 + tid, y2=140 + i),
                            provenance=ProcessingProvenance(
                                producer_kind=ProducerKind.HUMAN,
                                producer_id=f"thread-{tid}",
                                revision_id=f"thr-{tid}-{i}",
                                recorded_at=T0 + timedelta(seconds=tid * 10 + i),
                            ),
                        )
                    )

        with ThreadPoolExecutor(max_workers=4) as tpool:
            list(tpool.map(thread_worker, range(4)))

        async_p1.get(timeout=30)
        async_p2.get(timeout=30)
        p1_pool.close()
        p1_pool.join()

        # Verify every record readable once, marks unique per entity, metadata intact
        with IchthyolithImprovClient(base_url=base_url, token=TOKEN) as verify_client:
            all_rows = verify_client.index_rows(RecordType.ROI_STATE, ffid=FFID)
            # 2 processes * 6 + 4 threads * 4 = 28 records
            assert len(all_rows) == 28
            by_entity: dict[str, list[int]] = {}
            for row in all_rows:
                by_entity.setdefault(row.entity_id, []).append(row.roi_mark)
            for eid, marks in by_entity.items():
                assert len(marks) == len(set(marks)), f"duplicate marks for {eid}: {marks}"
                assert sorted(marks) == list(range(len(marks)))

        # Direct Parquet reader also reads cleanly
        reader = ParquetCatalogueReader(tmp_path / "parquet")
        assert len(reader.index_rows(RecordType.ROI_STATE, ffid=FFID)) == 28
    finally:
        proc.terminate()
        proc.wait(timeout=5)


# --- Task 7.1: idempotent fixture seeding through client ---------------------


def test_idempotent_manifest_fixture_seeding(inprocess_client) -> None:
    client, _, _ = inprocess_client
    large_ffid = "D016A__ODP-1209__C_11H_3W_130-132cm__N1of2_Z200"
    no_roi_ffid = "TN449-3GC__104-106cm__N1of1_Z200"

    fixture = [
        # Verified ROIs + AutoMorph gaps + token ROI 1178 (then deleted)
        {
            "ffid": FFID,
            "instrument_id": "whoi_keyence",
            "width": 4691,
            "height": 3520,
            "rois": [
                (3, BoundingBox(x1=10, y1=10, x2=60, y2=60), RoiClass.TOOTH, False),
                (17, BoundingBox(x1=100, y1=100, x2=180, y2=160), RoiClass.DENTICLE, False),
                (1178, BoundingBox(x1=1, y1=1, x2=2, y2=2), RoiClass.OTHER, True),  # token ROI
            ],
        },
        # Large fullframe from spec
        {
            "ffid": large_ffid,
            "instrument_id": "whoi_keyence",
            "width": 23304,
            "height": 22501,
            "rois": [
                (1, BoundingBox(x1=20000, y1=19000, x2=20400, y2=19350), RoiClass.TOOTH, False),
            ],
        },
        # Fullframe with no ROIs yet
        {
            "ffid": no_roi_ffid,
            "instrument_id": "harvard_keyence",
            "width": 1600,
            "height": 1200,
            "rois": [],
        },
    ]

    def run_seed() -> list[int]:
        allocated_marks: list[int] = []
        for entry in fixture:
            parts = parse_ffid(entry["ffid"])
            client.register_fullframe(
                FullframeRegistration(
                    site=parts.site,
                    sample=parts.sample,
                    nof=parts.nof,
                    internal_id=parts.internal_id,
                    ffid=parts.ffid,
                    zoom=parts.zoom,
                    focus_area=parts.focus_area,
                    instrument_id=entry["instrument_id"],
                    acquired_at=T0,
                    width=entry["width"],
                    height=entry["height"],
                    ff_key=f"fullframe_fullres/{parts.site}/{parts.ffid}.png",
                    site_parts=parts.site_parts,
                    sample_parts=parts.sample_parts,
                )
            )
            batch: list[RoiStateRecord] = []
            for num, box, rclass, is_token in entry["rois"]:
                ident = CatalogueIdentity(
                    site=parts.site,
                    ssid=parts.ssid,
                    ffid=parts.ffid,
                    roiid=roi_id(parts.ffid, num),
                    objid=obj_id(parts.ssid, num),
                )
                batch.append(
                    RoiStateRecord(
                        identity=ident,
                        action=CatalogueAction.ACCEPTED,
                        roi_class=rclass,
                        bbox=box,
                        provenance=ProcessingProvenance(
                            producer_kind=ProducerKind.HUMAN,
                            producer_id="fixture-seed",
                            revision_id=f"seed-{parts.ffid}-roi{num:05d}-v0",
                            recorded_at=T0,
                        ),
                    )
                )
                if is_token:
                    batch.append(
                        RoiStateRecord(
                            identity=ident,
                            action=CatalogueAction.DELETED,
                            roi_class=rclass,
                            bbox=None,
                            provenance=ProcessingProvenance(
                                producer_kind=ProducerKind.HUMAN,
                                producer_id="fixture-seed",
                                revision_id=f"seed-{parts.ffid}-roi{num:05d}-del",
                                recorded_at=T0 + timedelta(seconds=1),
                                parent_revision_id=f"seed-{parts.ffid}-roi{num:05d}-v0",
                            ),
                        )
                    )
            if batch:
                allocated_marks.extend(m.mark for m in client.write_roi_states(batch))
        return allocated_marks

    marks_1 = run_seed()
    marks_2 = run_seed()  # re-seed must be a no-op with identical marks!
    assert marks_1 == marks_2

    assert len(client.list_fullframes()) == 3
    large = client.get_fullframe(large_ffid)
    assert large is not None and (large.width, large.height) == (23304, 22501)
    assert set(client.current_roi_states(FFID)) == {roi_id(FFID, 3), roi_id(FFID, 17)}
    assert client.numbering_history(SSID).next_free() == 1179
    assert client.current_roi_states(no_roi_ffid) == {}
    assert len(client.index_rows(RecordType.ROI_STATE, ffid=FFID)) == 4  # 3, 17, 1178 created + deleted


# --- Task 5.3: client module does not pull in service deps -------------------


def test_client_import_does_not_load_service_dependencies() -> None:
    code = (
        "import sys; "
        "import ichthyolith_db.client; "
        "forbidden = {'fastapi', 'uvicorn', 'alembic'} & set(sys.modules); "
        "assert not forbidden, f'loaded service modules: {forbidden}'"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
