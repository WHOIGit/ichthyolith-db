# Design

## Context

See proposal.md for motivation. Constraints shaping the design:

- **improv as a library (today).** ichthyoflow already implements most of
  this in-process: `stores/catalogue.py` (plugins, index projections,
  dedup/current-state reads, `mask_geometry`) and `stores/registry.py` (a
  SQLAlchemy registry of sites, samples, slide sections, fullframes,
  operations and the review ledger). The rules are written up in ichthyoflow's
  `define-pipeline-data-contracts` change and `design/ROI-DB.md`.
- **improv's service** (pinned commit `8f24454`) is a FastAPI app built by
  `create_app(config)`. Relevant details:
  - Plugins and id parsers are chosen by name from static dicts
    (`PLUGIN_REGISTRY` and `PARSER_REGISTRY` in `improv.config`). There is no
    entry-point discovery.
  - Startup only declares and verifies tables; `improv schema sync` creates
    them, and Alembic owns improv's OLTP schema.
  - Writes are generic provenance routes
    (`POST /images/{id}/provenance`, `/images/provenance/batch`); the service
    runs the matching plugin's `extract_index_record`.
  - There is no generic read for plugin index tables.
  - Auth is a single static bearer token granting all scopes, with a
    swappable verifier.
- **Concurrency.** amplify-db-utils' DuckDB/Parquet store is documented as
  unsafe for concurrent writers. Appends use UUID filenames, but the table
  registry and partition overwrites are not locked.
- **Partitioning.** improv partitions by (`instrument`, `year`, `month`), taken
  from an id parser or an instrument hint. Ichthyolith ids carry no
  acquisition time.
- **VAST DB.** The dev schema `ichthyolith-improv-dev` exists in bucket
  `paleofishes-db`. A probe (`SCRATCH/vastdb_probe_2026-12-03`) connected with
  `vastdb.connect(endpoint, access, secret)` using the endpoint and keys from
  the s3cmd config `~/s3cfg/sa-paleofishes.s3cfg`, and listed schemas with
  `tx.bucket(...).schemas()`.

## Goals / Non-Goals

**Goals:**
- **One deployable catalogue service** whose record shapes and read semantics
  match what ichthyoflow does in-process today, so moving ichthyoflow onto it
  is mechanical.
- **Same code in development and production;** only the backend
  configuration differs.
- **A client light enough** for GPU worker images.

**Non-Goals:**
- **Orchestration state stays in ichthyoflow.** Operations, Label Studio
  dispatch and the import ledger are Prefect-side bookkeeping.
- **No mask decoding or rendering here,** and no pycocotools dependency.
- **No index tables for `mask_features` or the morphotype kinds yet.**
- **No per-client tokens or token issuance;** that's improv's planned
  per-client token verifier.
- **No ichthyoflow migration.** That's a follow-up change in ichthyoflow.
- **No seeding program here.** ichthyoflow owns the fixture manifest and the
  seeding program; this repo only makes seeding through the client safe.

## Decisions

### 1. Wrap improv's app instead of forking it

The repo builds its own ASGI app.
- It registers the ichthyolith plugin and parser factories into improv's
  registries before calling `load_config()`.
- It calls `create_app(config)`.
- It mounts an `/ichthyolith` router with write routes, read routes and
  registry routes.

Its own CLI (`ichthyolith-db init`) runs improv's Alembic upgrade, then the
service's own migrations, then `create_service_tables` with the ichthyolith
plugins, then creates the `mask_geometry` table. `improv schema sync` can't
see our plugins, which is why we need our own command.

*Alternatives:*
- Fork improv. Rejected: every improv fix becomes a merge.
- Contribute entry-point plugin discovery upstream. Preferable long-term and
  written up as a PR proposal (see "Upstream improv gaps"), but not blocking:
  registry injection is about 10 lines and can be dropped when upstream
  supports it.

### 2. Ichthyolith write routes in front of improv's ingest

Clients write through `/ichthyolith/records/{kind}` (batch). The route does
four things:
1. Validates each payload against its typed record.
2. Checks `ffid` registration.
3. Allocates marks for the batch's `revision_id`s (Decision 5).
4. Builds envelopes and calls improv's `ImageService.ingest_provenance`,
   which writes the envelopes and index rows.

improv's generic provenance routes stay mounted for improv's own kinds, but
the client never uses them for ichthyolith kinds.

*Alternative:* plugins validate inside `extract_index_record`. That covers
payload shape but can't consult the registry or reject before the envelope is
written, because improv writes the envelope first.

