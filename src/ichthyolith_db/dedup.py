"""Deduplication and current-state resolution for append-only catalogue rows."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import datetime, timezone

from improv.store.dedup import dedup_rows

from ichthyolith_db.records import CatalogueAction, ProducerKind

INACTIVE_ROI_ACTIONS = frozenset({CatalogueAction.DELETED.value, CatalogueAction.RETIRED.value})
_DEDUP_EXCLUDE = ("written_at",)


def _utc(ts: datetime | str) -> datetime:
    if isinstance(ts, str):
        ts = datetime.fromisoformat(ts)
    return ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts.astimezone(timezone.utc)


def dedup_index_rows(rows: Iterable[dict]) -> list[dict]:
    """Deduplicate index rows on their full tuple (ignoring backend ``written_at``)."""
    return dedup_rows(rows, exclude=_DEDUP_EXCLUDE)


def dedup_geometry_rows(rows: Iterable[dict]) -> list[dict]:
    """Deduplicate ``mask_geometry`` rows on their full tuple (ignoring ``written_at``)."""
    return dedup_rows(rows, exclude=_DEDUP_EXCLUDE)


def current_of(rows: Sequence[dict], mark_field: str) -> dict | None:
    """Return the winning row: highest ``mark_field`` among human rows if any, else overall.

    Ties break deterministically on ``(recorded_at, revision_id)``.
    """
    deduped = dedup_index_rows(rows)
    if not deduped:
        return None
    human = [r for r in deduped if r["producer_kind"] == ProducerKind.HUMAN.value]
    pool = human or deduped
    return max(pool, key=lambda r: (r[mark_field], _utc(r["recorded_at"]), r["revision_id"]))


def current_roi_state(rows: Sequence[dict], *, include_inactive: bool = False) -> dict | None:
    """Resolve current ``roi_state`` for one entity.

    Excludes ``deleted`` and ``retired`` states unless ``include_inactive=True``.
    """
    winner = current_of(rows, "roi_mark")
    if winner is None:
        return None
    if not include_inactive and winner.get("action") in INACTIVE_ROI_ACTIONS:
        return None
    return winner


def current_roi_states(
    rows: Iterable[dict],
    *,
    include_inactive: bool = False,
) -> dict[str, dict]:
    """Resolve current ``roi_state`` per ``entity_id``, excluding ``deleted`` and ``retired``."""
    by_entity: dict[str, list[dict]] = defaultdict(list)
    for row in dedup_index_rows(rows):
        by_entity[row["entity_id"]].append(row)
    out: dict[str, dict] = {}
    for eid, group in by_entity.items():
        winner = current_roi_state(group, include_inactive=include_inactive)
        if winner is not None:
            out[eid] = winner
    return out


def current_mask_states(rows: Iterable[dict]) -> dict[tuple[str, str | None], dict]:
    """Resolve current ``mask_state`` per ``(entity_id, objid)`` pair (``objid`` None for drafts)."""
    by_pair: dict[tuple[str, str | None], list[dict]] = defaultdict(list)
    for row in dedup_index_rows(rows):
        by_pair[(row["entity_id"], row.get("objid"))].append(row)
    out: dict[tuple[str, str | None], dict] = {}
    for pair, group in by_pair.items():
        winner = current_of(group, "roi_mask_mark")
        if winner is not None:
            out[pair] = winner
    return out


def current_canonical_publications(rows: Iterable[dict]) -> dict[str, dict]:
    """Resolve current ``canonical_publication`` per ``entity_id``."""
    by_entity: dict[str, list[dict]] = defaultdict(list)
    for row in dedup_index_rows(rows):
        by_entity[row["entity_id"]].append(row)
    out: dict[str, dict] = {}
    for eid, group in by_entity.items():
        winner = current_of(group, "publication_mark")
        if winner is not None:
            out[eid] = winner
    return out
