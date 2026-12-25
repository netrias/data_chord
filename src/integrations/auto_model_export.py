"""Export Auto-Model node CSVs and suggestions from a reviewed dataset."""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from urllib.parse import quote

from netrias_client import TabularDataset

from src.domain.column_cde_map import ColumnCdeMap
from src.domain.columns import column_key_from_string
from src.domain.data_model_version_reference import DataModelVersionReference
from src.domain.download_export import ExportContext, ExportFile
from src.integrations.auto_model_reference import FlatReferenceModel


@dataclass(frozen=True)
class NodeCsv:
    """One node's selected columns; CSV text is generated when content is requested."""

    node_name: str
    reviewed_dataset: TabularDataset
    column_indices: tuple[int, ...]

    @property
    def archive_path(self) -> str:
        """Return a filename that keeps node names inside the ZIP's nodes folder."""
        return f"nodes/{quote(self.node_name, safe='')}.csv"

    @property
    def content(self) -> str:
        """Generate this node's CSV text from its selected columns."""
        return _node_csv(self.reviewed_dataset, self.node_name, self.column_indices)


def build_node_csvs(
    reviewed_dataset: TabularDataset,
    cde_keys_by_node: Mapping[str, Sequence[str]],
    column_mappings: ColumnCdeMap,
) -> tuple[NodeCsv, ...]:
    """Select final columns for each applicable node CSV, preserving all rows.

    Use confirmed CDE keys by stable column identity, retaining output headers.
    Unmapped columns and columns mapped to the ``type`` CDE are excluded from
    node selections. CSV serialization adds a generated ``type`` column first.
    Select remaining columns by position in their original order so repeated
    headers cannot overwrite each other's cell values. Omit nodes without any
    selected columns.
    """
    node_csvs: list[NodeCsv] = []
    for node_name, cde_keys in sorted(cde_keys_by_node.items()):
        allowed_cde_keys = set(cde_keys) - {"type"}
        selected_column_indices = [
            column_index
            for column_index, column in enumerate(reviewed_dataset.columns)
            if column_mappings.mappings.get(column_key_from_string(column.key)) in allowed_cde_keys
        ]
        if selected_column_indices:
            node_csvs.append(
                NodeCsv(
                    node_name=node_name,
                    reviewed_dataset=reviewed_dataset,
                    column_indices=tuple(selected_column_indices),
                )
            )
    return tuple(node_csvs)


def shared_cde_nodes(node_csvs: tuple[NodeCsv, ...], column_mappings: ColumnCdeMap) -> dict[str, list[str]]:
    """List mapped CDE keys present in multiple exported node CSVs, once per node."""
    node_names_by_cde_key: dict[str, set[str]] = {}
    for node_csv in node_csvs:
        for column_index in node_csv.column_indices:
            cde_key = column_mappings.mappings.get(
                column_key_from_string(node_csv.reviewed_dataset.columns[column_index].key)
            )
            if cde_key is not None:
                node_names_by_cde_key.setdefault(cde_key, set()).add(node_csv.node_name)
    return {
        cde_key: sorted(node_names)
        for cde_key, node_names in sorted(node_names_by_cde_key.items())
        if len(node_names) > 1
    }


def node_suggestions(
    node_csvs: tuple[NodeCsv, ...],
    column_mappings: ColumnCdeMap,
    cde_descriptions_by_node: Mapping[str, Mapping[str, str]],
    source_dataset: TabularDataset,
) -> dict[str, object]:
    """List unassigned source headers, exported nodes, and descriptions for shared CDEs.

    Group all original source headers mapped to a shared CDE in source_columns
    on each node entry. Use the description for that CDE under that exact node.
    """
    return {
        "note": (
            "Please review the suggested node assignments using your dataset context and remove any incorrectly "
            "assigned CDE columns from the corresponding node CSV files."
        ),
        "unassigned_columns": [
            column.header
            for column_index, column in enumerate(source_dataset.columns)
            if not any(column_index in node_csv.column_indices for node_csv in node_csvs)
        ],
        "assigned_nodes": [node_csv.node_name for node_csv in node_csvs],
        "cdes_shared_across_nodes": {
            cde_key: [
                {
                    "source_columns": [
                        column.header
                        for column in source_dataset.columns
                        if column_mappings.mappings.get(column_key_from_string(column.key)) == cde_key
                    ],
                    "node_name": node_name,
                    "cde_desc": cde_descriptions_by_node[node_name][cde_key],
                }
                for node_name in node_names
            ]
            for cde_key, node_names in shared_cde_nodes(node_csvs, column_mappings).items()
        },
    }


def _node_csv(reviewed_dataset: TabularDataset, node_name: str, selected_column_indices: Sequence[int]) -> str:
    """Serialize one node's selected cells without changing values or row order."""
    csv_buffer = io.StringIO(newline="")
    csv_writer = csv.writer(csv_buffer, lineterminator="\n")
    csv_writer.writerow(["type", *(reviewed_dataset.headers[column_index] for column_index in selected_column_indices)])
    for row in reviewed_dataset.rows:
        csv_writer.writerow(
            [
                node_name,
                *(row[column_index] if column_index < len(row) else "" for column_index in selected_column_indices),
            ]
        )
    return csv_buffer.getvalue()


def export_auto_model_files(
    export_context: ExportContext,
    *,
    load_auto_model: Callable[[DataModelVersionReference], FlatReferenceModel],
) -> Iterator[ExportFile]:
    """Yield node CSVs and suggestions after loading a verified, published Auto-Model version.

    The supplied load_auto_model function is called during iteration so repository initialization and reads
    remain inside Stage 5's protected optional export operation.
    """
    auto_model = load_auto_model(export_context.model_version)
    cde_descriptions_by_node: dict[str, dict[str, str]] = {node_name: {} for node_name in auto_model.nodes}
    for cde in auto_model.cdes:
        for node_relation in cde.node_relations:
            cde_descriptions_by_node[node_relation.node_name][cde.cde_key] = node_relation.description or ""
    node_csvs = build_node_csvs(
        export_context.reviewed_dataset,
        {node_name: tuple(cde_descriptions) for node_name, cde_descriptions in cde_descriptions_by_node.items()},
        export_context.column_mappings,
    )
    for node_csv in node_csvs:
        yield ExportFile(node_csv.archive_path, node_csv.content.encode("utf-8"))
    suggestions_document = node_suggestions(
        node_csvs, export_context.column_mappings, cde_descriptions_by_node, export_context.source_dataset
    )
    yield ExportFile("node_suggestions.json", json.dumps(suggestions_document, indent=2).encode("utf-8"))