### 3. Minimal indexed kinds: `roi_state`, `mask_state`, `canonical_publication`

These have producers in the current build (Process A, Process B1
segmentation, and canonical publishing) and settled schemas. `mask_features`
(open vocabulary) and the morphotype kinds (taxonomy modules pending) are
stored as plain envelopes. improv stores envelopes of unindexed kinds, so
nothing is lost; their index tables come in a later change.

### 4. `mask_geometry` is a content table, not a provenance kind

Geometry is content, not an event, so it stays out of the provenance log, as
in ichthyoflow's `ROI-DB.md`. It is an amplify-db-utils table in the same
columnar store, created by `init`, with one row per `mask_sha256`: `ffid`,
`site`, `ssid`, `mbox` (`x1`, `y1`, `x2`, `y2`), `rle`, `encoding`
(`coco_rle:v1`), `area_px` and `mask_hash`. The RLE is stored exactly once.

It is written only by `/ichthyolith/geometry` (batch):
- The route recomputes `mask_sha256` from
  `coco_rle:v1|{ffid}|{x1}|{y1}|{x2}|{y2}|{rle}` and rejects a mismatch.
- A key already stored with identical content is a no-op.
- A key stored with different content (possible only through a different
  encoding or a bug) is an error, and nothing is written.
- Two concurrent identical writes may both append; reads deduplicate on the
  full row, so readers still see one row.

`mask_state` envelopes reference geometry by `mask_sha256` and never copy it.
The route rejects a `mask_state` whose `mask_sha256` is not stored.

*Alternative:* geometry as a provenance kind keyed by `ffid`, reusing
improv's write path. Rejected: the RLE would be stored twice (envelope and
index row).

### 5. The service allocates marks, keyed by `revision_id`

The client fixes a `revision_id` (and every other payload field) before the
first attempt and sends records without marks. The write route allocates each
mark in the service's SQL database, in a `mark_allocation` table with unique
(`revision_id`) and unique (`entity_id`, `obj_key`, `mark_kind`, `mark`),
inside one transaction:
- `obj_key` is `objid` for `mask_state` on a numbered ROI, and `""` (empty
  string, never SQL `NULL`, because `NULL != NULL` in standard `UNIQUE`
  constraints) for `roi_state`, `canonical_publication`, and `mask_state` on
  drafts;
- a `revision_id` already allocated gets its existing mark back, so a retry
  rebuilds byte-identical envelopes, which then deduplicate;
- otherwise the next mark is max + 1 for that `(entity_id, obj_key, mark_kind)`.

The SQL unique constraints make concurrent writers safe on SQLite and
PostgreSQL alike, independent of the columnar backend. `mark_kind` covers
`roi_mark`, `roi_mask_mark`, and `publication_mark`. Because each `mask_state`
envelope covers a single `(entity_id, objid)` pair, every indexed envelope
projects to exactly one index row and works directly with improv's
`extract_index_record`.

*Alternative:* clients choose marks and reads report collisions. Rejected:
it leaves the conflict for a reader to resolve.

### 6. Shared types move here; ichthyoflow imports them

The persisted types move from ichthyoflow's `schemas/catalogue.py`:
`Identifier`, `Checksum`, `BoundingBox`, the enums, the identities,
`ProcessingProvenance`, `MarkedRevision`, `RoiStateRef` and
`CanonicalPublication`. With them come the index row schemas, the id
regexes (`ffid`, `roiid`, draft), and `roi_coords` encoding/decoding (needed
to parse draft ids into boxes).

The dependency points one way only: ichthyoflow → ichthyolith-db. Process
contracts (`RoiDetectionRequest`, `MaskSegmentationRequest`, …) stay in
ichthyoflow.

### 7. Recipe fields are separate flat columns

Inference envelopes carry their full resolved options dict in `data` and
project their recipe into flat string columns on the index tables (avoiding
nested struct types in VAST Tables):
- `model_name` and `model_sha256` (from `model_ref`, resolving to a registered
  row in the SQL `model` table; single model files only, no directory exports);
- `inference_parameter_hash`: nullable canonical SHA-256 of the resolved
  options only (RFC 8785, no versions), for fast index-level filtering without
  scanning envelope JSON;
- `tool_versions`: JSON string of producing tool and library versions (for
  example `sam2plus` version and SAM2 commit).

The catalogue stores these values; producers compute them.

### 8. Package layout and footprint

- **Base install:** the record types, id parsing and
  `IchthyolithImprovClient`.
- **`[service]` extra:** the app, plugins (server side), the SQL ORM and
  migrations, CLI, FastAPI, uvicorn and Alembic.
