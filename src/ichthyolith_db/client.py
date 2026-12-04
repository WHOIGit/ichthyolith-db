"""Typed HTTP client for the ``ichthyolith-db`` catalogue service.

Extends :class:`improv.client.ImprovClient` with typed batch provenance writes,
mask geometry writes, fullframe/model/object-link registry operations, and
deduplicated typed reads.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Sequence
from typing import Any

import httpx
from improv.client import ImprovClient
from pydantic import BaseModel

from ichthyolith_db.index import (
    INDEX_SCHEMAS,
    CanonicalPublicationIndex,
    MaskGeometryRow,
    MaskStateIndex,
    RoiStateIndex,
)
from ichthyolith_db.records import (
    AllocatedMark,
    CanonicalPublication,
    FullframeRecord,
    FullframeRegistration,
    ImagingConfigurationRecord,
    InstrumentRecord,
    MaskStateRecord,
    ModelRecord,
    ModelRegistration,
    ModelTask,
    NumberingHistorySummary,
    ObjectLinkCreate,
    ObjectLinkKind,
    ObjectLinkRecord,
    ProducerKind,
    RecordType,
    RoiStateRecord,
    SlideSectionRecord,
)

DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_BACKOFF_S = 0.25


class CatalogueClientError(httpx.HTTPStatusError):
    """HTTP error raised by :class:`IchthyolithImprovClient` with the service's message."""

    def __init__(self, response: httpx.Response) -> None:
        detail = _extract_error_detail(response)
        message = f"{response.status_code} {response.reason_phrase}: {detail}"
        super().__init__(message, request=response.request, response=response)
        self.detail = detail


def _extract_error_detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
        if isinstance(payload, dict) and "detail" in payload:
            return str(payload["detail"])
        return str(payload)
    except Exception:
        return response.text or response.reason_phrase


