# Spec Delta

## Purpose

Define the ichthyolith catalogue's persisted records. This covers the shared
types every producer and reader uses, how ids are parsed, which provenance
kinds are indexed, how mask geometry is stored, how recipes are recorded, and
how append-only history is deduplicated and resolved to current state.

## ADDED Requirements

### Requirement: Shared record types are owned by the catalogue package

The catalogue package SHALL define the shared persisted types: identifiers,
checksums, bounding boxes, producer kinds, catalogue actions, record kinds,
identities for ROIs and drafts, processing provenance, ROI state references,
mask references and canonical publications. The package SHALL NOT import
ichthyoflow, and its base install SHALL NOT require the service dependencies.

#### Scenario: ichthyoflow imports catalogue types
- **WHEN** ichthyoflow builds an ROI revision for the catalogue
- **THEN** it uses the bounding box, identity and provenance types from the catalogue package, not its own copies

#### Scenario: Box convention
- **WHEN** a bounding box is validated
- **THEN** it is in fullframe pixels, top-left inclusive and bottom-right exclusive, and a box with zero or negative width or height is rejected

#### Scenario: No reverse dependency
- **WHEN** the catalogue package is installed in an environment without ichthyoflow
- **THEN** every catalogue module imports successfully

### Requirement: Identifiers are parsed by the catalogue

The catalogue SHALL parse and validate `ffid` (`{ssid}[_fa{n}]_{zoom}`, where
the zoom is `Z{n}` or `X{n}`), `roiid` (`{ffid}__roi{n:05}`) and draft ids
(`{ffid}__draft_{roi_coords}` with 16 hex digits). Malformed ids SHALL be
rejected, and parsing SHALL recover the `ssid`, `ffid` and ROI number.

#### Scenario: ROI id
- **WHEN** `TN449-3GC__104-106cm__N1of1_Z200__roi00042` is parsed
- **THEN** the result names `ffid` `TN449-3GC__104-106cm__N1of1_Z200` and ROI number 42

#### Scenario: Focus area before zoom
- **WHEN** `TN449-3GC__104-106cm__N1of2_fa2_Z500` is parsed as an `ffid`
- **THEN** it yields `ssid` `TN449-3GC__104-106cm__N1of2`, focus area 2 and zoom `Z500`

#### Scenario: Draft id has no ROI number
- **WHEN** a draft id is parsed
- **THEN** it yields its `ffid` and box, and asking for a ROI number is an error

### Requirement: Provenance kinds and index tables

Every scientific record SHALL be one append-only improv provenance envelope:
`image_id` is the record's entity id, `kind` its record type, `source` its
`producer_id`, and `timestamp` its `recorded_at`. Indexed kinds SHALL each
project into one index table carrying the common columns and the envelope's
`data_hash`. Mask geometry SHALL NOT be a provenance kind.

#### Scenario: Indexed kinds in the first release
- **WHEN** the service is provisioned
- **THEN** index tables exist for `roi_state`, `mask_state` and `canonical_publication`

#### Scenario: Unindexed kinds are still stored
- **WHEN** a `mask_features`, `morphotype_tooth` or `morphotype_denticle` envelope is written
- **THEN** the envelope is stored and retrievable by `image_id` and `kind`, and no index row is written

#### Scenario: Common columns
- **WHEN** any index row is projected
- **THEN** it carries `site`, `ssid`, `ffid`, the entity id, `objid` (null for drafts), `revision_id`, `parent_revision_id`, the mark, `action`, `producer_kind`, `producer_id`, `recorded_at`, the recipe columns, the Prefect run ids, and `data_hash`

### Requirement: Inference records carry their recipe as separate fields

Inference rows SHALL record `model_ref` (model file name and the SHA-256 of
that single file; directory exports are not supported), `inference_parameter_hash` (computed from the
resolved options only, without versions) and `tool_versions` as separate
fields. The catalogue SHALL store these values as given and SHALL NOT combine
them into one hash.

#### Scenario: Version bump with unchanged options
- **WHEN** two segmentation rows use the same model and options but different sam2plus versions
- **THEN** their `inference_parameter_hash` values are equal and their `tool_versions` differ

#### Scenario: Human rows have no recipe
- **WHEN** a human-reviewed row is stored
- **THEN** its recipe fields are null

### Requirement: ROI states cover drafts and validated ROIs

