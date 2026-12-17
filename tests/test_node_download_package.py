"""Exercise node CSV generation through the real Stage 5 download endpoint."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from unittest.mock import Mock
from zipfile import ZipFile

import pytest
from botocore.exceptions import EndpointConnectionError
from httpx import AsyncClient
from netrias_client import TabularFormat, dataset_from_rows, read_tabular, write_tabular

import src.app.dependencies as dependencies
import src.domain.node_download as node_download
import src.stage_5_review_summary.use_cases as review_use_cases
from src.domain.columns import column_key_from_string
from src.domain.data_model_version_reference import DataModelVersionReference
from src.domain.manifest import ColumnMappingManifest, ColumnMappingRecord
from src.domain.workflow_state import ConfirmedMappingChoices, WorkflowState
from src.integrations.dynamodb_reference_data import DynamoDbReferenceDataRepository
from src.persistence.workflow_state_store import load_workflow_state, save_initial_workflow_state
from src.storage import UploadStorage, WorkflowFile
from tests.conftest import (
    TEST_TARGET_EXTERNAL_VERSION_NUMBER,
    TEST_TARGET_SCHEMA,
    create_csv_content,
    create_harmonized_csv,
    create_manifest_for_file,
    review_state_payload,
    store_test_completed_harmonization,
    upload_content,
)
from tests.review_package import ReviewPackage
from tests.test_dynamodb_node_download import node_table


def _select_node_mappings(file_id: str) -> None:
    """Select actual CDE identities before seeding the completed harmonization job."""
    meta = dependencies.get_upload_storage().load(file_id)
    assert meta is not None
    dataset = read_tabular(meta.saved_path, sheet_name=meta.selected_sheet)
    choices = {"stage": "stage", "sample_type": "sample_type", "gender": "sex"}
    manifest = ColumnMappingManifest({
        column_key_from_string(column.key): ColumnMappingRecord(
            column_key=column_key_from_string(column.key), cde_key=choices.get(column.header),
            cde_id=None, column_name=column.header,
        ) for column in dataset.columns if column.header in choices
    })
    state = WorkflowState.from_data_model_version(
        file_id, DataModelVersionReference(TEST_TARGET_SCHEMA, TEST_TARGET_EXTERNAL_VERSION_NUMBER), manifest,
        selected_sheet=meta.selected_sheet,
    )
    state = state.with_mapping_choices(ConfirmedMappingChoices.from_raw({"col_0000": "stage"}, {}))
    save_initial_workflow_state(dependencies.get_workflow_storage(), dependencies.get_user_context(), state)


def _save_mapping(file_id: str, output_header: str = "stage") -> None:
    """Save the mapping artifact used by the completed test workflow."""
    dependencies.get_workflow_storage().write_json(
        dependencies.get_user_context(), file_id, WorkflowFile.CDE_MAPPING,
        {
            "file_id": file_id, "generated_at": "2026-12-11T00:00:00+00:00",
            "data_model_key": "CCDI", "external_version_number": "11.0.4",
            "mappings": [{
                "column_key": "col_0000", "source_column_name": output_header, "output_column_name": output_header,
                "cde_key": "stage", "mapping_source": "user_override", "maps_values": True,
            }],
        },
    )


def _use_dynamodb_nodes(file_id: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point Stage 5 at independently seeded rows for the workflow's exact version."""
    loaded = load_workflow_state(
        dependencies.get_workflow_storage(), dependencies.get_user_context(), file_id,
    )
    assert loaded is not None
    repository = DynamoDbReferenceDataRepository(node_table(loaded.state.data_model_version))
    monkeypatch.setattr(dependencies, "get_reference_data_repository", lambda: repository)


