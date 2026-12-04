# ichthyolith-db

The ichthyolith catalogue service: `improv`'s REST service configured with the
ichthyolith plugins, ID parser, SQL registry, and `/ichthyolith` routes, plus
`IchthyolithImprovClient` and the persisted-record schemas that `ichthyoflow`
imports.

- Backends are chosen by configuration: DuckDB/Parquet + SQLite in development,
  VAST Tables + PostgreSQL in production.
- All catalogue writes go through the service: fullframe registry, calibration
  reference data, ML model registry, exceptional `object_link` rows, mark
  allocation, provenance envelopes with ichthyolith plugins, and `mask_geometry`.
- This repo never imports `ichthyoflow`.

## Development setup

```bash
# Enter NixOS dev shell (syncs .venv with --all-extras)
nix develop

# Run test suite
uv run pytest

# Generate a local dev token into untracked .env
./scripts/dev-token

# Start local dev service (init one-shot + single-worker API on ./vols/)
podman compose up --build
```

## CLI

```bash
# Provision OLTP migrations (improv + ichthyolith-db), calibration data, and columnar tables
ichthyolith-db init

# Manage registered ML models via authenticated HTTP routes (uses ICHTHYOLITH_DB_URL / ICHTHYOLITH_DB_TOKEN)
ichthyolith-db model register --file /path/to/yolo26s.pt --s3-key models/yolo26s.pt --task detector --framework ultralytics
ichthyolith-db model list [--task detector] [--include-retired]
ichthyolith-db model retire <sha256>
```

## Client usage

```python
from ichthyolith_db import IchthyolithImprovClient

# Reads ICHTHYOLITH_DB_URL and ICHTHYOLITH_DB_TOKEN from environment
with IchthyolithImprovClient() as client:
    ff = client.get_fullframe("105__ODP-886__C_7H_5W_65-68cm__N2of3_Z200")
```

## Associated repos

- [improv](https://github.com/WHOIGit/improv): the image-provenance framework this
  service is built on
- [ichthyoflow](https://github.com/WHOIGit/ichthyoflow): the Prefect pipeline,
  the main client of this service
- [ichthyoflow-deploy](https://github.com/WHOIGit/ichthyoflow-deploy): builds this
  service's image and runs it in the dev and production stacks
