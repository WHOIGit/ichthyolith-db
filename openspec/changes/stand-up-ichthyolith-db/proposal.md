# Proposal

## Why

ichthyoflow currently uses improv as an in-process library over a local
DuckDB/Parquet root. GPU workers, the orchestrator, and downstream readers now
all need the catalogue at the same time. That store is not safe for concurrent
writers, and production will use VAST Tables and PostgreSQL. The catalogue
therefore has to become one shared service that everything reaches over HTTP.

## What Changes

- New repo `ichthyolith-db` deploys improv's REST service as the
  ichthyolith catalogue. One service instance serves one VAST Tables
  schema; the schemas keep the names `ichthyolith-improv` and
  `ichthyolith-improv-dev`.
- **Backends.** The backend is chosen by configuration only.
  - Development: DuckDB/Parquet on local disk plus SQLite.
  - Pre-production testing: the VAST DB schema `ichthyolith-improv-dev` in
    bucket `paleofishes-db`, which already exists.
  - Production: VAST Tables (`IMPROV_DB_BACKEND=vastdb`), schema
    `ichthyolith-improv` in bucket `paleofishes-db`, plus PostgreSQL.
- **Single writer.** Every catalogue write goes through the service. Bulk
  readers may read the columnar store directly, read-only.
- **Owned by this repo:**
  - the persisted-record schemas, including the shared id, box, provenance and
    mask-reference types (ichthyoflow imports these; this repo never imports
    ichthyoflow);
  - id parsers for `ffid`, `roiid` and draft ids;
  - ichthyolith provenance plugins with their index tables;
  - the `mask_geometry` content table and its write route;
  - the service's own SQL database: fullframe registration, `object_link`, and
    mark allocation;
  - read routes for the plugin index tables (improv has no generic read);
  - an `IchthyolithImprovClient(ImprovClient)`, the only way ichthyoflow and
    its workers reach the catalogue and the registry;
  - the service container image and a compose fragment.
- **Plugins in the first release:** `roi_state` (drafts included),
  `mask_state` and `canonical_publication`.
  - `mask_features` and the morphotype kinds are still stored as envelopes but
    get no index table until their schemas settle.
- **`mask_geometry` stays out of the provenance log.** It is a content table
  keyed by `mask_sha256`, storing each RLE exactly once. Mask states reference
  it by `mask_sha256`.
- **Marks are allocated by the service.** The client fixes a `revision_id`
  before writing; the service allocates the mark for that `revision_id`, so a
  retry gets the same mark back and concurrent writers cannot collide.
- **Recipes.** Inference records carry the model reference, the options-only
  parameter hash and the tool versions as separate fields.
- **Development fixture.** The service accepts idempotent seeding through the
  client; ichthyoflow owns the fixture manifest and the seeding program.
- **Packaging.**
  - The base install holds the schemas and the client.
  - The `[service]` extra adds the server.
  - Images build from a plain Dockerfile with uv, because production hosts
    run Docker and may lack Nix.
  - Development runs with podman compose.
- **Auth** uses improv's bearer-token scopes. Tokens come from the environment
  or secrets, never from the repository.

## Capabilities

### New Capabilities

- `catalogue-records`: persisted-record schemas, shared types, id parsing,
  provenance kinds and their index projections, mask geometry content,
  recipes, deduplication and current-state rules.
- `catalogue-service`: the running service: backends, the single-writer
  rule, schema provisioning, mark allocation, read routes, auth, container
  image and compose fragment.
- `catalogue-client`: the Python client used by ichthyoflow, workers and
  readers: writes, typed reads, retry safety and dependency footprint.
- `fullframe-registry`: registration of sites, samples, slide sections and
  fullframes, `object_link` exceptions, and fixture seeding, in the service's
  own SQL database.

### Modified Capabilities

None. This repository has no existing specs.

## Impact

- **ichthyoflow** stops opening the columnar store and the SQLite registry
  itself, and talks to this service through `IchthyolithImprovClient`.
  - Its `stores/catalogue.py` and `stores/registry.py` move here or are
    replaced by client calls.
  - Its `schemas/catalogue.py` shared types are imported from here.
  - It no longer assigns marks; it fixes `revision_id`s.
  - This needs a follow-up ichthyoflow change.
- **New dependencies:** improv (git pin), with its `service` and `vastdb`
  extras in this repo's `[service]` extra, FastAPI,
  uvicorn, SQLAlchemy/Alembic, and PostgreSQL in production. amplify git pins
  must match improv's own.
- **Operations:** a long-running service with a one-shot init job (database
  migrations and columnar schema sync), health checks, and a token
  per environment.
- **ichthyoflow-deploy** includes this repo as a submodule, builds its image,
  and takes this repo's compose fragment as the reference service definition
  (included when podman-compose supports `include:`, otherwise copied with a
  pointer back). It runs ichthyoflow's seeding program against the dev stack.
- **Upstream improv:** the gaps found here are written up as PR proposals in
  `PR-PROPOSALS.md` on a `plugins-refactor` branch of improv
  (`~/Projects/ML/improv`).
