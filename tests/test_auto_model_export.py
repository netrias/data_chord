"""Behavior of the node CSV entries added to a Stage 5 download."""

from __future__ import annotations

import csv
import io
import json

import pytest
from hypothesis import given
from hypothesis import strategies as st
from netrias_client import TabularFormat, dataset_from_rows

from src.domain.column_cde_map import ColumnCdeMap
from src.domain.data_model_version_reference import DataModelVersionReference
from src.domain.download_export import ExportContext
from src.domain.reference_data import ReferenceDataError
from src.integrations.auto_model_export import (
    build_node_csvs,
    export_auto_model_files,
    node_suggestions,
    shared_cde_nodes,
)
from src.integrations.dynamodb_reference_data import DynamoDbReferenceDataRepository
from tests.auto_model_export_fixtures import node_table


@given(rows=st.lists(
    st.lists(st.text(alphabet='abcXYZ012 ,"\n\téΩ', max_size=30), min_size=3, max_size=3), max_size=12,
))
def test_node_csv_preserves_selected_cells_for_varied_text(rows: list[list[str]]) -> None:
    """Exercise CSV quoting and column selection over varied cell contents and row counts."""
    # Given three source columns with two mapped to the same node and one left unmapped.
    dataset = dataset_from_rows(headers=["first", "unmapped", "last"], rows=rows, source_format=TabularFormat.CSV)
    mappings = ColumnCdeMap.from_strings({"col_0000": "stage", "col_0002": "stage"})

    # When the production column selection and CSV generation prepare the node file.
    files = build_node_csvs(dataset, {"diagnosis": ["stage"]}, mappings)
    csv_rows = list(csv.reader(io.StringIO(files[0].content)))

    # Then exactly one node file retains every selected cell and row in source order.
    assert [file.archive_path for file in files] == ["nodes/diagnosis.csv"]
    assert csv_rows == [["type", "first", "last"], *[["diagnosis", row[0], row[2]] for row in rows]]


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
    assert list(suggestions) == ["note", "unassigned_columns", "assigned_nodes", "cdes_shared_across_nodes"]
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


@pytest.mark.parametrize("missing_descriptions", [False, True])
def test_exporter_reads_published_relationships_and_descriptions(missing_descriptions: bool) -> None:
    """Given a complete publication, when exporting, then node-specific metadata and reviewed cells survive."""
    # Given independently seeded paginated model rows and reviewed cells different from source cells.
    version = DataModelVersionReference("gc", "13.0.0")
    table = node_table(version, missing_descriptions=missing_descriptions)
    repository = DynamoDbReferenceDataRepository(table)
    source = dataset_from_rows(headers=["raw_stage"], rows=[["raw"], [""]], source_format=TabularFormat.CSV)
    reviewed = dataset_from_rows(headers=["stage_label"], rows=[["I"], [""]], source_format=TabularFormat.CSV)
    context = ExportContext(version, source, reviewed, ColumnCdeMap.from_strings({"col_0000": "stage"}))

    # When the integration reads verified Auto-Model data and generates additional files.
    files = {file.archive_path: file.content for file in export_auto_model_files(
        context, load_auto_model=repository.load_published_cdes,
    )}

    # Then both node CSVs preserve reviewed values and each suggestion uses its own CDE description.
    assert table.query_calls == 4
    assert set(files) == {"nodes/diagnosis.csv", "nodes/sample.csv", "node_suggestions.json"}
    for node in ("diagnosis", "sample"):
        assert list(csv.reader(io.StringIO(files[f"nodes/{node}.csv"].decode()))) == [
            ["type", "stage_label"], [node, "I"], [node, ""],
        ]
    suggestions = json.loads(files["node_suggestions.json"])
    assert suggestions["assigned_nodes"] == ["diagnosis", "sample"]
    assert suggestions["cdes_shared_across_nodes"] == {"stage": [
        {
            "source_columns": ["raw_stage"], "node_name": node,
            "cde_desc": "" if missing_descriptions else f"{node} stage description",
        }
        for node in ("diagnosis", "sample")
    ]}


@pytest.mark.parametrize(
    ("damage", "expected_error"),
    [
        ("model_meta", "Reference model has no complete marker"),
        ("model_digest", "Reference model digest is invalid"),
        ("catalog_meta", "Reference catalog is not published"),
        ("catalog_digest", "Reference catalog digest is invalid"),
        ("relationships", "Reference node cde count is invalid"),
    ],
)
def test_exporter_rejects_unpublished_or_corrupt_models_before_yielding_files(
    damage: str, expected_error: str,
) -> None:
    """Given an invalid publication, when exporting, then no files are yielded before the error."""
    # Given a damaged model or catalog and a collector that records any yielded files.
    version = DataModelVersionReference("gc", "13.0.0")
    table = node_table(version)
    model_meta = next(key for key in table.items if key[0] != "CATALOG" and key[1] == "META")
    if damage == "model_meta":
        del table.items[model_meta]
    elif damage == "model_digest":
        table.items[model_meta]["digest"] = "b" * 64
    elif damage == "catalog_meta":
        del table.items["CATALOG", "META"]
    elif damage == "catalog_digest":
        table.items["CATALOG", "META"]["digest"] = "b" * 64
    else:
        row = next(row for row in table.items.values() if row.get("cde_key") == "stage")
        row["node_relations"] = []
    repository = DynamoDbReferenceDataRepository(table)
    dataset = dataset_from_rows(headers=["stage"], rows=[["I"]], source_format=TabularFormat.CSV)
    context = ExportContext(version, dataset, dataset, ColumnCdeMap.from_strings({"col_0000": "stage"}))
    yielded_files = []

    # When the real exporter reads the damaged publication through the DynamoDB reader.
    with pytest.raises(ReferenceDataError) as captured:
        yielded_files.extend(export_auto_model_files(context, load_auto_model=repository.load_published_cdes))

    # Then publication and integrity checks reject the data before exposing an additional file.
    assert str(captured.value) == expected_error
    assert yielded_files == []


def test_auto_model_export_without_nodes_has_no_node_csvs() -> None:
    """Given an explicitly enabled node-free Auto-Model export, when generating files, then only suggestions remain."""
    # Given a published model without nodes and a source column mapped to its stage CDE.
    version = DataModelVersionReference("gc", "13.0.0")
    repository = DynamoDbReferenceDataRepository(node_table(version, without_nodes=True))
    dataset = dataset_from_rows(headers=["stage"], rows=[["I"]], source_format=TabularFormat.CSV)
    context = ExportContext(version, dataset, dataset, ColumnCdeMap.from_strings({"col_0000": "stage"}))

    # When the configured Auto-Model integration exports the model's additional files.
    files = tuple(export_auto_model_files(context, load_auto_model=repository.load_published_cdes))

    # Then the configured integration emits suggestions without inventing node CSVs.
    assert [file.archive_path for file in files] == ["node_suggestions.json"]
    suggestions = json.loads(files[0].content)
    assert suggestions == {
        "note": (
            "Please review the suggested node assignments using your dataset context and remove any incorrectly "
            "assigned CDE columns from the corresponding node CSV files."
        ),
        "unassigned_columns": ["stage"],
        "assigned_nodes": [],
        "cdes_shared_across_nodes": {},
    }