- Subclassing `ImprovClient` makes the base install depend on improv, whose
  base dependencies include pyarrow and the amplify packages. This footprint
  is accepted. (`pyproject.toml` temporarily pins `improv[db]` in base
  dependencies until `ichthyoflow` declares `sqlalchemy` directly for its own
  operational ledgers; move SQLAlchemy/`psycopg2-binary` to `[service]` then.)

amplify git pins must match improv's. uv sources and the lock file enforce
that.

### 9. The service owns its SQL database

These tables are ported from ichthyoflow's `Registry`: site, sample, slide
section, fullframe and `object_link`, plus the new `mark_allocation`,
`instrument`, and `imaging_configuration` tables that fullframes reference:
- **`instrument`**: `instrument_id` (PK, canonical name used for Improv
  partitioning), `institute`, `model`, `notes`.
- **`imaging_configuration`**: `config_id` (PK, `"{instrument_id}__{zoom}"`),
  `instrument_id` (FK → `instrument`), `zoom`, `pixel_size_um` (nominal pixel
  size in µm, nullable for uncalibrated setups), `fov_width_mm`,
  `fov_height_mm`, `notes`; unique on `(instrument_id, zoom)`.
- **`fullframe`** references `instrument_id` and `imaging_configuration_id`
  (matching `instrument_id` and `zoom`), and keeps an optional per-fullframe
  `pixel_size_um` override (e.g., parsed from Hull Lab raw XML sidecars);
  when omitted on registration, `pixel_size_um` defaults to
  `imaging_configuration.pixel_size_um`.
- Known instruments and calibrated configurations (below) are committed as
  reference data in `ichthyolith-db` and upserted idempotently by
  `ichthyolith-db init`, so fresh dev and production databases can register
  fullframes immediately.

#### Calibrated instruments and nominal pixel sizes (µm/px)

Sources: `docs/reference/VHX-7000_Pixel_and_Stitch_Size.pdf` (VHX-7100
column, used by WHOI and Yale Keyence), `docs/reference/VHX Pixel Size
Chart.pdf` (`VH-Z20R/Z20T or VH-Z20UR/Z20UT`, standard 1600×1200, used by
Harvard Keyence), and
`SCRATCH/ichthyolith_imagery_migration_v2/ffids-vanadium_v6.csv`.