@pytest.mark.asyncio
@pytest.mark.parametrize("source_format", list(TabularFormat))
@pytest.mark.parametrize("endpoint", ["/stage-5/download", "/stage-5/review"])
@pytest.mark.parametrize("output_header", ["stage", "gender"])
async def test_download_keeps_full_file_and_adds_csvs_and_node_names(
    app_client: AsyncClient, temp_storage: UploadStorage, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch, source_format: TabularFormat, endpoint: str, output_header: str,
) -> None:
    """Given a completed tabular workflow, when downloading, then full and node files agree."""
    # Given reviewed output with a shared CDE, a node-specific field and an unmatched field.
    headers = [output_header, "sample_type", "unmapped"]
    rows = [["I", "Tissue", "keep"], ["", "", "also keep"]]
    source = tmp_path / f"input{source_format.suffix}"
    dataset = dataset_from_rows(headers=headers, rows=rows, source_format=source_format)
    write_tabular(source, dataset)
    file_id = await upload_content(app_client, source.read_bytes(), source.name, source_format.content_type)
    meta = temp_storage.load(file_id)
    assert meta is not None
    harmonized_path = temp_storage.harmonized_path_for(file_id, meta.saved_path)
    write_tabular(harmonized_path, dataset, template_path=meta.saved_path)
    _select_node_mappings(file_id)
    store_test_completed_harmonization(temp_storage, file_id, harmonized_path)
    _save_mapping(file_id, output_header)
    _use_dynamodb_nodes(file_id, monkeypatch)

    # When the production endpoint builds and returns the ZIP using paginated DynamoDB metadata.
    response = await app_client.post(endpoint, json={"file_id": file_id})

    # Then the full file keeps its format and shared columns are present in both node CSVs.
    assert response.status_code == 200, response.text
    archive_bytes = ReviewPackage.read(response).archive if endpoint.endswith("review") else response.content
    with ZipFile(io.BytesIO(archive_bytes)) as archive:
        names = archive.namelist()
        assert any("/" not in name and name.endswith(source_format.suffix) for name in names)
        assert sorted(name for name in names if name.startswith("nodes/")) == [
            "nodes/diagnosis.csv", "nodes/sample.csv",
        ]
        assert list(csv.reader(io.StringIO(archive.read("nodes/diagnosis.csv").decode()))) == [
            ["type", output_header], ["diagnosis", "I"], ["diagnosis", ""],
        ]
        assert list(csv.reader(io.StringIO(archive.read("nodes/sample.csv").decode()))) == [
            ["type", output_header, "sample_type"], ["sample", "I", "Tissue"], ["sample", "", ""],
        ]
        mapping_name = next(name for name in names if name.endswith("_cde_mapping.json"))
        mapping = json.loads(archive.read(mapping_name))
        suggestions = json.loads(archive.read("node_suggestions.json"))
    assert suggestions == {
        "note": (
            "Please review the suggested node assignments using your dataset context and remove any incorrectly "
            "assigned CDE columns from the corresponding node CSV files."
        ),
        "unassigned_columns": ["unmapped"],
        "assigned_nodes": ["diagnosis", "sample"],
        "cdes_shared_across_nodes": {"stage": [
            {"source_columns": [output_header], "node_name": "diagnosis", "cde_desc": "diagnosis stage description"},
            {"source_columns": [output_header], "node_name": "sample", "cde_desc": "sample stage description"},
        ]},
    }
    assert "assigned_nodes" not in mapping
    assert "cdes_shared_across_nodes" not in mapping
    assert "nodes" not in mapping
    assert mapping["mappings"][0]["cde_key"] == "stage"
    stored = dependencies.get_workflow_storage().read_json(
        dependencies.get_user_context(), file_id, WorkflowFile.CDE_MAPPING,
    )
    assert stored is not None and isinstance(stored.data, dict)
    assert "nodes" not in stored.data
    assert "assigned_nodes" not in stored.data
    assert "cdes_shared_across_nodes" not in stored.data


