# Spec Delta

## Purpose

Keep the reference state the scientific records depend on in the catalogue
service's own SQL database. That means the site, sample, slide-section and
fullframe registrations with their instruments and imaging configurations,
the registered model files, the rare ROI-object link exceptions, and seeding a
development catalogue from a fixture.

## ADDED Requirements

### Requirement: Fullframes are registered before scientific records

The service SHALL store registrations of sites, samples, slide sections
(`ssid`) and fullframes (`ffid`) in its own SQL database, including
acquisition context (the instrument and imaging configuration, such as zoom)
and the fullframe products' S3 keys. Instruments and imaging configurations
SHALL be SQL tables that fullframe registrations reference. Clients SHALL reach
them only through the service. Records with an unregistered `ffid` SHALL be
rejected.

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

### Requirement: Model files are registered in SQL

The service SHALL keep a `model` table of the model files flows may use, which
live under `s3://paleofishes/models/`: file name, SHA-256, size, S3 key, task
(detector, segmenter, tooth classifier or denticle classifier), framework,
registration time, notes and a retired flag. A model is registered once per
SHA-256. Inference records SHALL name a registered model in their
`model_ref`.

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

The service SHALL store `object_link` rows for exceptions to the
one-ROI-one-object rule: `additional_object`, `reassigned` and `canonical`.
Each row records who decided it, when, and the review it came from. A
replacement SHALL supersede an earlier link rather than modify it.

#### Scenario: Object from another slide section
- **WHEN** a link pairs a `roiid` with an `objid` from a different `ssid`
- **THEN** it is rejected

#### Scenario: One canonical link per object
- **WHEN** a second current `canonical` link is written for an `objid`
- **THEN** it must name the earlier link as superseded, or it is rejected

### Requirement: Registry schema is migrated with the service

The registry tables SHALL be managed by versioned migrations. These SHALL be
kept separate from improv's own migrations, so that either set can be upgraded
without rewriting the other, and they SHALL run in the service's init step.

#### Scenario: improv upgrade
- **WHEN** improv ships a new migration
- **THEN** the init step applies it without touching the registry migration history

### Requirement: A development catalogue can be seeded idempotently

The service SHALL support seeding a development catalogue from a fixture
manifest through the client alone: registrations first, then existing ROI
states as ordinary records with fixed `revision_id`s. Re-running a seed SHALL
change nothing. The manifest itself is defined outside this repository.

#### Scenario: Fresh seed
- **WHEN** a fixture manifest of a handful of fullframes, some with verified ROIs, some also with AutoMorph ROIs and some with none, is seeded into an empty dev catalogue
- **THEN** every fullframe is registered and the current ROI states match the manifest

#### Scenario: Re-seed is a no-op
- **WHEN** the same fixture is seeded a second time
- **THEN** no registration, record or mark is added

#### Scenario: Large fullframe
- **WHEN** the fixture includes `D016A__ODP-1209__C_11H_3W_130-132cm__N1of2_Z200`
- **THEN** it registers and reads back like any other fullframe
