"""Split a reviewed dataset into CSV members for the Stage 5 download ZIP."""

from __future__ import annotations

import csv
import io
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from urllib.parse import quote

from netrias_client import TabularDataset

from src.domain.column_cde_map import ColumnCdeMap
from src.domain.columns import column_key_from_string


@dataclass(frozen=True)
class NodeCsv:
    """One node's selected columns; CSV text is generated when content is requested."""

    node_name: str
    dataset: TabularDataset
    column_indices: tuple[int, ...]

    @property
    def archive_path(self) -> str:
        """Return a filename that keeps node names inside the ZIP's nodes folder."""
        return f"nodes/{quote(self.node_name, safe='')}.csv"

    @property
    def content(self) -> str:
        """Generate this node's CSV text from its selected columns."""
        return _node_csv(self.dataset, self.node_name, self.column_indices)


def build_node_csvs(
    dataset: TabularDataset,
    node_cdes: Mapping[str, Sequence[str]],
    column_cdes: ColumnCdeMap,
) -> tuple[NodeCsv, ...]:
    """Select final columns for each applicable node CSV, preserving all rows.

    Use confirmed CDE keys by stable column identity, retaining output headers.
    Unmapped columns and columns mapped to the ``type`` CDE are excluded from
    node selections. CSV serialization adds a generated ``type`` column first.
    Select remaining columns by position in their original order so repeated
    headers cannot overwrite each other's cell values. Omit nodes without any
    selected columns.
    """
    files: list[NodeCsv] = []
    for node, cdes in sorted(node_cdes.items()):
        allowed = set(cdes) - {"type"}
        indices = [
            index for index, column in enumerate(dataset.columns)
            if column_cdes.mappings.get(column_key_from_string(column.key)) in allowed
        ]
        if indices:
            files.append(
                NodeCsv(
                    node_name=node,
                    dataset=dataset,
                    column_indices=tuple(indices),
                )
            )
    return tuple(files)


def shared_cde_nodes(files: tuple[NodeCsv, ...], column_cdes: ColumnCdeMap) -> dict[str, list[str]]:
    """List mapped CDE keys present in multiple exported node CSVs, once per node."""
    memberships: dict[str, set[str]] = {}
    for file in files:
        for index in file.column_indices:
            key = column_cdes.mappings.get(column_key_from_string(file.dataset.columns[index].key))
            if key is not None:
                memberships.setdefault(key, set()).add(file.node_name)
    return {key: sorted(nodes) for key, nodes in sorted(memberships.items()) if len(nodes) > 1}


def node_suggestions(
    files: tuple[NodeCsv, ...], column_cdes: ColumnCdeMap, descriptions: Mapping[str, Mapping[str, str]],
    source: TabularDataset,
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
            column.header for index, column in enumerate(source.columns)
            if not any(index in file.column_indices for file in files)
        ],
        "assigned_nodes": [file.node_name for file in files],
        "cdes_shared_across_nodes": {
            key: [
                {
                    "source_columns": [
                        column.header for column in source.columns
                        if column_cdes.mappings.get(column_key_from_string(column.key)) == key
                    ],
                    "node_name": node,
                    "cde_desc": descriptions[node][key],
                }
                for node in nodes
            ]
            for key, nodes in shared_cde_nodes(files, column_cdes).items()
        },
    }


def _node_csv(dataset: TabularDataset, node: str, indices: Sequence[int]) -> str:
    """Serialize one node's selected cells without changing values or row order."""
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["type", *(dataset.headers[index] for index in indices)])
    for row in dataset.rows:
        writer.writerow([node, *(row[index] if index < len(row) else "" for index in indices)])
    return output.getvalue()
