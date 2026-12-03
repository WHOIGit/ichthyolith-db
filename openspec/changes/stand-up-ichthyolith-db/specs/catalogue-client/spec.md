# Spec Delta

## Purpose

Give ichthyoflow, its workers and downstream readers one Python client for the
catalogue service. The client writes records safely under retries and returns
typed records for reads.

## ADDED Requirements

### Requirement: Client covers ichthyolith writes

`IchthyolithImprovClient` SHALL extend improv's `ImprovClient` with:
- single and batch provenance writes for every ichthyolith kind;
- geometry writes;
- ROI child-image registration;
- fullframe registration and `object_link` writes.

It SHALL be the only path from ichthyoflow and its workers to the catalogue
and registry. Writes SHALL send typed records unchanged, with `revision_id`
and every payload field fixed before the first attempt and no mark.

#### Scenario: Batch of ROI states
- **WHEN** a worker writes the ROI states of one fullframe as a batch
- **THEN** the service stores them in one request, along with their index rows

#### Scenario: Marks come from the service
- **WHEN** a worker writes new ROI states
- **THEN** it sends `revision_id`s without marks and receives the allocated marks in the response

#### Scenario: Batch spans one instrument
- **WHEN** a batch would mix records for different instruments
- **THEN** the client rejects it before sending

### Requirement: Writes are safe to retry

The client SHALL retry transient failures (connection errors, timeouts and
5xx) a bounded number of times, resending identical bytes. It SHALL NOT
retry 4xx responses. A retry SHALL never alter a payload, including
timestamps and `revision_id`s.

#### Scenario: Timeout after the write landed
- **WHEN** the service persisted a batch but the response timed out, and the client retries
- **THEN** reads return each record once

#### Scenario: Validation error
- **WHEN** the service rejects a record with a 4xx response
- **THEN** the client raises at once, with the service's message

### Requirement: Typed reads

Each read route SHALL be exposed as a client method that returns the
catalogue's typed records. Missing entities SHALL yield `None` or an empty
result, never an exception for not-found.

#### Scenario: Current state of an ROI
- **WHEN** a client asks for the current state of a `roiid`
- **THEN** it receives a typed ROI state with its box, class, mark and provenance, or `None` when the ROI has no state

### Requirement: Light client footprint

The base install of the package SHALL provide the client and the record
types without the server dependencies (FastAPI, uvicorn or Alembic). The
client SHALL be configured from a service URL and a token.

#### Scenario: Worker image
- **WHEN** a GPU worker installs the base package
- **THEN** no server dependencies are installed

#### Scenario: Configuration from environment
- **WHEN** a client is created with no arguments in an environment that sets the catalogue URL and token variables
- **THEN** it uses those values, and it fails with a clear message if either is missing
