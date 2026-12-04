# ADR 010: Derived (Segmented) Columns: Identity, Durability, Provenance

## Status

Accepted

## Context

Some source columns hold several facts in one cell, for example
`"IIIA (AJCC 8)"` holds a stage and a staging system. A curator can split
(segment) one source column into 2 to 6 new columns. Each new column maps to
its own CDE that has permissible values. A segmenter produces the parts. Today
it is a deterministic fake; a segmentation agent will replace it later.

The derived columns do not exist in the upload. They need an identity, a
durable form that later stages read, and an audit link back to their source.

## Decision

1. **Identity.** A derived column is `DerivedColumn(source_key, letter)`. Its
   key is the source key plus the lower-case part letter, for example
   `col_0003~a`. The key never parses as a source position (`col_NNNN`), so a
   derived column cannot be confused with an uploaded column. Only
   `src/domain/segmentation.py` builds or parses this form.

2. **Plan.** `WorkflowState` schema 4 stores `segmentations`, keyed by source
   column key. A plan without segmentations is still written as schema 3 with
   no `segmentations` key, so a release that predates segmentation can read it
   after a rollback. Schema 4 is written only when there is at least one
   segmentation, and a schema 4 record must have one.
   `ConfirmedMappingChoices.effective_overrides()` and `effective_renames()`
   skip each segmented source column and add each derived column with its
   part's CDE and output name. Everything downstream (`apply_choices`,
   `ColumnCdeMap`, `ColumnPvSets`, renames) then treats derived keys as
   ordinary mapped columns. Mapping choices cannot name a derived key; the
   segmentation owns its CDE and name.

3. **Shape.** The derived columns replace the source column in the output, at
   its position and in part order. A missing part, or a missing source cell,
   gives an empty cell. Values are kept exactly as the segmenter returns them.

4. **Durability.** Stage 3 calls the segmenter once per segmentation with all
   distinct source values. It builds the segmented dataset and publishes it as
   the `segmented_dataset` workflow artifact (Parquet: one string column per
   dataset column, named by column key, with the visible header in field
   metadata) before the job succeeds. It is versioned and guarded like the
   other Stage 3 results, on local and S3 storage. Stages 4 and 5 read it
   instead of the upload when the plan has segmentations; they never
   recompute it. A segmenter failure fails the job with the generic safe
   message.

   Stage 3 harmonizes a copy of the upload in which each segmented source
   column is replaced by its derived columns. For a workbook, the copy is the
   upload opened with formulas (not cached values): Stage 3 inserts the extra
   columns, writes only the derived headers and cells, and leaves every other
   cell as it was, so numbers, dates and formulas keep their native types.
   Formula references into the moved columns of the selected sheet are shifted,
   from any sheet. CSV and TSV hold only text, so the copy is the segmented
   dataset written as text, the same round trip as an unsegmented output.

   The workbook copy goes through an openpyxl load and save. That has limits,
   which apply only to workbooks with segmentations:
   - Charts, images and other drawings are dropped.
   - Formulas lose their cached values; the workbook asks the spreadsheet to
     recalculate on open. Until then, a reader that uses cached values (Stage 5
     reads the output this way) sees an empty formula cell, as it does for any
     formula without a cached value.
   - Only cell formulas are shifted. Defined names, merged cells, conditional
     formats, data validations, column widths and chart ranges keep their old
     columns.
   - A formula that read a segmented source column reads its first derived
     column.
   - Stage 2 rejects segmentation if the workbook contains formula syntax
     that the rewriter cannot parse. Replace those formulas with values or
     upload a CSV before trying again.

5. **Provenance.** Manifest rows for derived columns store the derived
   `column_key`; the key itself names its source. The CDE mapping audit has one
   `segmented` entry per derived column with `source_column_key` and the
   curator's examples for that part, and a `segmented` entry for the dropped
   source column with no output name or CDE.

6. **Row context.** Stage 4 row context shows the segmented dataset with each
   segmented source column inserted just before its derived columns, so the
   curator sees the source value next to its parts.

7. **Gate.** `DATA_CHORD_SEGMENTATION_ENABLED` (default off) gates the Stage 2
   save path. With the flag off, a request with segmentations gets 422: the
   failure contract keeps 403 for ownership. Until the agent ships, settings
   allow the flag only in the portable profile or with `DEV_MODE=true`. The
   programmatic API cannot create segmentations. The flag gates only creation:
   segmentations already stored in a plan are still harmonized, reviewed and
   exported when the flag is off.

8. **Names.** A part's output name follows the rename rule
   (`clean_output_name`: surrounding spaces are removed). A blank name or a
   name repeated within one segmentation is rejected. A part may share a name
   with another output column, because duplicate output headers are valid
   (ADR 009).

## Consequences

- Workflows without segmentations write the same schema 3 plan as before, so a
  rollback can read them. A rollback cannot read a schema 4 plan; that workflow
  fails with the unknown-schema error until it is re-saved without
  segmentations.
- A key is not a position. Code that reads a harmonized output file must take
  column keys from the harmonized dataset, not from the file's positions.
- Position fields in responses are output positions, not upload positions.
