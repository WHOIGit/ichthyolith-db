"""Identifier parsing and ``roi_coords`` encoding/decoding for the ichthyolith catalogue.

Grammar::

    ffid     = {ssid}[_fa{n}]_{zoom}                    zoom = Z{n} or X{n}
    ssid     = {internal_id}__{site}__{sample}__{Nof}   drilling-program sites
             | {site}__{sample}__{Nof}                  non-drilling sites
    roiid    = {ffid}__roi{n:05}
    draft_id = {ffid}__draft_{roi_coords}               16 lowercase hex digits
    objid    = {ssid}__obj{n:05}
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, model_validator

_MAX_COORD = 0xFFFF
_ROI_COORDS = re.compile(r"^[0-9a-f]{16}$")
_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_FFID = re.compile(r"^(?P<ssid>.+?__N\d+of\d+)(?:_fa(?P<fa>\d+))?_(?P<zoom>(?:Z|X)\d+)$")
_PROGRAM_SITE = re.compile(r"^(?P<type>IODP|ODP|DSDP)-(?P<number>.+)$")
_NOF = re.compile(r"^N(?P<k>\d+)of(?P<n>\d+)$")
_ROIID = re.compile(r"^(?P<ffid>.+)__roi(?P<num>\d{5})$")
_DRAFT_ID = re.compile(r"^(?P<ffid>.+)__draft_(?P<coords>.+)$")
_OBJID = re.compile(r"^(?P<ssid>.+?__N\d+of\d+)__obj(?P<num>\d{5})$")


class BoundingBox(BaseModel):
    """Pixel bounds in fullframe coordinates: top-left inclusive, bottom-right exclusive."""

    model_config = ConfigDict(frozen=True)

    x1: int = Field(ge=0)
    y1: int = Field(ge=0)
    x2: int = Field(gt=0)
    y2: int = Field(gt=0)

    @model_validator(mode="after")
    def validate_extent(self) -> "BoundingBox":
        if self.x2 <= self.x1 or self.y2 <= self.y1:
            raise ValueError("bounding box must have positive width and height")
        return self

    @property
    def width(self) -> int:
        return self.x2 - self.x1

    @property
    def height(self) -> int:
        return self.y2 - self.y1


def encode_roi_coords(box: BoundingBox) -> str:
    """Encode ``(x1, y1, x2, y2)`` as 16 lowercase hexadecimal digits (0..65535 px)."""
    values = (box.x1, box.y1, box.x2, box.y2)
    if max(values) > _MAX_COORD:
        raise ValueError(f"coordinate exceeds {_MAX_COORD:#x}: {values}")
    return "".join(f"{v:04x}" for v in values)


def decode_roi_coords(coords: str) -> BoundingBox:
    """Decode 16 lowercase hexadecimal digits into a validated :class:`BoundingBox`."""
    if not _ROI_COORDS.match(coords):
        raise ValueError(f"roi_coords must be 16 lowercase hex digits: {coords!r}")
    x1, y1, x2, y2 = (int(coords[i : i + 4], 16) for i in range(0, 16, 4))
    return BoundingBox(x1=x1, y1=y1, x2=x2, y2=y2)


def expected_ssid(site: str, sample: str, nof: str, internal_id: str | None) -> str:
    """Assemble ``ssid``: ``{internal_id}__{site}__{sample}__{Nof}`` or ``{site}__{sample}__{Nof}``."""
    parts = [site, sample, nof] if internal_id is None else [internal_id, site, sample, nof]
    return "__".join(parts)


def roi_id(ffid: str, number: int) -> str:
    """Build ``{ffid}__roi{number:05}``."""
    if number < 1:
        raise ValueError(f"ROI number must be >= 1, got {number}")
    return f"{ffid}__roi{number:05d}"


def obj_id(ssid: str, number: int) -> str:
    """Build ``{ssid}__obj{number:05}``."""
    if number < 1:
        raise ValueError(f"object number must be >= 1, got {number}")
    return f"{ssid}__obj{number:05d}"


def draft_id(ffid: str, box: BoundingBox) -> str:
    """Build ``{ffid}__draft_{roi_coords}``."""
    return f"{ffid}__draft_{encode_roi_coords(box)}"


@dataclass(frozen=True)
class SsidParts:
    ssid: str
    internal_id: str | None
    site: str
    sample: str
    nof: str
    site_type: str | None
    site_number: str | None
    core_hole: str | None
    core_type: str | None
    core_section_half: str | None
    core_topbottom_depth: str | None

    @property
    def site_parts(self) -> dict[str, str | None]:
        return {"site_type": self.site_type, "site_number": self.site_number}

    @property
    def sample_parts(self) -> dict[str, str | None]:
        return {
            "core_hole": self.core_hole,
            "core_type": self.core_type,
            "core_section_half": self.core_section_half,
            "core_topbottom_depth": self.core_topbottom_depth,
        }


@dataclass(frozen=True)
class FfidParts:
    ffid: str
    ssid: str
    internal_id: str | None
    site: str
    sample: str
    nof: str
    focus_area: int | None
    zoom: str
    site_type: str | None
    site_number: str | None
    core_hole: str | None
    core_type: str | None
    core_section_half: str | None
    core_topbottom_depth: str | None

    @property
    def site_parts(self) -> dict[str, str | None]:
        return {"site_type": self.site_type, "site_number": self.site_number}

    @property
    def sample_parts(self) -> dict[str, str | None]:
        return {
            "core_hole": self.core_hole,
            "core_type": self.core_type,
            "core_section_half": self.core_section_half,
            "core_topbottom_depth": self.core_topbottom_depth,
        }


@dataclass(frozen=True)
class RoiIdParts:
    roiid: str
    ffid: str
    ssid: str
    roi_number: int
    ffid_parts: FfidParts


@dataclass(frozen=True)
class DraftIdParts:
    draft_id: str
    ffid: str
    ssid: str
    roi_coords: str
    bbox: BoundingBox
    ffid_parts: FfidParts


@dataclass(frozen=True)
class ObjIdParts:
    objid: str
    ssid: str
    obj_number: int
    ssid_parts: SsidParts


def parse_ssid(ssid: str) -> SsidParts:
    """Parse and validate a slide-section identifier (``ssid``)."""
    parts = ssid.split("__")
    if len(parts) == 4:
        internal_id, site, sample, nof = parts
    elif len(parts) == 3:
        internal_id = None
        site, sample, nof = parts
    else:
        raise ValueError(f"ssid {ssid!r} has {len(parts)} '__' segments; expected 3 or 4")

    for seg in parts:
        if not _SAFE_SEGMENT.match(seg):
            raise ValueError(f"ssid {ssid!r} contains malformed segment {seg!r}")

    nof_m = _NOF.match(nof)
    if not nof_m:
        raise ValueError(f"ssid {ssid!r}: {nof!r} is not N{{k}}of{{n}}")
    k, n = int(nof_m["k"]), int(nof_m["n"])
    if k < 1 or n < 1 or k > n:
        raise ValueError(f"ssid {ssid!r}: invalid section ordinal {nof!r}")

    site_m = _PROGRAM_SITE.match(site)
    hole = ctype = section = depth = None
    if site_m:
        tokens = sample.split("_")
        if len(tokens) == 4:
            hole, ctype, section, depth = tokens
        elif len(tokens) == 3:
            ctype, section, depth = tokens
        else:
            raise ValueError(f"drilling sample {sample!r} is not [hole_]core_section_depth")

    return SsidParts(
        ssid=ssid,
        internal_id=internal_id,
        site=site,
        sample=sample,
        nof=nof,
        site_type=site_m["type"] if site_m else None,
        site_number=site_m["number"] if site_m else None,
        core_hole=hole,
        core_type=ctype,
        core_section_half=section,
        core_topbottom_depth=depth,
    )


def parse_ffid(ffid: str) -> FfidParts:
    """Parse and validate a fullframe identifier (``{ssid}[_fa{n}]_{zoom}``)."""
    m = _FFID.match(ffid)
    if not m:
        raise ValueError(f"not an ffid ({{ssid}}[_fa{{n}}]_{{zoom}}): {ffid!r}")
    ssid_parts = parse_ssid(m["ssid"])
    fa = int(m["fa"]) if m["fa"] is not None else None
    if fa is not None and fa < 1:
        raise ValueError(f"focus area must be >= 1 in ffid {ffid!r}")
    zoom = m["zoom"]
    if int(zoom[1:]) < 1:
        raise ValueError(f"zoom must be positive in ffid {ffid!r}")
    return FfidParts(
        ffid=ffid,
        ssid=ssid_parts.ssid,
        internal_id=ssid_parts.internal_id,
        site=ssid_parts.site,
        sample=ssid_parts.sample,
        nof=ssid_parts.nof,
        focus_area=fa,
        zoom=zoom,
        site_type=ssid_parts.site_type,
        site_number=ssid_parts.site_number,
        core_hole=ssid_parts.core_hole,
        core_type=ssid_parts.core_type,
        core_section_half=ssid_parts.core_section_half,
        core_topbottom_depth=ssid_parts.core_topbottom_depth,
    )


def parse_roiid(roiid: str) -> RoiIdParts:
    """Parse and validate ``{ffid}__roi{n:05}``."""
    m = _ROIID.match(roiid)
    if not m:
        raise ValueError(f"not a roiid ({{ffid}}__roi{{n:05}}): {roiid!r}")
    ff_parts = parse_ffid(m["ffid"])
    num = int(m["num"])
    if num < 1:
        raise ValueError(f"ROI number must be >= 1 in roiid {roiid!r}")
    return RoiIdParts(
        roiid=roiid,
        ffid=ff_parts.ffid,
        ssid=ff_parts.ssid,
        roi_number=num,
        ffid_parts=ff_parts,
    )


def parse_draft_id(value: str) -> DraftIdParts:
    """Parse and validate ``{ffid}__draft_{roi_coords}``."""
    m = _DRAFT_ID.match(value)
    if not m:
        raise ValueError(f"not a draft id ({{ffid}}__draft_{{roi_coords}}): {value!r}")
    ff_parts = parse_ffid(m["ffid"])
    coords = m["coords"]
    bbox = decode_roi_coords(coords)
    return DraftIdParts(
        draft_id=value,
        ffid=ff_parts.ffid,
        ssid=ff_parts.ssid,
        roi_coords=coords,
        bbox=bbox,
        ffid_parts=ff_parts,
    )


def parse_objid(objid: str) -> ObjIdParts:
    """Parse and validate ``{ssid}__obj{n:05}``."""
    m = _OBJID.match(objid)
    if not m:
        raise ValueError(f"not an objid ({{ssid}}__obj{{n:05}}): {objid!r}")
    ssid_parts = parse_ssid(m["ssid"])
    num = int(m["num"])
    if num < 1:
        raise ValueError(f"object number must be >= 1 in objid {objid!r}")
    return ObjIdParts(
        objid=objid,
        ssid=ssid_parts.ssid,
        obj_number=num,
        ssid_parts=ssid_parts,
    )


def parse_entity_id(value: str) -> RoiIdParts | DraftIdParts:
    """Parse an ROI entity id (either a numbered ``roiid`` or a ``draft_id``)."""
    if "__draft_" in value:
        return parse_draft_id(value)
    return parse_roiid(value)


def is_draft_id(value: str) -> bool:
    """Return True if *value* is a valid draft id."""
    try:
        parse_draft_id(value)
        return True
    except ValueError:
        return False


def roi_number(entity_id: str) -> int:
    """Extract the ROI number from a ``roiid``; raises ``ValueError`` for drafts or malformed ids."""
    if "__draft_" in entity_id:
        raise ValueError(f"draft id {entity_id!r} has no ROI number")
    return parse_roiid(entity_id).roi_number


def obj_number(objid: str) -> int:
    """Extract the object number from an ``objid``."""
    return parse_objid(objid).obj_number


def extract_ffid(identifier: str) -> str:
    """Recover the ``ffid`` from a ``ffid``, ``roiid``, or ``draft_id``."""
    if "__draft_" in identifier:
        return parse_draft_id(identifier).ffid
    if "__roi" in identifier:
        return parse_roiid(identifier).ffid
    return parse_ffid(identifier).ffid
