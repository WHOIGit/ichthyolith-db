"""Committed instrument and imaging-configuration calibration reference data.

Sources (see ``docs/reference/`` and ``openspec/changes/stand-up-ichthyolith-db/design.md``):
- ``VHX-7000_Pixel_and_Stitch_Size.pdf`` (VHX-7100 column, used by WHOI and Yale Keyence)
- ``VHX Pixel Size Chart.pdf`` (VH-Z20R/Z20T or VH-Z20UR/Z20UT, standard 1600x1200, Harvard Keyence)
- Yale Hull Lab Imaging System nominal X5 default (0.95 um/px; per-image XML sidecars override)
- University of Birmingham Keyence placeholder
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from ichthyolith_db.records import ImagingConfigurationRecord, InstrumentRecord
from ichthyolith_db.sql.models import ImagingConfiguration, Instrument

_VHX_7100_ZOOMS: tuple[tuple[str, float, float], ...] = (
    ("Z20", 5.2, 15.0),
    ("Z30", 3.5, 10.0),
    ("Z40", 2.6, 7.5),
    ("Z50", 2.1, 6.0),
    ("Z80", 1.3, 3.75),
    ("Z100", 1.04, 3.0),
    ("Z150", 0.69, 2.0),
    ("Z200", 0.52, 1.5),
    ("Z300", 0.35, 1.0),
    ("Z400", 0.26, 0.75),
    ("Z500", 0.208, 0.6),
    ("Z700", 0.149, 0.428),
    ("Z1000", 0.104, 0.3),
    ("Z1500", 0.069, 0.2),
    ("Z2000", 0.052, 0.15),
    ("Z2500", 0.0417, 0.12),
    ("Z4000", 0.0260, 0.075),
    ("Z5000", 0.0208, 0.06),
    ("Z6000", 0.0174, 0.05),
)

_HARVARD_KEYENCE_ZOOMS: tuple[tuple[str, float, float, float], ...] = (
    ("Z20", 9.525, 15.24, 11.40),
    ("Z30", 6.35, 10.16, 7.60),
    ("Z50", 3.825, 6.10, 4.56),
    ("Z100", 1.906, 3.05, 2.28),
    ("Z150", 1.269, 2.03, 1.52),
    ("Z200", 0.95, 1.52, 1.14),
)

CALIBRATED_INSTRUMENTS: tuple[InstrumentRecord, ...] = (
    InstrumentRecord(
        instrument_id="whoi_keyence",
        institute="WHOI",
        microscope_model="VHX-7100",
        notes="VHX-7100 chart",
    ),
    InstrumentRecord(
        instrument_id="yale_keyence",
        institute="Yale",
        microscope_model="VHX-7100",
        notes="Yale/Peabody ESC VHX-7100",
    ),
    InstrumentRecord(
        instrument_id="harvard_keyence",
        institute="Harvard",
        microscope_model="VH-Z20R/Z20T or VH-Z20UR/Z20UT",
        notes="1600x1200 standard",
    ),
    InstrumentRecord(
        instrument_id="yale_hull-lab-imaging",
        institute="Yale",
        microscope_model="Hull Lab Imaging System",
        notes=(
            "Nominal default; actual per-image pixel size lives in raw XML sidecars "
            "and overrides Fullframe.pixel_size_um when parsed"
        ),
    ),
    InstrumentRecord(
        instrument_id="birmingham_keyence",
        institute="University of Birmingham",
        microscope_model="Keyence TBD",
        notes="Registered instrument placeholder; zooms/pixel sizes to be filled once confirmed",
    ),
)

CALIBRATED_CONFIGURATIONS: tuple[ImagingConfigurationRecord, ...] = (
    *(
        ImagingConfigurationRecord(
            config_id=f"whoi_keyence__{zoom}",
            instrument_id="whoi_keyence",
            zoom=zoom,
            pixel_size_um=px,
            fov_width_mm=fov_w,
            fov_height_mm=None,
            notes="VHX-7100 chart",
        )
        for zoom, px, fov_w in _VHX_7100_ZOOMS
    ),
    *(
        ImagingConfigurationRecord(
            config_id=f"yale_keyence__{zoom}",
            instrument_id="yale_keyence",
            zoom=zoom,
            pixel_size_um=px,
            fov_width_mm=fov_w,
            fov_height_mm=None,
            notes="Yale/Peabody ESC VHX-7100",
        )
        for zoom, px, fov_w in _VHX_7100_ZOOMS
    ),
    *(
        ImagingConfigurationRecord(
            config_id=f"harvard_keyence__{zoom}",
            instrument_id="harvard_keyence",
            zoom=zoom,
            pixel_size_um=px,
            fov_width_mm=fov_w,
            fov_height_mm=fov_h,
            notes="1600x1200 standard",
        )
        for zoom, px, fov_w, fov_h in _HARVARD_KEYENCE_ZOOMS
    ),
    ImagingConfigurationRecord(
        config_id="yale_hull-lab-imaging__X5",
        instrument_id="yale_hull-lab-imaging",
        zoom="X5",
        pixel_size_um=0.95,
        fov_width_mm=None,
        fov_height_mm=None,
        notes=(
            "Nominal default; actual per-image pixel size lives in raw XML sidecars "
            "and overrides Fullframe.pixel_size_um when parsed"
        ),
    ),
)


def seed_calibration_data(session: Session) -> tuple[int, int]:
    """Idempotently upsert all committed instruments and imaging configurations.

    Returns ``(instruments_upserted, configurations_upserted)``.
    """
    for inst in CALIBRATED_INSTRUMENTS:
        existing = session.get(Instrument, inst.instrument_id)
        if existing is None:
            session.add(
                Instrument(
                    instrument_id=inst.instrument_id,
                    institute=inst.institute,
                    microscope_model=inst.microscope_model,
                    notes=inst.notes,
                )
            )
        else:
            existing.institute = inst.institute
            existing.microscope_model = inst.microscope_model
            existing.notes = inst.notes

    session.flush()

    for cfg in CALIBRATED_CONFIGURATIONS:
        existing_cfg = session.get(ImagingConfiguration, cfg.config_id)
        if existing_cfg is None:
            session.add(
                ImagingConfiguration(
                    config_id=cfg.config_id,
                    instrument_id=cfg.instrument_id,
                    zoom=cfg.zoom,
                    pixel_size_um=cfg.pixel_size_um,
                    fov_width_mm=cfg.fov_width_mm,
                    fov_height_mm=cfg.fov_height_mm,
                    notes=cfg.notes,
                )
            )
        else:
            existing_cfg.instrument_id = cfg.instrument_id
            existing_cfg.zoom = cfg.zoom
            existing_cfg.pixel_size_um = cfg.pixel_size_um
            existing_cfg.fov_width_mm = cfg.fov_width_mm
            existing_cfg.fov_height_mm = cfg.fov_height_mm
            existing_cfg.notes = cfg.notes

    session.flush()
    return len(CALIBRATED_INSTRUMENTS), len(CALIBRATED_CONFIGURATIONS)
