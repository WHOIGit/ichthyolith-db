# ichthyolith-db

The ichthyolith catalogue service: improv's REST service configured for
ichthyolith imagery, plus `IchthyolithImprovClient` and the persisted-record
schemas that ichthyoflow imports.

- Backends are chosen by configuration: DuckDB/Parquet + SQLite in development,
  VAST Tables + PostgreSQL in production.
- All catalogue writes go through the service: fullframe registry, mark
  allocation, provenance with ichthyolith plugins, and mask geometry.
- This repo never imports ichthyoflow.

Nothing is implemented yet. The requirements are in
[`openspec/changes/stand-up-ichthyolith-db/`](openspec/changes/stand-up-ichthyolith-db/).

## Associated repos

- [improv](https://github.com/WHOIGit/improv): the image-provenance framework this
  service is built on
- [ichthyoflow](https://github.com/WHOIGit/ichthyoflow): the Prefect pipeline,
  the main client of this service
- [ichthyoflow-deploy](https://github.com/WHOIGit/ichthyoflow-deploy): builds this
  service's image and runs it in the dev and production stacks