`roi_state` records SHALL be kept under the `roiid` for numbered ROIs and
under the draft id for drafts. ROI numbers SHALL be accepted as the producer
assigns them, gaps included; the service does not allocate ROI numbers. Each row SHALL carry `roi_mark`,
`roi_class`, the box (null when deleted) and the confidence for inference
rows. Numbering SHALL append the validated state under the `roiid`, with the
draft's revision as its parent.

#### Scenario: Draft numbered
- **WHEN** a validated draft is assigned ROI number 7
- **THEN** a `roi_state` row under `{ffid}__roi00007` names the draft's revision as `parent_revision_id`, and the draft's rows remain unchanged

#### Scenario: Deleted state
- **WHEN** a human deletes an ROI
- **THEN** the appended row has action `deleted` and null box columns

#### Scenario: Imported numbers with gaps and a token ROI
- **WHEN** an import writes ROIs numbered 3, 17 and 290 and a token ROI 1178 followed at once by its `deleted` state
- **THEN** all four are stored, 1178 appears in the numbering history of the slide section, and the token is not returned as a current ROI

### Requirement: Mask states cover drafts and validated ROIs

`mask_state` records SHALL be accepted under a draft id as well as under a
`roiid`, and the mask-state read route SHALL accept either id. When a draft is
numbered, its current mask state SHALL be re-appended under the `roiid` with
the same `mask_sha256`, so drafting never duplicates mask geometry.

#### Scenario: Draft mask carried to the roiid
- **WHEN** a draft with a mask state is validated as ROI 4
- **THEN** a `mask_state` row under ROI 4 references the same `mask_sha256` and no geometry is written

### Requirement: Mask geometry is a content table keyed by mask_sha256

Mask geometry SHALL be stored once per distinct `mask_sha256`, in a content
table outside the provenance log, as `ffid`, `mbox`, the `coco_rle:v1` RLE,
`encoding`, `area_px` and `mask_hash`. The RLE SHALL be stored exactly once.
Mask states and publications SHALL reference geometry by `mask_sha256` and
never copy it. Producers, not the catalogue, decode and validate the RLE.

#### Scenario: Same mask written twice
- **WHEN** two producers write geometry with the same `mask_sha256` and identical content
- **THEN** readers see exactly one geometry row

#### Scenario: RLE is not duplicated
- **WHEN** a mask is written and later referenced by three `mask_state` rows
- **THEN** its RLE appears only in the geometry table, and the `mask_state` rows hold only `mask_sha256`

#### Scenario: Unchanged mask accepted
- **WHEN** a reviewer accepts an inferred mask unchanged
- **THEN** a `mask_state` row is appended that references the existing `mask_sha256`, and no geometry is written

### Requirement: Canonical publications record their margin

A `canonical_publication` record SHALL name the ROI state and, optionally,
the mask state it published or cut its crop around. It SHALL also carry the crop's `margin`,
`margin_mode` (`pixels`, `mask_area_fraction` or `box_area_fraction`), the
resolved per-side pixels, the final crop box after clipping, and the key and
SHA-256 of every file written.

#### Scenario: Mask fields go together
- **WHEN** a publication names `roi_mask_mark` without `mask_sha256`, or the reverse
- **THEN** the record is rejected

#### Scenario: Mask-based crop names its mask
- **WHEN** a publication uses `margin_mode` `mask_area_fraction`
- **THEN** it must name the `roi_mask_mark` and `mask_sha256` of a mask state of that `roiid`, or it is rejected

#### Scenario: Clipped crop is visible
- **WHEN** the padded crop would extend past the fullframe edge
- **THEN** the stored crop box is the clipped box and the resolved pixels record the padding actually applied on each side

### Requirement: Retries collapse and current state is derived

Envelopes SHALL be deduplicated on (`image_id`, `kind`, `source`,
`data_hash`) and index rows on their full tuple, so a retry that resends the
same `revision_id` and payload yields one record. Current state SHALL be the
row with the highest applicable mark, taken among human rows when any exist.

#### Scenario: Retried batch
- **WHEN** a producer resends a batch after a timeout, with every `revision_id` and payload field unchanged
- **THEN** every read returns each record once, with the mark allocated on the first attempt

#### Scenario: Changed payload is not collapsed
- **WHEN** a payload differs from an earlier one in any field
- **THEN** both records are kept

#### Scenario: Human state outranks later inference
- **WHEN** an ROI has a human row at mark 2 and a later inference row at mark 3
- **THEN** its current state is the human row at mark 2
