"""Persist the segmented dataset that Stage 3 harmonizes and Stages 4 and 5 review.

Axis of change: the durable format of a dataset whose column keys are not
source positions. A tabular file cannot hold those keys, so the artifact is a
Parquet table whose column names are the column keys. Each field keeps its
visible header in field metadata. Every cell is stored as exact text.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

import pyarrow as pa
import pyarrow.parquet as pq
from netrias_client import TabularColumn, TabularDataset, TabularFormat, read_tabular

from src.domain.workflow_state import WorkflowState
from src.storage import (
    UserContext,
    VersionToken,
    WorkflowArtifactNotFoundError,
    WorkflowFile,
    WorkflowStorage,
)

SEGMENTED_DATASET_SUFFIX: Final = ".parquet"
_SCHEMA_VERSION: Final = b"1"
_SCHEMA_VERSION_KEY: Final = b"data_chord_segmented_dataset_schema"
_SOURCE_FORMAT_KEY: Final = b"source_format"
_SHEET_NAME_KEY: Final = b"sheet_name"
_HEADER_KEY: Final = b"header"


class SegmentedDatasetUnavailableError(Exception):
    """The plan segments columns, but its segmented dataset is missing or unreadable."""


def write_segmented_dataset(path: Path, dataset: TabularDataset) -> None:
    metadata = {_SCHEMA_VERSION_KEY: _SCHEMA_VERSION, _SOURCE_FORMAT_KEY: dataset.source_format.value.encode()}
    if dataset.sheet_name is not None:
        metadata[_SHEET_NAME_KEY] = dataset.sheet_name.encode()
    fields = [
        pa.field(column.key, pa.string(), nullable=False, metadata={_HEADER_KEY: column.header.encode()})
        for column in dataset.columns
    ]
    columns = [[row[column.index] for row in dataset.rows] for column in dataset.columns]
    table = pa.Table.from_arrays(
        [pa.array(values, type=pa.string()) for values in columns],
        schema=pa.schema(fields, metadata=metadata),
    )
    pq.write_table(table, path)


def read_segmented_dataset(path: Path) -> TabularDataset:
    try:
        table = pq.read_table(path)
    except (pa.ArrowException, OSError) as exc:
        raise SegmentedDatasetUnavailableError("The segmented dataset cannot be read.") from exc
    metadata = table.schema.metadata or {}
    if metadata.get(_SCHEMA_VERSION_KEY) != _SCHEMA_VERSION:
        raise SegmentedDatasetUnavailableError("The segmented dataset has an unsupported schema.")
    try:
        source_format = TabularFormat(metadata[_SOURCE_FORMAT_KEY].decode())
        columns = [
            TabularColumn(key=field.name, index=index, header=(field.metadata or {})[_HEADER_KEY].decode())
            for index, field in enumerate(table.schema)
        ]
    except (KeyError, ValueError) as exc:
        raise SegmentedDatasetUnavailableError("The segmented dataset metadata is invalid.") from exc
    values = [table.column(index).to_pylist() for index in range(table.num_columns)]
    rows = [list(row) for row in zip(*values, strict=True)] if values else []
    sheet_name = metadata.get(_SHEET_NAME_KEY)
    return TabularDataset(
        columns=columns,
        rows=rows,
        source_format=source_format,
        sheet_name=sheet_name.decode() if sheet_name is not None else None,
    )


def save_segmented_dataset(
    storage: WorkflowStorage,
    user: UserContext,
    file_id: str,
    path: Path,
    expected_version: VersionToken | None,
) -> None:
    storage.write_artifact(user, file_id, WorkflowFile.SEGMENTED_DATASET, path, expected_version=expected_version)


def read_review_dataset(
    storage: WorkflowStorage, user: UserContext, state: WorkflowState, upload: Path,
) -> TabularDataset:
    """Return the dataset Stage 3 harmonized: segmented when the plan segments columns."""
    if state.mapping_choices is None or not state.mapping_choices.segmentations:
        return read_tabular(upload, sheet_name=state.selected_sheet)
    try:
        with storage.materialize_artifact(user, state.file_id, WorkflowFile.SEGMENTED_DATASET) as path:
            return read_segmented_dataset(path)
    except WorkflowArtifactNotFoundError as exc:
        raise SegmentedDatasetUnavailableError("The segmented dataset is missing.") from exc


__all__ = [
    "SEGMENTED_DATASET_SUFFIX",
    "SegmentedDatasetUnavailableError",
    "read_review_dataset",
    "read_segmented_dataset",
    "save_segmented_dataset",
    "write_segmented_dataset",
]