@pytest.mark.asyncio
async def test_download_without_nodes_keeps_full_file_and_empty_node_list(
    app_client: AsyncClient, temp_storage: UploadStorage,
) -> None:
    """Given a schema without nodes, when downloading, then the full file remains available."""
    # Given a completed workflow and the reference fixture's explicit empty node mapping.
    file_id = await upload_content(app_client, create_csv_content([["stage"], ["I"]]), "data.csv")
    meta = temp_storage.load(file_id)
    assert meta is not None
    path = create_harmonized_csv(temp_storage, file_id, meta.saved_path, {})
    store_test_completed_harmonization(temp_storage, file_id, path)
    _save_mapping(file_id)

    # When the existing download button endpoint is called.
    response = await app_client.post("/stage-5/download", json={"file_id": file_id})

    # Then no node folder is emitted, suggestions list no nodes, and the mapping document stays unchanged.
    assert response.status_code == 200, response.text
    with ZipFile(io.BytesIO(response.content)) as archive:
        assert not any(name.startswith("nodes/") for name in archive.namelist())
        assert any(name.endswith(".csv") for name in archive.namelist())
        mapping_name = next(name for name in archive.namelist() if name.endswith("_cde_mapping.json"))
        mapping = json.loads(archive.read(mapping_name))
        suggestions = json.loads(archive.read("node_suggestions.json"))
        assert suggestions["assigned_nodes"] == []
        assert suggestions["cdes_shared_across_nodes"] == {}
        assert "assigned_nodes" not in mapping
        assert "cdes_shared_across_nodes" not in mapping
        assert "nodes" not in mapping