| `instrument_id` | `institute` | `model` | `zoom` | `pixel_size_um` | `fov_width_mm` | `fov_height_mm` | Notes |
|---|---|---|---|---:|---:|---:|---|
| `whoi_keyence` | WHOI | Keyence VHX-7000 (VHX-7100) | `Z20` | 5.2 | 15.0 | — | VHX-7100 chart |
| `whoi_keyence` | WHOI | Keyence VHX-7000 (VHX-7100) | `Z30` | 3.5 | 10.0 | — | VHX-7100 chart |
| `whoi_keyence` | WHOI | Keyence VHX-7000 (VHX-7100) | `Z40` | 2.6 | 7.5 | — | VHX-7100 chart |
| `whoi_keyence` | WHOI | Keyence VHX-7000 (VHX-7100) | `Z50` | 2.1 | 6.0 | — | VHX-7100 chart |
| `whoi_keyence` | WHOI | Keyence VHX-7000 (VHX-7100) | `Z80` | 1.3 | 3.75 | — | VHX-7100 chart |
| `whoi_keyence` | WHOI | Keyence VHX-7000 (VHX-7100) | `Z100` | 1.04 | 3.0 | — | VHX-7100 chart |
| `whoi_keyence` | WHOI | Keyence VHX-7000 (VHX-7100) | `Z150` | 0.69 | 2.0 | — | VHX-7100 chart |
| `whoi_keyence` | WHOI | Keyence VHX-7000 (VHX-7100) | `Z200` | 0.52 | 1.5 | — | VHX-7100 chart |
| `whoi_keyence` | WHOI | Keyence VHX-7000 (VHX-7100) | `Z300` | 0.35 | 1.0 | — | VHX-7100 chart |
| `whoi_keyence` | WHOI | Keyence VHX-7000 (VHX-7100) | `Z400` | 0.26 | 0.75 | — | VHX-7100 chart |
| `whoi_keyence` | WHOI | Keyence VHX-7000 (VHX-7100) | `Z500` | 0.208 | 0.6 | — | VHX-7100 chart |
| `whoi_keyence` | WHOI | Keyence VHX-7000 (VHX-7100) | `Z700` | 0.149 | 0.428 | — | VHX-7100 chart |
| `whoi_keyence` | WHOI | Keyence VHX-7000 (VHX-7100) | `Z1000` | 0.104 | 0.3 | — | VHX-7100 chart |
| `whoi_keyence` | WHOI | Keyence VHX-7000 (VHX-7100) | `Z1500` | 0.069 | 0.2 | — | VHX-7100 chart |
| `whoi_keyence` | WHOI | Keyence VHX-7000 (VHX-7100) | `Z2000` | 0.052 | 0.15 | — | VHX-7100 chart |
| `whoi_keyence` | WHOI | Keyence VHX-7000 (VHX-7100) | `Z2500` | 0.0417 | 0.12 | — | VHX-7100 chart |
| `whoi_keyence` | WHOI | Keyence VHX-7000 (VHX-7100) | `Z4000` | 0.0260 | 0.075 | — | VHX-7100 chart |
| `whoi_keyence` | WHOI | Keyence VHX-7000 (VHX-7100) | `Z5000` | 0.0208 | 0.06 | — | VHX-7100 chart |
| `whoi_keyence` | WHOI | Keyence VHX-7000 (VHX-7100) | `Z6000` | 0.0174 | 0.05 | — | VHX-7100 chart |
| `yale_keyence` | Yale | Keyence VHX-7000 (VHX-7100) | `Z20`–`Z6000` | *(same VHX-7100 values as `whoi_keyence`)* | | | Yale/Peabody ESC VHX-7100 |
| `harvard_keyence` | Harvard | Keyence VHX (`VH-Z20R/Z20T` or `VH-Z20UR/Z20UT`) | `Z20` | 9.525 | 15.24 | 11.40 | 1600×1200 standard |
| `harvard_keyence` | Harvard | Keyence VHX (`VH-Z20R/Z20T` or `VH-Z20UR/Z20UT`) | `Z30` | 6.35 | 10.16 | 7.60 | 1600×1200 standard |
| `harvard_keyence` | Harvard | Keyence VHX (`VH-Z20R/Z20T` or `VH-Z20UR/Z20UT`) | `Z50` | 3.825 | 6.10 | 4.56 | 1600×1200 standard |
| `harvard_keyence` | Harvard | Keyence VHX (`VH-Z20R/Z20T` or `VH-Z20UR/Z20UT`) | `Z100` | 1.906 | 3.05 | 2.28 | 1600×1200 standard |
| `harvard_keyence` | Harvard | Keyence VHX (`VH-Z20R/Z20T` or `VH-Z20UR/Z20UT`) | `Z150` | 1.269 | 2.03 | 1.52 | 1600×1200 standard |
| `harvard_keyence` | Harvard | Keyence VHX (`VH-Z20R/Z20T` or `VH-Z20UR/Z20UT`) | `Z200` | 0.95 | 1.52 | 1.14 | 1600×1200 standard |
| `yale_hull-lab-imaging` | Yale | Hull Lab Imaging System | `X5` | 0.95 | — | — | Nominal default; actual per-image pixel size lives in raw XML sidecars and overrides `Fullframe.pixel_size_um` when parsed |
| `birmingham_keyence` | University of Birmingham | Keyence (camera/lens TBD) | *(TBD)* | *(null)* | — | — | Registered instrument placeholder; zooms/pixel sizes to be filled once confirmed |

- A `model` table registers the model files under `s3://paleofishes/models/`
  (file name, SHA-256, size, S3 key, task, framework, notes, retired flag).
  The bytes stay in S3; a row is added when a model is uploaded. Inference
  records must name a registered model, so a `model_ref` always resolves.
- Same database as improv's OLTP tables, with a separate Alembic version table
  (`ichthyolith_alembic_version`) so the two migration histories never
  interfere.
- improv's own `samples` and `instruments` are not reused for ichthyolith
  sample identity or instruments. Their semantics (IFCB-oriented samples) don't match
  site → sample → slide section.
- An improv image record is written per fullframe and per ROI, drafts
  included (under the draft id); record write routes register missing ROI
  child-image records idempotently.
- ichthyoflow and its workers reach these tables only through
  `IchthyolithImprovClient`, never with their own database connection.

### 10. Partitioning: registered instrument plus `recorded_at`