class IchthyolithImprovClient(ImprovClient):
    """HTTP client for the ``ichthyolith-db`` service.

    Reads ``ICHTHYOLITH_DB_URL`` and ``ICHTHYOLITH_DB_TOKEN`` from the
    environment when ``base_url`` or ``token`` is omitted. Raises
    :class:`ValueError` if either is missing (unless a pre-built ``_client`` is
    supplied for in-process testing).
    """

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        *,
        timeout: float = 30.0,
        max_retries: int = DEFAULT_MAX_RETRIES,
        retry_backoff_s: float = DEFAULT_RETRY_BACKOFF_S,
        _client: httpx.Client | None = None,
    ) -> None:
        if max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        self._max_retries = max_retries
        self._retry_backoff_s = retry_backoff_s

        if _client is not None:
            self._owns_client = False
            super().__init__(base_url=base_url or str(_client.base_url), token=token, timeout=timeout, _client=_client)
            return

        self._owns_client = True
        resolved_url = base_url or os.environ.get("ICHTHYOLITH_DB_URL")
        resolved_token = token or os.environ.get("ICHTHYOLITH_DB_TOKEN")
        if not resolved_url:
            raise ValueError(
                "Catalogue service URL is required: pass base_url or set ICHTHYOLITH_DB_URL."
            )
        if not resolved_token:
            raise ValueError(
                "Catalogue service token is required: pass token or set ICHTHYOLITH_DB_TOKEN."
            )
        super().__init__(base_url=resolved_url, token=resolved_token, timeout=timeout)

    def close(self) -> None:
        if self._owns_client:
            super().close()

    # --- low-level retryable transport ----------------------------------------

    def _request_bytes(
        self,
        method: str,
        path: str,
        *,
        body_bytes: bytes | None = None,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        """Send an HTTP request with bounded retries on transient errors.

        Resends the exact ``body_bytes`` on every attempt so retried writes are
        byte-identical. Never retries 4xx responses.
        """
        headers = {"Content-Type": "application/json"} if body_bytes is not None else None
        clean_params = {k: v for k, v in (params or {}).items() if v is not None} or None

        attempt = 0
        while True:
            try:
                resp = self._client.request(
                    method,
                    path,
                    content=body_bytes,
                    headers=headers,
                    params=clean_params,
                )
            except (httpx.ConnectError, httpx.TimeoutException, httpx.RemoteProtocolError):
                if attempt >= self._max_retries:
                    raise
                attempt += 1
                if self._retry_backoff_s > 0:
                    time.sleep(self._retry_backoff_s * attempt)
                continue

            if 500 <= resp.status_code < 600 and attempt < self._max_retries:
                attempt += 1
                if self._retry_backoff_s > 0:
                    time.sleep(self._retry_backoff_s * attempt)
                continue

            return resp

    def _post_json(self, path: str, payload: Any) -> Any:
        # Serialize once before the first attempt so retries send identical bytes.
        raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        resp = self._request_bytes("POST", path, body_bytes=raw)
        if resp.status_code >= 400:
            raise CatalogueClientError(resp)
        return resp.json()

    def _get_json(self, path: str, *, params: dict[str, Any] | None = None, allow_404: bool = False) -> Any:
        resp = self._request_bytes("GET", path, params=params)
        if allow_404 and resp.status_code == 404:
            return None
        if resp.status_code >= 400:
            raise CatalogueClientError(resp)
        return resp.json()

    # --- instruments & imaging configurations ---------------------------------

    def upsert_instrument(self, instrument: InstrumentRecord) -> InstrumentRecord:
        data = self._post_json("/ichthyolith/instruments", instrument.model_dump(mode="json"))
        return InstrumentRecord.model_validate(data)

    def list_instruments(self) -> list[InstrumentRecord]:
        data = self._get_json("/ichthyolith/instruments")
        return [InstrumentRecord.model_validate(item) for item in data]

    def upsert_imaging_configuration(
        self, config: ImagingConfigurationRecord
    ) -> ImagingConfigurationRecord:
        data = self._post_json(
            "/ichthyolith/imaging-configurations", config.model_dump(mode="json")
        )
        return ImagingConfigurationRecord.model_validate(data)

    def list_imaging_configurations(
        self,
        *,
        instrument_id: str | None = None,
        zoom: str | None = None,
    ) -> list[ImagingConfigurationRecord]:
        data = self._get_json(
            "/ichthyolith/imaging-configurations",
            params={"instrument_id": instrument_id, "zoom": zoom},
        )
        return [ImagingConfigurationRecord.model_validate(item) for item in data]

    # --- fullframes & slide sections ------------------------------------------

    def register_fullframe(self, registration: FullframeRegistration) -> FullframeRecord:
        data = self._post_json(
            "/ichthyolith/fullframes", registration.model_dump(mode="json")
        )
        return FullframeRecord.model_validate(data)

    def get_fullframe(self, ffid: str) -> FullframeRecord | None:
        data = self._get_json(f"/ichthyolith/fullframes/{ffid}", allow_404=True)
        return FullframeRecord.model_validate(data) if data is not None else None

    def list_fullframes(
        self,
        *,
        ssid: str | None = None,
        site: str | None = None,
        core_hole: str | None = None,
    ) -> list[FullframeRecord]:
        data = self._get_json(
            "/ichthyolith/fullframes",
            params={"ssid": ssid, "site": site, "core_hole": core_hole},
        )
        return [FullframeRecord.model_validate(item) for item in data]

    def list_slide_sections(
        self,
        *,
        site: str | None = None,
        core_hole: str | None = None,
    ) -> list[SlideSectionRecord]:
        data = self._get_json(
            "/ichthyolith/slide-sections",
            params={"site": site, "core_hole": core_hole},
        )
        return [SlideSectionRecord.model_validate(item) for item in data]

    # --- ML models ------------------------------------------------------------

    def register_model(self, model: ModelRegistration) -> ModelRecord:
        data = self._post_json("/ichthyolith/models", model.model_dump(mode="json"))
        return ModelRecord.model_validate(data)

    def retire_model(self, sha256: str) -> ModelRecord:
        data = self._post_json(f"/ichthyolith/models/{sha256}/retire", {})
        return ModelRecord.model_validate(data)

    def get_model(self, sha256: str) -> ModelRecord | None:
        data = self._get_json(f"/ichthyolith/models/{sha256}", allow_404=True)
        return ModelRecord.model_validate(data) if data is not None else None

    def list_models(
        self,
        *,
        task: ModelTask | str | None = None,
        include_retired: bool = False,
    ) -> list[ModelRecord]:
        task_val = task.value if isinstance(task, ModelTask) else task
        data = self._get_json(
            "/ichthyolith/models",
            params={"task": task_val, "include_retired": include_retired},
        )
        return [ModelRecord.model_validate(item) for item in data]

    # --- object links ---------------------------------------------------------

    def create_object_link(self, link: ObjectLinkCreate) -> ObjectLinkRecord:
        data = self._post_json("/ichthyolith/object-links", link.model_dump(mode="json"))
        return ObjectLinkRecord.model_validate(data)

    def list_object_links(
        self,
        *,
        roiid: str | None = None,
        objid: str | None = None,
        ssid: str | None = None,
        kind: ObjectLinkKind | str | None = None,
        current_only: bool = True,
    ) -> list[ObjectLinkRecord]:
        kind_val = kind.value if isinstance(kind, ObjectLinkKind) else kind
        data = self._get_json(
            "/ichthyolith/object-links",
            params={
                "roiid": roiid,
                "objid": objid,
                "ssid": ssid,
                "kind": kind_val,
                "current_only": current_only,
            },
        )
        return [ObjectLinkRecord.model_validate(item) for item in data]

    # --- mask geometry --------------------------------------------------------

    def put_geometries(self, items: Sequence[MaskGeometryRow]) -> tuple[int, int]:
        """Write a batch of mask geometry rows; returns ``(written, skipped)``."""
        payload = {"items": [item.model_dump(mode="json") for item in items]}
        data = self._post_json("/ichthyolith/geometry", payload)
        return int(data["written"]), int(data["skipped"])

    def put_geometry(self, item: MaskGeometryRow) -> bool:
        """Write one mask geometry row; returns True if written, False if already present."""
        written, _ = self.put_geometries([item])
        return written > 0

    def get_geometry(self, mask_sha256: str) -> MaskGeometryRow | None:
        data = self._get_json(f"/ichthyolith/geometry/{mask_sha256}", allow_404=True)
        return MaskGeometryRow.model_validate(data) if data is not None else None

    # --- scientific record writes ---------------------------------------------

    def write_records(
        self,
        kind: RecordType | str,
        records: Sequence[BaseModel | dict[str, Any]],
    ) -> list[AllocatedMark]:
        """Batch-write scientific records of *kind* without marks; returns allocated marks."""
        kind_val = RecordType(kind).value
        dumped = [
            r.model_dump(mode="json") if isinstance(r, BaseModel) else r for r in records
        ]
        data = self._post_json(f"/ichthyolith/records/{kind_val}", {"records": dumped})
        return [AllocatedMark.model_validate(item) for item in data["written"]]

    def write_record(
        self, kind: RecordType | str, record: BaseModel | dict[str, Any]
    ) -> AllocatedMark:
        [allocated] = self.write_records(kind, [record])
        return allocated

    def write_roi_states(self, records: Sequence[RoiStateRecord]) -> list[AllocatedMark]:
        return self.write_records(RecordType.ROI_STATE, records)

    def write_roi_state(self, record: RoiStateRecord) -> AllocatedMark:
        return self.write_record(RecordType.ROI_STATE, record)

    def write_mask_states(self, records: Sequence[MaskStateRecord]) -> list[AllocatedMark]:
        return self.write_records(RecordType.MASK_STATE, records)

    def write_mask_state(self, record: MaskStateRecord) -> AllocatedMark:
        return self.write_record(RecordType.MASK_STATE, record)

    def write_canonical_publications(
        self, records: Sequence[CanonicalPublication]
    ) -> list[AllocatedMark]:
        return self.write_records(RecordType.CANONICAL_PUBLICATION, records)

    def write_canonical_publication(self, record: CanonicalPublication) -> AllocatedMark:
        return self.write_record(RecordType.CANONICAL_PUBLICATION, record)

    # --- typed reads ----------------------------------------------------------

    def index_rows(
        self,
        kind: RecordType | str,
        *,
        entity_id: str | None = None,
        ffid: str | None = None,
        ssid: str | None = None,
        site: str | None = None,
        objid: str | None = None,
    ) -> list[RoiStateIndex | MaskStateIndex | CanonicalPublicationIndex]:
        kind_val = RecordType(kind).value
        schema_cls = INDEX_SCHEMAS[kind_val]
        data = self._get_json(
            f"/ichthyolith/index/{kind_val}",
            params={
                "entity_id": entity_id,
                "ffid": ffid,
                "ssid": ssid,
                "site": site,
                "objid": objid,
            },
        )
        return [schema_cls.model_validate(item) for item in data]

    def roi_states(self, entity_id: str) -> list[RoiStateIndex]:
        data = self._get_json(f"/ichthyolith/roi-states/{entity_id}")
        return [RoiStateIndex.model_validate(item) for item in data]

    def current_roi_state(
        self, entity_id: str, *, include_inactive: bool = False
    ) -> RoiStateIndex | None:
        data = self._get_json(
            f"/ichthyolith/roi-states/{entity_id}/current",
            params={"include_inactive": include_inactive},
            allow_404=True,
        )
        return RoiStateIndex.model_validate(data) if data is not None else None

    def current_roi_states(
        self, ffid: str, *, include_inactive: bool = False
    ) -> dict[str, RoiStateIndex]:
        data = self._get_json(
            "/ichthyolith/roi-states/current",
            params={"ffid": ffid, "include_inactive": include_inactive},
        )
        rows = [RoiStateIndex.model_validate(item) for item in data]
        return {row.entity_id: row for row in rows}

    def numbering_history(self, ssid: str) -> NumberingHistorySummary:
        data = self._get_json(f"/ichthyolith/numbering-history/{ssid}")
        return NumberingHistorySummary.model_validate(data)

    def mask_states(
        self,
        entity_id: str,
        *,
        objid: str | None = None,
        current_only: bool = False,
    ) -> list[MaskStateIndex]:
        data = self._get_json(
            f"/ichthyolith/mask-states/{entity_id}",
            params={"objid": objid, "current_only": current_only},
        )
        return [MaskStateIndex.model_validate(item) for item in data]

    def current_mask_states(
        self, entity_id: str, *, objid: str | None = None
    ) -> list[MaskStateIndex]:
        return self.mask_states(entity_id, objid=objid, current_only=True)

    def canonical_publications(
        self, entity_id: str, *, current_only: bool = False
    ) -> list[CanonicalPublicationIndex]:
        data = self._get_json(
            f"/ichthyolith/canonical-publications/{entity_id}",
            params={"current_only": current_only},
        )
        return [CanonicalPublicationIndex.model_validate(item) for item in data]

    def provenance(
        self,
        entity_id: str,
        *,
        kind: RecordType | str | None = None,
        data_hash: str | None = None,
    ) -> list[dict[str, Any]]:
        kind_val = RecordType(kind).value if isinstance(kind, RecordType) else kind
        return self._get_json(
            f"/ichthyolith/provenance/{entity_id}",
            params={"kind": kind_val, "data_hash": data_hash},
        )

    def has_human_state(self, ffid: str) -> bool:
        """Return True if *ffid* has any human ``roi_state`` or ``mask_state`` row."""
        for kind in (RecordType.ROI_STATE, RecordType.MASK_STATE):
            for row in self.index_rows(kind, ffid=ffid):
                if row.producer_kind == ProducerKind.HUMAN.value:
                    return True
        return False
