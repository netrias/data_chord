"""Behavior of the node CSV entries added to a Stage 5 download."""

from __future__ import annotations

import csv
import io

from netrias_client import TabularFormat, dataset_from_rows

from src.domain.column_cde_map import ColumnCdeMap
from src.domain.node_download import build_node_csvs, node_suggestions, shared_cde_nodes


def test_shared_cde_is_copied_to_each_node_with_all_rows() -> None:
    """Given shared CDEs, when splitting, then each node retains its columns and rows."""
    # Given a shared key, node-specific fields, an unmatched field, and empty cells.
    dataset = dataset_from_rows(
        headers=["id", "diagnosis", "sample", "unmapped"],
        rows=[["p1", "Lung", "Tissue", "keep"], ["p2", "", "", "also keep"]],
        source_format=TabularFormat.CSV,
    )
    definitions = {"diagnosis": ["id", "diagnosis"], "sample": ["id", "sample"], "unused": []}
    mappings = ColumnCdeMap.from_strings({
        "col_0000": "id", "col_0001": "diagnosis", "col_0002": "sample",
    })

    # When the reviewed data is split and serialized using the model's node definitions.
    files = build_node_csvs(dataset, definitions, mappings)
    rows_by_node = {item.node_name: list(csv.reader(io.StringIO(item.content))) for item in files}

    # Then shared IDs occur in both files, with unchanged row order and empty cells.
    assert [item.archive_path for item in files] == ["nodes/diagnosis.csv", "nodes/sample.csv"]
    assert rows_by_node["diagnosis"] == [
        ["type", "id", "diagnosis"], ["diagnosis", "p1", "Lung"], ["diagnosis", "p2", ""],
    ]
    assert rows_by_node["sample"] == [
        ["type", "id", "sample"], ["sample", "p1", "Tissue"], ["sample", "p2", ""],
    ]


def test_model_without_nodes_creates_no_csvs() -> None:
    """Given no node definitions, when splitting, then no node files are created."""
    # Given a dataset whose model has no nodes.
    dataset = dataset_from_rows(headers=["age"], rows=[["42"]], source_format=TabularFormat.CSV)
    mappings = ColumnCdeMap.from_strings({"col_0000": "age"})

    # When node CSVs are requested.
    files = build_node_csvs(dataset, {}, mappings)

    # Then there is no node CSV to add to the ZIP.
    assert files == ()


def test_repeated_headers_and_csv_special_characters_are_preserved() -> None:
    """Given repeated headers and quoted text, when splitting, then cells survive by position."""
    # Given duplicate headers with distinct values and a node name containing a slash.
    dataset = dataset_from_rows(
        headers=["stage", "stage"], rows=[['I, "early"', "II\nlate"]], source_format=TabularFormat.CSV,
    )
    definitions = {"diagnosis/detail": ["stage"]}
    mappings = ColumnCdeMap.from_strings({"col_0000": "stage", "col_0001": "stage"})

    # When both columns are assigned to the same node and serialized as CSV.
    files = build_node_csvs(dataset, definitions, mappings)
    rows = list(csv.reader(io.StringIO(files[0].content)))

    # Then the filename stays inside nodes/ and neither duplicate-header value is lost.
    assert files[0].archive_path == "nodes/diagnosis%2Fdetail.csv"
    assert rows == [
        ["type", "stage", "stage"], ["diagnosis/detail", 'I, "early"', "II\nlate"],
    ]


def test_assignment_uses_mapped_cdes_and_preserves_headers() -> None:
    """Given headers different from CDE keys, when splitting, then mappings control membership."""
    # Given two identically named columns with different mappings and an explicitly unmapped CDE-like header.
    dataset = dataset_from_rows(
        headers=["gender", "gender", "sex"], rows=[["Female", "Male", "unmapped"]],
        source_format=TabularFormat.CSV,
    )
    mappings = ColumnCdeMap.from_strings({"col_0000": "sex", "col_0001": "stage", "col_0002": None})
    definitions = {"participant": ["sex"], "diagnosis": ["stage"]}

    # When confirmed mappings select the node memberships and their CSVs are serialized.
    files = build_node_csvs(dataset, definitions, mappings)
    by_node = {item.node_name: list(csv.reader(io.StringIO(item.content))) for item in files}

    # Then each column goes to its own node with its header retained; the unmapped column is excluded.
    assert by_node == {
        "diagnosis": [["type", "gender"], ["diagnosis", "Male"]],
        "participant": [["type", "gender"], ["participant", "Female"]],
    }