The ichthyolith parser returns no timestamp (ids have none). Write routes look
up each record's `instrument` from the registered `Fullframe` row in SQL
(e.g., `whoi_keyence`, `harvard_keyence`, `yale_keyence`, `birmingham_keyence`,
`yale_hull-lab-imaging`) and group envelopes by instrument when calling improv's
batch ingest, so improv partitions by (`instrument`, year and month of the
envelope's `recorded_at`). This works with improv's single-instrument batch
rule without forcing clients to track or split batches by instrument. The
`mask_geometry` table is partitioned by `site`.

### 11. Backends and schemas

| Environment | Columnar | SQL |
|---|---|---|
| Development | DuckDB/Parquet on `./vols/` | SQLite on `./vols/` |
| Pre-production | VAST DB, bucket `paleofishes-db`, schema `ichthyolith-improv-dev` | PostgreSQL (or SQLite for a quick check) |
| Production | VAST DB, bucket `paleofishes-db`, schema `ichthyolith-improv` | PostgreSQL |

VAST credentials reach the service as improv's `IMPROV_VASTDB_*` variables
from an env file or secret. A helper may derive them from the s3cmd config
(endpoint from `host_base`, keys from `access_key`/`secret_key`) and must
never print the keys.

### 12. Fixture seeding

ichthyoflow's seeding program uses only the client: it registers sites,
samples, slide sections and fullframes, then writes any existing ROI states
(verified, AutoMorph) as ordinary records. Registration is idempotent, records carry fixed
`revision_id`s, and envelopes deduplicate, so re-running a seed is a no-op.
The fixture manifest (a handful of fullframes: some with verified ROIs, some
also with AutoMorph ROIs, some with none, and the large
`D016A__ODP-1209__C_11H_3W_130-132cm__N1of2_Z200`) lives in ichthyoflow.

### 13. Runtime topology

- **Development** (podman compose):
  - an `init` one-shot followed by `api`;
  - uvicorn with **one worker**, DuckDB/Parquet and SQLite on a bind-mounted
    `./vols/`;
  - a token generated into an untracked `.env` by `scripts/dev-token`.
- **Production** (Docker Compose):
  - the same image with VAST Tables and PostgreSQL;
  - several uvicorn workers are allowed, because VAST transactions are
    per-call and marks are allocated in PostgreSQL;
  - the token comes from a Docker secret or an env file outside the repo.
- Health checks use improv's shallow `/healthz`.

## Upstream improv gaps

The service works around these gaps (Decisions 1, 2, 8 and 13). They are being
written up as upstream PR proposals in `PR-PROPOSALS.md` on a
`plugins-refactor` branch of improv (`~/Projects/ML/improv`):
- plugins and id parsers come from static registries with no entry-point
  discovery, and `improv schema sync` can't see external plugins;
- there is no generic read route for plugin index tables;
- the generic provenance write stores the envelope before plugins run, so
  domain validation can't reject first;
- `ImprovClient` has no provenance write or read helpers;
- auth is one static token with all scopes.

## Risks / Trade-offs

- [Thread-concurrent appends inside the single dev process] → Appends write
  unique files, and table creation happens only in `init`, so the remaining
  risk is low. This needs to be verified with a concurrent-write test (task
  4.5).
- [Concurrent identical geometry writes append duplicate rows] → Harmless:
  reads deduplicate on the full row (Decision 4).
- [Mark allocation and the envelope write are not one transaction] → A crash
  between them leaves an allocated, unused mark. The retry reuses it via the
  `revision_id`, so no gap or duplicate results; an abandoned revision only
  leaves a gap in mark numbers, which readers tolerate.
- [The static token grants all scopes to every client] → Accepted for now;
  workers and readers share one token per environment until improv's
  per-client token verifier lands.
- [improv internals used (`ImageService`, registries) may change between
  pins] → Pin improv, cover the wrapper with integration tests, and bump
  deliberately.
- [Behaviour diverges between the DuckDB and VAST backends] → Run the
  integration suite against `ichthyolith-improv-dev` before production
  (task 6.3).

## Migration Plan

1. Build this repo with the development backends and port ichthyoflow's
   catalogue and registry tests here.
2. In a follow-up ichthyoflow change, switch ichthyoflow from in-process
   stores to the client. Existing local Parquet and SQLite data are
   development-only and can be rebuilt by re-seeding the fixture.
3. Run `init` and the integration suite against `ichthyolith-improv-dev`,
   then create the production VAST schema `ichthyolith-improv` with
   `scripts/vast-schema.py create` and provision it alongside PostgreSQL.

Rollback: ichthyoflow keeps its in-process stores until step 2 lands.

## Open Questions

- Write/admin routes and CLI commands for registering/retiring rows in `model`
  (and adding future instruments or imaging configurations beyond the seeded
  reference catalog) still need to be specified.
