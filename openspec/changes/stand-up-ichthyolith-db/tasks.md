# Tasks

## 1. Repository scaffold

- [ ] 1.1 Add `flake.nix` (Python 3.12, uv, `UV_PYTHON`, `UV_PYTHON_DOWNLOADS=never`, `uv sync --all-extras`), `pyproject.toml` (base and `[service]` extra; the improv git pin, which ichthyoflow now gets through this package; amplify pins matching improv's), `.gitignore` (`.venv`, `vols/`, `.env`) and README. Verify: `uv lock` resolves, and `nix develop -c python -c "import ichthyolith_db"` succeeds.
- [ ] 1.2 Add pytest configuration and an empty suite running under `uv run pytest`. Verify: the suite exits 0.

## 2. Record types and id parsing (catalogue-records)

- [ ] 2.1 Move the shared types from ichthyoflow's `schemas/catalogue.py`: identifiers, checksum, box, enums (including `CatalogueAction.RETIRED`), identities, provenance, marked revision, `RoiStateRef`, and `CanonicalPublication` (adding `publication_mark`, `action`, margin, `margin_mode` in `pixels`/`box_hwavg_fraction`/`mask_hwavg_fraction`, resolved pixels, and the final crop box). Verify: ichthyoflow's catalogue schema tests pass, ported here.
- [ ] 2.2 Add id parsing for `ffid` (including `_fa{n}` before the zoom, and `Z`/`X` zooms), `roiid`, and draft ids, plus `roi_coords` encoding/decoding (16 lowercase hex digits, 0–65535 px). Verify: tests for the spec scenarios, including malformed ids and invalid draft boxes.
- [ ] 2.3 Add index row schemas for `roi_state`, `mask_state` (one row per `(entity_id, objid)` envelope), and `canonical_publication` (with `publication_mark` and `action`), with the common columns and flat recipe columns (`model_name`, `model_sha256`, `inference_parameter_hash`, `tool_versions`). Verify: a schema test checks the common columns on every index schema, and that human rows carry null recipes.
- [ ] 2.4 Add the `mask_geometry` content-table schema (`mask_sha256`, `ffid`, `site`, `ssid`, mbox, `rle`, `encoding`, `area_px`, `mask_hash`; partitioned by `site`). Verify: a schema test, and that no provenance kind named `mask_geometry` is registered.
- [ ] 2.5 Add the dedup and current-state functions (human rows preferred, highest mark; scoped per `entity_id` for `roi_state`/`canonical_publication` and per `(entity_id, objid)` for `mask_state`; `current_roi_states` excludes `deleted` and `retired`). Verify: tests for retry collapse, changed-payload kept, human over later inference, multi-object mask streams, draft masks, and retired/deleted exclusion.

## 3. Service SQL database (fullframe-registry)

- [ ] 3.1 Port the site, sample, slide-section and fullframe ORM from ichthyoflow's `stores/registry.py`, add `instrument` (`instrument_id`, `institute`, `microscope_model`, `notes`) and `imaging_configuration` (`config_id`, `instrument_id`, `zoom`, `pixel_size_um`, `fov_width_mm`, `fov_height_mm`, `notes`; unique `(instrument_id, zoom)`) referenced by fullframes (with optional per-fullframe `pixel_size_um` override falling back to `imaging_configuration.pixel_size_um`), add the ML `model` table (unique SHA-256; retired flag), and add `object_link` (current uniqueness on `(roiid, objid, kind)`, partial unique on `(roiid)` for `reassigned` and `(objid)` for `canonical`) and `mark_allocation` (unique `revision_id`; unique `(entity_id, obj_key, mark_kind, mark)` with `obj_key = objid or ""`), all under a separate Alembic version table. Verify: migrations upgrade on SQLite and PostgreSQL, and a second upgrade is a no-op.
- [ ] 3.2 Add the committed calibration reference data (`VHX-7100` for `whoi_keyence`/`yale_keyence`, `VH-Z20R/Z20T or VH-Z20UR/Z20UT` for `harvard_keyence`, `0.95` µm nominal for `yale_hull-lab-imaging` `X5`, plus `birmingham_keyence` placeholder), idempotent seeding of those reference rows, the registration rules (lineage, instrument/imaging-configuration/zoom consistency, nominal `pixel_size_um` inheritance with per-fullframe override, idempotent re-registration), and the `object_link` rules (same `ssid`, unique `(roiid, objid, kind)`, one current `reassigned` per `roiid`, one current `canonical` per `objid` with supersession). Verify: tests for each spec scenario, including VHX-7100 vs Harvard `Z200` pixel sizes (`0.52` vs `0.95`), Hull Lab XML override, and a reassigned ROI also linked as canonical.
- [ ] 3.3 Add mark allocation keyed by `revision_id` and scoped by `(entity_id, obj_key, mark_kind)` covering `roi_mark`, `roi_mask_mark`, and `publication_mark`. Verify: a retried `revision_id` returns its first mark; draft masks (`obj_key=""`) and multi-object masks get independent marks; two concurrent allocations for one scope get different marks on SQLite and PostgreSQL.

## 4. Service (catalogue-service)

- [ ] 4.1 Add the plugins (`ProvenancePlugin`) for the three indexed kinds and the ichthyolith id parser (using each fullframe's registered SQL `instrument`, partitioning by `recorded_at` year and month), registered into improv's registries by the package's app factory. Verify: `service_tables()` lists the three index tables, and envelopes for two different instruments land in their respective `(instrument, year, month)` partitions.
- [ ] 4.2 Add the `ichthyolith-db init` CLI: improv Alembic upgrade, the service's own migrations, idempotent upsert of the committed `instrument` and `imaging_configuration` calibration rows, `create_service_tables`, then the `mask_geometry` table, in that order. Verify: running it twice against fresh dev backends succeeds both times, and startup without it fails, naming the missing table.
- [ ] 4.3 Add the `/ichthyolith` record write routes: batch records per kind with typed validation, registration check, instrument lookup and per-instrument grouping, mark allocation, idempotent ROI child-image registration, registry writes, and `/ichthyolith/models` register/retire routes (exposed via the `ichthyolith-db model register`/`retire`/`list` CLI helper). All require the write scope. Verify: API tests for invalid payload (422, nothing stored), unregistered `ffid`, a `mask_state` with unstored geometry, model register/retire round-trip, retry keeping its marks, and 401 without a token.
- [ ] 4.4 Add the geometry write route: recompute `mask_sha256`, no-op on identical content, error on conflicting content. Verify: API tests for checksum mismatch, identical rewrite and conflicting content, and that an RLE is stored once however many `mask_state` rows reference it.
- [ ] 4.5 Add a concurrent-write test: several threads and two client processes append records and geometry against the dev backend. Verify: all records are readable exactly once, marks are unique per entity, and the table metadata is intact.
- [ ] 4.6 Add the read routes (index rows by kind and filter, current ROI states per entity and `ffid`, numbering history per `ssid`, mask states, geometry, registered models), all deduplicated and requiring the read scope. Verify: API tests for each spec scenario, including not-found geometry.
- [ ] 4.7 Add a direct read-only reader for the Parquet root that applies the same dedup rules. Verify: it returns the same rows as the read routes for a seeded catalogue.

## 5. Client (catalogue-client)

- [ ] 5.1 Add `IchthyolithImprovClient(ImprovClient)` with typed batch writes (no marks; allocated marks returned), geometry, registry writes, and typed reads, configured from arguments or `ICHTHYOLITH_DB_URL` / `ICHTHYOLITH_DB_TOKEN` (the service itself reads the same token as `IMPROV_API_TOKEN`). Verify: client tests against an in-process app.
- [ ] 5.2 Add bounded retries (connection errors, timeouts, 5xx) that resend identical bytes, with no retry on 4xx. Verify: a test injects a timeout after a successful write and finds one record with its first mark.
- [ ] 5.3 Check the base install's footprint (moving `improv[db]` SQLAlchemy/`psycopg2-binary` to `[service]` once `ichthyoflow` declares `sqlalchemy` directly). Verify: in a fresh venv, `uv pip install .` followed by `import ichthyolith_db.client` works, and `fastapi`/`uvicorn`/`alembic` are absent.

## 6. Container, compose and backends

- [ ] 6.1 Add a Dockerfile (uv, `uv sync --frozen --extra service`, no Nix, standalone `ichthyolith-db/` build context) whose entrypoint can run `init` or `api`. Verify: `docker build` succeeds on a host without Nix (or with `podman build` locally).
- [ ] 6.2 Add the compose fragment, the reference service definition that ichthyoflow-deploy includes or copies (`init` one-shot, then `api` with one uvicorn worker on dev backends, bind-mounted `./vols/`, health check on `/healthz`) and `scripts/dev-token`, which writes a token into an untracked `.env` (supporting a target path argument so `ichthyoflow-deploy` can call it directly, setting both `IMPROV_API_TOKEN` and `ICHTHYOLITH_DB_TOKEN`). Verify: `podman compose up` brings `api` healthy and a client round-trip works.
- [ ] 6.3 Add `scripts/vast-env`, which derives `IMPROV_VASTDB_*` from an s3cmd config into an untracked env file without printing keys, and run `init` plus the integration suite against bucket `paleofishes-db`, schema `ichthyolith-improv-dev`. Verify: the suite passes against VAST, and the script's output contains no key material.
- [x] 6.3a Add `scripts/vast-schema.py` (self-contained uv script; `list`, `tables`, `create` with confirmation, no delete; credentials from an s3cmd config, never printed) for creating VAST schemas by hand, since `init` never creates one. Verify: `list`, `tables` and an idempotent `create` of the existing dev schema work against VAST.
- [ ] 6.4 Document the production configuration (schema `ichthyolith-improv`, PostgreSQL, worker count, token from a secret). Verify: README section reviewed.

## 7. Fixture seeding

- [ ] 7.1 Add an integration test that seeds a small manifest-shaped fixture through the client the way ichthyoflow's seeding program does (registrations, then ROI states with fixed `revision_id`s). Verify: the catalogue matches the fixture (including a fullframe as large as `D016A__ODP-1209__C_11H_3W_130-132cm__N1of2_Z200`), and a second seed adds nothing.

## Workflow follow-up

- Follow-up ichthyoflow change: import types from this package, replace `stores/catalogue.py` and `stores/registry.py` with `IchthyolithImprovClient` calls, stop assigning marks, define the fixture manifest, and update `ROI-DB.md` (registry location, mark allocation, recipe columns).
- Upstream improv PR proposals (`PR-PROPOSALS.md` on improv's `plugins-refactor` branch): entry-point plugin and parser discovery, plugin index read routes, validate-before-write hooks, provenance helpers in `ImprovClient`, per-client tokens. Drop the registry injection once discovery lands.
