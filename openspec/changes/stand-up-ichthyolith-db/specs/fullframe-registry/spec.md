# Spec Delta

## Purpose

Keep the reference state the scientific records depend on in the catalogue
service's own SQL database. That means the site, sample, slide-section and
fullframe registrations with their instruments and imaging configurations,
the registered model files, the rare ROI-object link exceptions, and seeding a
development catalogue from a fixture.

## ADDED Requirements

### Requirement: Fullframes are registered before scientific records

The service SHALL store site, sample, slide-section (`ssid`), and fullframe
(`ffid`) registrations in SQL, referencing `instrument` (e.g. `whoi_keyence`,
`harvard_keyence`, `yale_hull-lab-imaging`) and `imaging_configuration` tables
and recording fullframe S3 keys. Clients SHALL reach registrations only through
the service, and records for an unregistered `ffid` SHALL be rejected.

#### Scenario: Unregistered fullframe
- **WHEN** a producer writes a `roi_state` for an `ffid` that has no registration
- **THEN** the write is rejected and nothing is stored

#### Scenario: Consistent lineage
- **WHEN** a fullframe is registered under a slide section whose `ssid` is not the prefix of the `ffid`
- **THEN** the registration is rejected

#### Scenario: Fullframe names its instrument
- **WHEN** a fullframe is registered with an instrument that is not in the instruments table
- **THEN** the registration is rejected

#### Scenario: Re-registration is idempotent
- **WHEN** an identical fullframe registration is sent twice
- **THEN** one registration exists and the second call succeeds

### Requirement: Instruments and imaging configurations record calibrated pixel sizes

The service SHALL store `instrument` (`instrument_id`, `institute`,
`microscope_model`, `notes`) and `imaging_configuration` (`config_id`,
`instrument_id`, `zoom`, `pixel_size_um`, `fov_width_mm`, `fov_height_mm`,
`notes`; unique per `(instrument_id, zoom)`), seeded idempotently by `init`
from the committed calibration reference (`VHX-7100` for `whoi_keyence` and
`yale_keyence`, `VH-Z20R/Z20T or VH-Z20UR/Z20UT` for `harvard_keyence`, `0.95`
µm nominal for `yale_hull-lab-imaging` `X5`).

#### Scenario: Fullframe inherits nominal pixel size from its imaging configuration
- **WHEN** a `harvard_keyence` `Z200` fullframe is registered without an explicit `pixel_size_um`
- **THEN** it binds to `harvard_keyence__Z200` and resolves `pixel_size_um` to `0.95`

#### Scenario: WHOI and Yale Keyence resolve VHX-7100 pixel sizes
- **WHEN** a `whoi_keyence` or `yale_keyence` `Z200` fullframe is registered without an explicit `pixel_size_um`
- **THEN** it resolves `pixel_size_um` to `0.52` (and `Z150` to `0.69`, `Z300` to `0.35`, `Z400` to `0.26`)

#### Scenario: Per-fullframe pixel size overrides the nominal default
- **WHEN** a `yale_hull-lab-imaging` `X5` fullframe is registered with a `pixel_size_um` parsed from its raw XML sidecar (for example `0.942`)
- **THEN** the fullframe retains `0.942` while its `imaging_configuration` keeps the `0.95` nominal default

#### Scenario: Mismatched instrument and imaging configuration is rejected
- **WHEN** a fullframe registration pairs `whoi_keyence` with an `imaging_configuration` belonging to `harvard_keyence` or a different `zoom`
- **THEN** the registration is rejected

### Requirement: Model files are registered in SQL

The service SHALL keep a `model` table of ML model files under
`s3://paleofishes/models/`: file name, SHA-256 (unique), size, S3 key, task
(detector, segmenter, tooth classifier, or denticle classifier), framework,
registration time, notes, and a retired flag. A CLI helper (`ichthyolith-db
model register`/`retire`/`list`) backed by authenticated service routes SHALL
manage entries. Inference records SHALL name a registered model in `model_ref`.

#### Scenario: Unknown model rejected
- **WHEN** an inference record's `model_ref` names a file name and SHA-256 that are not registered
- **THEN** the write is rejected

#### Scenario: Retrained file of the same name
- **WHEN** a retrained model is uploaded under an existing file name with a new SHA-256
- **THEN** it is registered as a new model, and records made with the earlier file still resolve to the earlier row

#### Scenario: Retired model
- **WHEN** a model is marked retired
- **THEN** its existing records still resolve to it, and it is not offered among the models available to flows

### Requirement: ROI-object link exceptions are append-only

The service SHALL store `object_link` rows (`additional_object`, `reassigned`,
`canonical`) with who decided each, when, and its review reference. Changes
SHALL supersede earlier links rather than modify them. Current (non-superseded)
links SHALL enforce: same `ssid`, unique `(roiid, objid, kind)`, at most one
`reassigned` per `roiid`, and at most one `canonical` per `objid`.

#### Scenario: Object from another slide section
- **WHEN** a link pairs a `roiid` with an `objid` from a different `ssid`
- **THEN** it is rejected

#### Scenario: Reassigned ROI can also be canonical
- **WHEN** a `roiid` has a current `reassigned` link to `obj00290` and a `canonical` link for that same `(roiid, obj00290)` is written
- **THEN** both current links are accepted because their `kind` differs

#### Scenario: One canonical link per object
- **WHEN** a second current `canonical` link is written for an `objid`
- **THEN** it must name the earlier link as superseded, or it is rejected

#### Scenario: One reassigned link per ROI
- **WHEN** a second current `reassigned` link is written for a `roiid`
- **THEN** it must name the earlier link as superseded, or it is rejected

### Requirement: Registry schema is migrated with the service

The registry tables SHALL be managed by versioned migrations. These SHALL be
kept separate from improv's own migrations, so that either set can be upgraded
without rewriting the other, and they SHALL run in the service's init step.

#### Scenario: improv upgrade
- **WHEN** improv ships a new migration
- **THEN** the init step applies it without touching the registry migration history

### Requirement: A development catalogue can be seeded idempotently

The service SHALL support seeding a development catalogue through the client
alone: registrations first, then existing ROI states as ordinary records with
fixed `revision_id`s. Re-running a seed SHALL change nothing. The fixture
manifest and the seeding program belong to ichthyoflow.

#### Scenario: Fresh seed
- **WHEN** a fixture manifest of a handful of fullframes, some with verified ROIs, some also with AutoMorph ROIs and some with none, is seeded into an empty dev catalogue
- **THEN** every fullframe is registered and the current ROI states match the manifest

#### Scenario: Re-seed is a no-op
- **WHEN** the same fixture is seeded a second time
- **THEN** no registration, record or mark is added

#### Scenario: Large fullframe
- **WHEN** the fixture includes `D016A__ODP-1209__C_11H_3W_130-132cm__N1of2_Z200`
- **THEN** it registers and reads back like any other fullframe
