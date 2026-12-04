# Spec Delta

## Purpose

Run the ichthyolith catalogue as one improv-based HTTP service. Orchestrator,
workers and readers share it, so writes are serialized and the backends can be
swapped between development and production.

## ADDED Requirements

### Requirement: One service per catalogue schema

The catalogue SHALL run as improv's REST service, extended with the
ichthyolith plugins, parsers, registry and read routes. One service instance
SHALL serve exactly one catalogue: a VAST Tables schema in production, or one
DuckDB/Parquet root in development.

#### Scenario: Production backends
- **WHEN** the service is configured with the VAST Tables backend and a PostgreSQL URL
- **THEN** it serves the same routes and record shapes as in development

#### Scenario: Development backends
- **WHEN** the service is configured with a local DuckDB/Parquet root and a SQLite URL
- **THEN** it starts with no external network services

#### Scenario: Pre-production schema
- **WHEN** the service is configured for VAST DB bucket `paleofishes-db` and schema `ichthyolith-improv-dev`
- **THEN** it serves the same routes as production without touching the production schema `ichthyolith-improv`

#### Scenario: VAST credentials stay secret
- **WHEN** VAST endpoint and keys are derived from the s3cmd config for the service environment
- **THEN** they are passed through an env file or secret, and no log or console output shows the keys

### Requirement: All catalogue writes go through the service

Producers SHALL write ichthyolith records only through the service's
ichthyolith write routes, which validate payloads and registration, register
missing ROI child images idempotently, and partition by each fullframe's
registered SQL `instrument`. With DuckDB/Parquet the service SHALL run as a
single process. Readers MAY read the columnar store directly, read-only, with
the same deduplication rules.

#### Scenario: Invalid payload
- **WHEN** a `roi_state` payload fails validation against its record type
- **THEN** the write route rejects the whole batch with 422 and stores nothing

#### Scenario: Concurrent workers
- **WHEN** several workers write records at the same time
- **THEN** every record is persisted and no columnar table metadata is corrupted

#### Scenario: Direct read-only access
- **WHEN** an analysis job reads the Parquet root directly
- **THEN** it gets the same deduplicated rows as the read routes, and it never writes

### Requirement: Geometry has a dedicated idempotent write route

The service SHALL write mask geometry only through a geometry write route
that recomputes `mask_sha256` from
`coco_rle:v1|{ffid}|{x1}|{y1}|{x2}|{y2}|{rle}`. Writing a stored key with
identical content SHALL be a no-op, and with different content an error. A
`mask_state` naming an unstored `mask_sha256` SHALL be rejected.

#### Scenario: Checksum does not match content
- **WHEN** a geometry write supplies a `mask_sha256` that does not match its content
- **THEN** the write is rejected and nothing is stored

#### Scenario: Identical geometry rewritten
- **WHEN** geometry already stored is written again with identical content
- **THEN** the route succeeds and the stored row is unchanged

#### Scenario: Conflicting content for a key
- **WHEN** a geometry write names a stored `mask_sha256` with different content
- **THEN** the route rejects it and the stored row is unchanged

#### Scenario: Mask state before its geometry
- **WHEN** a `mask_state` names a `mask_sha256` with no stored geometry
- **THEN** the write is rejected

### Requirement: Marks are allocated by the service per revision_id

Producers SHALL fix each record's `revision_id` before the first attempt and
send records without marks. The service SHALL allocate the mark (`roi_mark`,
`roi_mask_mark`, or `publication_mark`) in SQL keyed by `revision_id`, scoped
by `(entity_id, obj_key, mark_kind)` where `obj_key` is `objid` for numbered
ROI mask states and `""` otherwise. A known `revision_id` SHALL get its
existing mark back.

#### Scenario: Retry keeps its mark
- **WHEN** a batch is resent with the same `revision_id`s after a timeout
- **THEN** each record receives the mark allocated on the first attempt, and no extra mark is consumed

#### Scenario: Concurrent writers do not collide
- **WHEN** two workers write new revisions for the same ROI at the same time
- **THEN** they receive different marks, and both records are stored

### Requirement: Schema provisioning is explicit

Columnar tables (index tables and `mask_geometry`) and SQL migrations SHALL be created by an explicit init step
that runs as a single process before serving. Service startup SHALL only
declare and verify tables. Startup SHALL fail with an actionable message when
a table or migration is missing.

#### Scenario: Plugin added without provisioning
- **WHEN** a release adds an index table and the service starts before the init step has run
- **THEN** startup fails and names the missing table and the init command

#### Scenario: Init never creates a VAST schema
- **WHEN** the init step runs with `IMPROV_DB_BACKEND=vastdb` and the configured schema does not exist
- **THEN** it fails, names the missing schema, and points to `scripts/vast-schema.py create`, without creating anything

#### Scenario: Init is repeatable
- **WHEN** the init step runs against an already provisioned catalogue
- **THEN** it changes nothing and exits successfully

### Requirement: Read routes for ichthyolith records

The service SHALL expose authenticated read routes, returning deduplicated
results, for:
- index rows by kind, filtered by entity, `ffid`, `ssid`, or `objid` (resolving `objid` via `object_link` first);
- current ROI states per entity and per `ffid` (excluding `deleted` and `retired` states);
- ROI and object numbers used per `ssid`;
- mask states per `(roiid|draft_id, objid)`;
- geometry by `mask_sha256`;
- registered models.

#### Scenario: Current ROI states of a fullframe
- **WHEN** a client asks for the current ROI states of an `ffid`
- **THEN** it receives one current row per active entity, active drafts included, chosen by the current-state rule and excluding `deleted` and `retired` states

#### Scenario: Object query includes reassigned ROIs
- **WHEN** an ROI was reassigned to `obj00290` via `object_link` and a client queries records for `obj00290`
- **THEN** the service resolves `obj00290`'s `roiid`s via `object_link` and includes that ROI's records even though historical rows hold its original `objid`

#### Scenario: Numbering history
- **WHEN** a client asks for the numbering history of an `ssid`
- **THEN** it receives every ROI and object number already used in that slide section

#### Scenario: Unknown geometry
- **WHEN** a client asks for a `mask_sha256` that is not stored
- **THEN** the route returns not-found, not an empty geometry

### Requirement: Token-authenticated access

Every write route and every ichthyolith read route SHALL require a bearer
token carrying the matching scope. Tokens SHALL be supplied to the service
and to clients through environment variables or container secrets, and SHALL
NOT be committed. Without a configured token the service SHALL refuse to
start.

#### Scenario: Missing token
- **WHEN** a request to a write or read route carries no valid token
- **THEN** it is rejected with 401 and nothing is written

#### Scenario: Development token
- **WHEN** a developer sets up the dev stack
- **THEN** a token is generated into an untracked env file that both the service and local workers read

### Requirement: Container image and compose fragment

The repository SHALL build the service image from a plain Dockerfile using
uv and the lock file, with no Nix required. It SHALL provide a compose
fragment with an init job and the API service. The fragment SHALL run under
podman compose for development and Docker Compose for production.

#### Scenario: Build without Nix
- **WHEN** the image is built on a host with Docker and no Nix
- **THEN** the build succeeds using only the repository and its lock file

#### Scenario: Health check
- **WHEN** the API container is running
- **THEN** a shallow health endpoint answers without touching the backends, and the compose fragment uses it

#### Scenario: Init before serve
- **WHEN** the stack starts
- **THEN** the init job completes before the API service starts