def test_shared_cde_nodes_counts_each_node_once() -> None:
    """Given repeated mapped CDEs, when listing shared keys, then each node appears once."""
    # Given two differently named columns mapped to stage and a node-specific column.
    dataset = dataset_from_rows(
        headers=["original_stage", "other_stage", "sample_type"], rows=[["I", "II", "Tissue"]],
        source_format=TabularFormat.CSV,
    )
    mappings = ColumnCdeMap.from_strings({
        "col_0000": "stage", "col_0001": "stage", "col_0002": "sample_type",
    })
    files = build_node_csvs(dataset, {"sample": ["stage", "sample_type"], "diagnosis": ["stage"]}, mappings)

    # When shared CDE membership is collected from the exported node columns.
    shared = shared_cde_nodes(files, mappings)

    # Then canonical keys are used, repeated columns do not repeat nodes, and single-node CDEs are absent.
    assert shared == {"stage": ["diagnosis", "sample"]}


def test_node_suggestions_keeps_empty_descriptions() -> None:
    """Given shared CDEs without descriptions, when suggesting nodes, then descriptions remain strings."""
    # Given a shared mapped column and empty descriptions returned by the reference repository.
    dataset = dataset_from_rows(headers=["raw_stage"], rows=[["I"]], source_format=TabularFormat.CSV)
    mappings = ColumnCdeMap.from_strings({"col_0000": "stage"})
    descriptions = {"diagnosis": {"stage": ""}, "sample": {"stage": "Sample-specific stage"}}
    files = build_node_csvs(dataset, {node: tuple(cdes) for node, cdes in descriptions.items()}, mappings)

    # When suggestions are built for the exported columns.
    suggestions = node_suggestions(files, mappings, descriptions, dataset)

    # Then each node retains its own description and the missing description is an empty string.
    assert suggestions["cdes_shared_across_nodes"] == {"stage": [
        {"source_columns": ["raw_stage"], "node_name": "diagnosis", "cde_desc": ""},
        {"source_columns": ["raw_stage"], "node_name": "sample", "cde_desc": "Sample-specific stage"},
    ]}


def test_suggestions_identify_original_columns_and_unassigned_columns() -> None:
    """Given renamed and unmapped columns, when suggesting nodes, then source names remain identifiable."""
    # Given two source columns mapped to one shared CDE and a column without a mapping.
    source = dataset_from_rows(
        headers=["clinical_stage", "other_stage", "notes"], rows=[["I", "II", "keep"]],
        source_format=TabularFormat.CSV,
    )
    final = dataset_from_rows(
        headers=["renamed_stage", "renamed_other_stage", "renamed_notes"], rows=source.rows,
        source_format=TabularFormat.CSV,
    )
    mappings = ColumnCdeMap.from_strings({"col_0000": "stage", "col_0001": "stage"})
    descriptions = {"diagnosis": {"stage": "Diagnosis stage"}, "sample": {"stage": "Sample stage"}}
    files = build_node_csvs(final, {node: tuple(cdes) for node, cdes in descriptions.items()}, mappings)

    # When the suggestion document is built from the exported memberships and original columns.
    suggestions = node_suggestions(files, mappings, descriptions, source)

    # Then unassigned names precede assigned nodes and shared source columns are grouped once per node.
    assert suggestions["unassigned_columns"] == ["notes"]
    assert list(suggestions).index("unassigned_columns") < list(suggestions).index("assigned_nodes")
    assert suggestions["cdes_shared_across_nodes"] == {"stage": [
        {
            "source_columns": ["clinical_stage", "other_stage"],
            "node_name": node, "cde_desc": descriptions[node]["stage"],
        }
        for node in ("diagnosis", "sample")
    ]}
    shared = suggestions["cdes_shared_across_nodes"]
    assert isinstance(shared, dict)
    assert list(shared["stage"][0])[0] == "source_columns"