@pytest.mark.asyncio
async def test_node_files_include_final_reviewed_values(
    app_client: AsyncClient, temp_storage: UploadStorage, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Given a review decision, when downloading, then every node copy uses that value."""
    # Given harmonization changed alpha to beta and the reviewer chose gamma.
    file_id = await upload_content(app_client, create_csv_content([["stage"], ["alpha"]]), "data.csv")
    meta = temp_storage.load(file_id)
    assert meta is not None
    create_harmonized_csv(temp_storage, file_id, meta.saved_path, {0: {"stage": "beta"}})
    _select_node_mappings(file_id)
    create_manifest_for_file(temp_storage, file_id, meta.saved_path, {0: {"stage": "beta"}})
    saved = await app_client.post(
        "/stage-4/overrides", headers={"If-None-Match": "*"},
        json={"file_id": file_id, "overrides": {
            "1": {"col_0000": {"human_value": "gamma", "original_value": "alpha"}},
        }, "review_state": review_state_payload()},
    )
    assert saved.status_code == 200, saved.text
    _use_dynamodb_nodes(file_id, monkeypatch)

    # When the completed ZIP is downloaded.
    response = await app_client.post("/stage-5/download", json={"file_id": file_id})

    # Then both node copies contain the reviewed value, matching the complete data file.
    assert response.status_code == 200, response.text
    with ZipFile(io.BytesIO(response.content)) as archive:
        for node in ("diagnosis", "sample"):
            rows = list(csv.DictReader(io.StringIO(archive.read(f"nodes/{node}.csv").decode())))
            assert rows == [{"type": node, "stage": "gamma"}]
        full_name = next(name for name in archive.namelist() if "/" not in name and name.endswith(".csv"))
        assert list(csv.DictReader(io.StringIO(archive.read(full_name).decode()))) == [{"stage": "gamma"}]
        assert not any(name.endswith("_cde_mapping.json") for name in archive.namelist())
        suggestions = json.loads(archive.read("node_suggestions.json"))
        assert suggestions["assigned_nodes"] == ["diagnosis", "sample"]
        assert suggestions["cdes_shared_across_nodes"]["stage"] == [
            {"source_columns": ["stage"], "node_name": "diagnosis", "cde_desc": "diagnosis stage description"},
            {"source_columns": ["stage"], "node_name": "sample", "cde_desc": "sample stage description"},
        ]


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["/stage-5/download", "/stage-5/review"])
async def test_missing_model_definitions_keep_existing_download_with_warning(
    app_client: AsyncClient, temp_storage: UploadStorage, monkeypatch: pytest.MonkeyPatch, endpoint: str,
) -> None:
    """Given unavailable node metadata, when downloading, then existing files and a warning are returned."""
    # Given a completed workflow whose selected model version is absent from DynamoDB.
    from tests.test_flat_dynamodb_reference_data import Table as FakeTable

    file_id = await upload_content(app_client, create_csv_content([["stage"], ["I"]]), "data.csv")
    meta = temp_storage.load(file_id)
    assert meta is not None
    path = create_harmonized_csv(temp_storage, file_id, meta.saved_path, {})
    store_test_completed_harmonization(temp_storage, file_id, path)
    _save_mapping(file_id)
    repository = DynamoDbReferenceDataRepository(FakeTable())
    create_manifest_for_file(temp_storage, file_id, meta.saved_path, {0: {"stage": "I"}})
    monkeypatch.setattr(dependencies, "get_reference_data_repository", lambda: repository)

    # When the download tries to read the selected version's node definitions.
    response = await app_client.post(endpoint, json={"file_id": file_id})

    # Then the full file and mapping remain available with a warning and no node outputs.
    assert response.status_code == 200, response.text
    archive_bytes = ReviewPackage.read(response).archive if endpoint.endswith("review") else response.content
    with ZipFile(io.BytesIO(archive_bytes)) as archive:
        names = archive.namelist()
        assert any(name.endswith(".csv") for name in names)
        assert any(name.endswith("_cde_mapping.json") for name in names)
        assert any(name.endswith("_manifest.json") for name in names)
        assert not any(name.startswith("nodes/") for name in names)
        assert "node_suggestions.json" not in names
        assert "could not be generated" in archive.read("AUDIT-WARNING.txt").decode()


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["/stage-5/download", "/stage-5/review"])
@pytest.mark.parametrize("failure", ["dynamodb_unreachable", "unexpected_suggestions_error"])
async def test_node_preparation_errors_preserve_existing_download(
    app_client: AsyncClient, temp_storage: UploadStorage, monkeypatch: pytest.MonkeyPatch,
    endpoint: str, failure: str,
) -> None:
    """Given a node preparation error, when downloading, then existing files remain available with a warning."""
    # Given a completed workflow with a DynamoDB connection failure or an unexpected suggestions error.
    file_id = await upload_content(app_client, create_csv_content([["stage"], ["I"]]), "data.csv")
    meta = temp_storage.load(file_id)
    assert meta is not None
    path = create_harmonized_csv(temp_storage, file_id, meta.saved_path, {})
    _select_node_mappings(file_id)
    store_test_completed_harmonization(temp_storage, file_id, path)
    create_manifest_for_file(temp_storage, file_id, meta.saved_path, {0: {"stage": "I"}})
    _save_mapping(file_id)
    table = node_table(DataModelVersionReference(TEST_TARGET_SCHEMA, TEST_TARGET_EXTERNAL_VERSION_NUMBER))
    repository = DynamoDbReferenceDataRepository(table)
    monkeypatch.setattr(dependencies, "get_reference_data_repository", lambda: repository)
    if failure == "dynamodb_unreachable":
        failing_operation = Mock(side_effect=EndpointConnectionError(endpoint_url="https://dynamodb.example.invalid"))
        monkeypatch.setattr(table, "query", failing_operation)
    else:
        failing_operation = Mock(side_effect=ValueError("Unexpected suggestions preparation error"))
        monkeypatch.setattr(review_use_cases, "node_suggestions", failing_operation)

    # When the production endpoint encounters the error while preparing optional node outputs.
    response = await app_client.post(endpoint, json={"file_id": file_id})

    # Then the injected failure occurred and the complete existing files are returned without node outputs.
    assert response.status_code == 200, response.text
    failing_operation.assert_called_once()
    archive_bytes = ReviewPackage.read(response).archive if endpoint.endswith("review") else response.content
    with ZipFile(io.BytesIO(archive_bytes)) as archive:
        names = archive.namelist()
        assert archive.testzip() is None
        assert not any(name.startswith("nodes/") for name in names)
        assert "node_suggestions.json" not in names
        full_name = next(name for name in names if name.endswith(".csv"))
        assert list(csv.reader(io.StringIO(archive.read(full_name).decode()))) == [["stage"], ["I"]]
        mapping_name = next(name for name in names if name.endswith("_cde_mapping.json"))
        assert json.loads(archive.read(mapping_name))["mappings"][0]["cde_key"] == "stage"
        manifest_name = next(name for name in names if name.endswith("_manifest.json"))
        assert json.loads(archive.read(manifest_name))[0]["top_harmonization"] == "I"
        warning = archive.read("AUDIT-WARNING.txt").decode()
        assert "Node CSV files and node_suggestions.json could not be generated." in warning
    if endpoint.endswith("review"):
        assert ReviewPackage.read(response).summary["audit_warning"] == warning.strip()


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["/stage-5/download", "/stage-5/review"])
@pytest.mark.parametrize("failure", ["csv_serialization", "node_write", "suggestions_write"])
async def test_node_output_failure_discards_all_node_outputs_and_preserves_existing_files(
    app_client: AsyncClient, temp_storage: UploadStorage, monkeypatch: pytest.MonkeyPatch,
    endpoint: str, failure: str,
) -> None:
    """Given a failure after one node is written, when downloading, then only complete existing files are returned."""
    # Given a completed workflow whose second node CSV or suggestions write will fail.
    file_id = await upload_content(app_client, create_csv_content([["stage"], ["I"]]), "data.csv")
    meta = temp_storage.load(file_id)
    assert meta is not None
    path = create_harmonized_csv(temp_storage, file_id, meta.saved_path, {})
    _select_node_mappings(file_id)
    store_test_completed_harmonization(temp_storage, file_id, path)
    create_manifest_for_file(temp_storage, file_id, meta.saved_path, {0: {"stage": "I"}})
    _save_mapping(file_id)
    _use_dynamodb_nodes(file_id, monkeypatch)
    serialize = node_download._node_csv
    write = ZipFile.writestr
    written_nodes: list[str] = []
    failures: list[str] = []

    def serialize_node(dataset, node, indices):
        """Fail the second node's serialization only in the selected failure scenario."""
        if failure == "csv_serialization" and node == "sample":
            failures.append(failure)
            raise ValueError("Simulated CSV serialization failure")
        return serialize(dataset, node, indices)

    def write_member(archive, filename, data, *args, **kwargs):
        """Track completed node writes and fail only the selected optional ZIP member."""
        target = "nodes/sample.csv" if failure == "node_write" else "node_suggestions.json"
        if failure != "csv_serialization" and filename == target:
            failures.append(failure)
            raise OSError("Simulated node ZIP write failure")
        result = write(archive, filename, data, *args, **kwargs)
        if isinstance(filename, str) and filename.startswith("nodes/"):
            written_nodes.append(filename)
        return result

    monkeypatch.setattr(node_download, "_node_csv", serialize_node)
    monkeypatch.setattr(ZipFile, "writestr", write_member)

    # When the production endpoint builds the ZIP and encounters the injected node-output failure.
    response = await app_client.post(endpoint, json={"file_id": file_id})

    # Then the incomplete ZIP is discarded and a valid ZIP retains existing data and audits with a warning.
    assert response.status_code == 200, response.text
    assert failures == [failure]
    assert "nodes/diagnosis.csv" in written_nodes
    archive_bytes = ReviewPackage.read(response).archive if endpoint.endswith("review") else response.content
    with ZipFile(io.BytesIO(archive_bytes)) as archive:
        names = archive.namelist()
        assert archive.testzip() is None
        assert not any(name.startswith("nodes/") for name in names)
        assert "node_suggestions.json" not in names
        full_name = next(name for name in names if name.endswith(".csv"))
        assert list(csv.reader(io.StringIO(archive.read(full_name).decode()))) == [["stage"], ["I"]]
        mapping_name = next(name for name in names if name.endswith("_cde_mapping.json"))
        assert json.loads(archive.read(mapping_name))["mappings"][0]["cde_key"] == "stage"
        manifest_name = next(name for name in names if name.endswith("_manifest.json"))
        assert json.loads(archive.read(manifest_name))[0]["top_harmonization"] == "I"
        assert "could not be generated" in archive.read("AUDIT-WARNING.txt").decode()
