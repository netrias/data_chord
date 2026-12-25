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
from httpx import ASGITransport, AsyncClient
from netrias_client import TabularFormat, dataset_from_rows, read_tabular, write_tabular

import src.app.dependencies as dependencies
import src.integrations.auto_model_export as auto_model_export
from src.domain.columns import column_key_from_string
from src.domain.data_model_version_reference import DataModelVersionReference
from src.domain.download_export import ExportContext, ExportFile
from src.domain.manifest import ColumnMappingManifest, ColumnMappingRecord
from src.domain.workflow_state import ConfirmedMappingChoices, WorkflowState
from src.integrations.dynamodb_reference_data import DynamoDbReferenceDataRepository
from src.persistence.workflow_state_store import load_workflow_state, save_initial_workflow_state
from src.storage import UploadStorage, WorkflowFile
from tests.auto_model_export_fixtures import node_table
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


@pytest.fixture(autouse=True)
def enable_auto_model_export(app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Opt node-package tests into the Auto-Model integration without changing generic test defaults."""
    monkeypatch.setenv("DATA_CHORD_ADDITIONAL_EXPORTER", "auto_model")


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


def _save_mapping(file_id: str, output_header: str = "stage") -> dict[str, object]:
    """Save the mapping artifact used by the completed test workflow."""
    mapping_document: dict[str, object] = {
        "file_id": file_id, "generated_at": "2026-12-11T00:00:00+00:00",
        "data_model_key": "CCDI", "external_version_number": "11.0.4",
        "mappings": [{
            "column_key": "col_0000", "source_column_name": output_header, "output_column_name": output_header,
            "cde_key": "stage", "mapping_source": "user_override", "maps_values": True,
        }],
    }
    dependencies.get_workflow_storage().write_json(
        dependencies.get_user_context(), file_id, WorkflowFile.CDE_MAPPING, mapping_document,
    )
    return mapping_document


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
    expected_mapping = _save_mapping(file_id, output_header)
    _use_dynamodb_nodes(file_id, monkeypatch)

    # When the production endpoint builds and returns the ZIP using paginated DynamoDB metadata.
    response = await app_client.post(endpoint, json={"file_id": file_id})

    # Then the full file keeps its format and shared columns are present in both node CSVs.
    assert response.status_code == 200, response.text
    archive_bytes = ReviewPackage.read(response).archive if endpoint.endswith("review") else response.content
    with ZipFile(io.BytesIO(archive_bytes)) as archive:
        names = archive.namelist()
        full_name = next(name for name in names if "/" not in name and name.endswith(source_format.suffix))
        base_name = full_name.removesuffix(source_format.suffix)
        assert sorted(names) == sorted([
            full_name, f"{base_name}_cde_mapping.json", "nodes/diagnosis.csv", "nodes/sample.csv",
            "node_suggestions.json", "AUDIT-WARNING.txt",
        ])
        exported_path = tmp_path / f"exported{source_format.suffix}"
        exported_path.write_bytes(archive.read(full_name))
        exported_dataset = read_tabular(exported_path)
        assert exported_dataset.headers == headers
        assert exported_dataset.rows == rows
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
    assert mapping == expected_mapping
    stored = dependencies.get_workflow_storage().read_json(
        dependencies.get_user_context(), file_id, WorkflowFile.CDE_MAPPING,
    )
    assert stored is not None
    assert stored.data == expected_mapping


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["/stage-5/download", "/stage-5/review"])
async def test_standard_download_has_no_additional_files_or_reference_lookups(
    app_client: AsyncClient, temp_storage: UploadStorage, monkeypatch: pytest.MonkeyPatch, endpoint: str,
) -> None:
    """Given no exporter, when downloading, then standard files remain unchanged without reference reads."""
    # Given a completed workflow with optional exports disabled and a repository factory that must not be called.
    monkeypatch.delenv("DATA_CHORD_ADDITIONAL_EXPORTER")
    file_id = await upload_content(app_client, create_csv_content([["stage"], ["I"]]), "data.csv")
    meta = temp_storage.load(file_id)
    assert meta is not None
    path = create_harmonized_csv(temp_storage, file_id, meta.saved_path, {})
    store_test_completed_harmonization(temp_storage, file_id, path)
    expected_mapping = _save_mapping(file_id)
    create_manifest_for_file(temp_storage, file_id, meta.saved_path, {0: {"stage": "I"}})

    repository_factory = Mock(side_effect=AssertionError("Standard downloads must not initialize reference data"))
    monkeypatch.setattr(dependencies, "get_reference_data_repository", repository_factory)
    export_context_factory = Mock(side_effect=AssertionError("Standard downloads must not prepare optional exports"))
    monkeypatch.setattr("src.stage_5_review_summary.use_cases.ExportContext", export_context_factory)

    # When the production Review or direct Download endpoint prepares the package.
    response = await app_client.post(endpoint, json={"file_id": file_id})

    # Then only the three standard files are returned and no reference repository is initialized.
    repository_factory.assert_not_called()
    export_context_factory.assert_not_called()
    assert response.status_code == 200, response.text
    archive_bytes = ReviewPackage.read(response).archive if endpoint.endswith("review") else response.content
    with ZipFile(io.BytesIO(archive_bytes)) as archive:
        names = archive.namelist()
        full_name = next(name for name in names if name.endswith(".csv"))
        base_name = full_name.removesuffix(".csv")
        mapping_name = f"{base_name}_cde_mapping.json"
        assert sorted(names) == sorted([full_name, mapping_name, f"{base_name}_manifest.json"])
        assert list(csv.reader(io.StringIO(archive.read(full_name).decode()))) == [["stage"], ["I"]]
        mapping = json.loads(archive.read(mapping_name))
        assert mapping == expected_mapping


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["/stage-5/download", "/stage-5/review"])
async def test_node_files_include_final_reviewed_values(
    app_client: AsyncClient, temp_storage: UploadStorage, monkeypatch: pytest.MonkeyPatch, endpoint: str,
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
    response = await app_client.post(endpoint, json={"file_id": file_id})

    # Then both node copies contain the reviewed value, matching the complete data file.
    assert response.status_code == 200, response.text
    archive_bytes = ReviewPackage.read(response).archive if endpoint.endswith("review") else response.content
    with ZipFile(io.BytesIO(archive_bytes)) as archive:
        for node in ("diagnosis", "sample"):
            rows = list(csv.DictReader(io.StringIO(archive.read(f"nodes/{node}.csv").decode())))
            assert rows == [{"type": node, "stage": "gamma"}]
        full_name = next(name for name in archive.namelist() if "/" not in name and name.endswith(".csv"))
        assert list(csv.DictReader(io.StringIO(archive.read(full_name).decode()))) == [{"stage": "gamma"}]
        base_name = full_name.removesuffix(".csv")
        assert sorted(archive.namelist()) == sorted([
            full_name, f"{base_name}_manifest.json", "nodes/diagnosis.csv", "nodes/sample.csv",
            "node_suggestions.json", "AUDIT-WARNING.txt",
        ])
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
    from tests.test_flat_dynamodb_reference_data import Table as MockTable

    file_id = await upload_content(app_client, create_csv_content([["stage"], ["I"]]), "data.csv")
    meta = temp_storage.load(file_id)
    assert meta is not None
    path = create_harmonized_csv(temp_storage, file_id, meta.saved_path, {})
    store_test_completed_harmonization(temp_storage, file_id, path)
    _save_mapping(file_id)
    repository = DynamoDbReferenceDataRepository(MockTable())
    create_manifest_for_file(temp_storage, file_id, meta.saved_path, {0: {"stage": "I"}})
    monkeypatch.setattr(dependencies, "get_reference_data_repository", lambda: repository)

    # When the download tries to read the selected version's node definitions.
    response = await app_client.post(endpoint, json={"file_id": file_id})

    # Then the full file and mapping remain available with a warning and no node outputs.
    assert response.status_code == 200, response.text
    archive_bytes = ReviewPackage.read(response).archive if endpoint.endswith("review") else response.content
    with ZipFile(io.BytesIO(archive_bytes)) as archive:
        names = archive.namelist()
        full_name = next(name for name in names if name.endswith(".csv"))
        base_name = full_name.removesuffix(".csv")
        assert sorted(names) == sorted([
            full_name, f"{base_name}_cde_mapping.json", f"{base_name}_manifest.json", "AUDIT-WARNING.txt",
        ])
        assert "could not be generated" in archive.read("AUDIT-WARNING.txt").decode()


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["/stage-5/download", "/stage-5/review"])
@pytest.mark.parametrize(
    "failure", [
        "repository_initialization", "dynamodb_unreachable", "node_assignment", "unexpected_suggestions_error",
    ],
)
async def test_node_preparation_errors_preserve_existing_download(
    app_client: AsyncClient, temp_storage: UploadStorage, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture, endpoint: str, failure: str,
) -> None:
    """Given a node preparation error, when downloading, then existing files remain available with a warning."""
    # Given a completed workflow with failing initialization, database access, node assignment, or suggestions.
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
    if failure == "repository_initialization":
        failing_operation = Mock(side_effect=RuntimeError("Repository initialization failed"))
        monkeypatch.setattr(dependencies, "get_reference_data_repository", failing_operation)
    elif failure == "dynamodb_unreachable":
        failing_operation = Mock(side_effect=EndpointConnectionError(endpoint_url="https://dynamodb.example.invalid"))
        monkeypatch.setattr(table, "query", failing_operation)
    elif failure == "node_assignment":
        failing_operation = Mock(side_effect=ValueError("Unexpected column-to-node assignment error"))
        monkeypatch.setattr(auto_model_export, "build_node_csvs", failing_operation)
    else:
        failing_operation = Mock(side_effect=ValueError("Unexpected suggestions preparation error"))
        monkeypatch.setattr(auto_model_export, "node_suggestions", failing_operation)

    # When the production endpoint encounters the error while preparing optional node outputs.
    response = await app_client.post(endpoint, json={"file_id": file_id})

    # Then the injected failure occurred and the complete existing files are returned without node outputs.
    assert response.status_code == 200, response.text
    failing_operation.assert_called_once()
    failure_logs = [
        record for record in caplog.records
        if record.getMessage() == "Additional export discarded after generation failure"
    ]
    assert len(failure_logs) == 1
    assert failure_logs[0].exc_info is not None
    logged_error = failure_logs[0].exc_info[1]
    assert logged_error is not None
    while logged_error.__cause__ is not None:
        logged_error = logged_error.__cause__
    assert logged_error is failing_operation.side_effect
    archive_bytes = ReviewPackage.read(response).archive if endpoint.endswith("review") else response.content
    with ZipFile(io.BytesIO(archive_bytes)) as archive:
        names = archive.namelist()
        assert archive.testzip() is None
        full_name = next(name for name in names if name.endswith(".csv"))
        base_name = full_name.removesuffix(".csv")
        assert sorted(names) == sorted([
            full_name, f"{base_name}_cde_mapping.json", f"{base_name}_manifest.json", "AUDIT-WARNING.txt",
        ])
        assert list(csv.reader(io.StringIO(archive.read(full_name).decode()))) == [["stage"], ["I"]]
        mapping_name = next(name for name in names if name.endswith("_cde_mapping.json"))
        assert json.loads(archive.read(mapping_name))["mappings"][0]["cde_key"] == "stage"
        manifest_name = next(name for name in names if name.endswith("_manifest.json"))
        assert json.loads(archive.read(manifest_name))[0]["top_harmonization"] == "I"
        warning = archive.read("AUDIT-WARNING.txt").decode()
        assert warning == (
            "Additional export files could not be generated and were omitted. "
            "For Auto-Model downloads, this includes node CSVs and node_suggestions.json. "
            "Your complete reviewed dataset and available audit files are included. "
            "Please refresh the Review page to regenerate the download. "
            "For the specific cause of error, check the application server logs "
            "or ask your administrator to check them.\n"
        )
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
    serialize = auto_model_export._node_csv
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

    monkeypatch.setattr(auto_model_export, "_node_csv", serialize_node)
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
        full_name = next(name for name in names if name.endswith(".csv"))
        base_name = full_name.removesuffix(".csv")
        assert sorted(names) == sorted([
            full_name, f"{base_name}_cde_mapping.json", f"{base_name}_manifest.json", "AUDIT-WARNING.txt",
        ])
        assert list(csv.reader(io.StringIO(archive.read(full_name).decode()))) == [["stage"], ["I"]]
        mapping_name = next(name for name in names if name.endswith("_cde_mapping.json"))
        assert json.loads(archive.read(mapping_name))["mappings"][0]["cde_key"] == "stage"
        manifest_name = next(name for name in names if name.endswith("_manifest.json"))
        assert json.loads(archive.read(manifest_name))[0]["top_harmonization"] == "I"
        assert "could not be generated" in archive.read("AUDIT-WARNING.txt").decode()
        assert "node CSVs and node_suggestions.json" in archive.read("AUDIT-WARNING.txt").decode()
        assert "application server logs" in archive.read("AUDIT-WARNING.txt").decode()


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["/stage-5/download", "/stage-5/review"])
@pytest.mark.parametrize(
    ("required_operation", "retry_result"),
    [("_tabular_bytes", b"stage\nI\n"), ("_manifest_to_json", "[]")],
)
async def test_required_output_failure_does_not_trigger_optional_export_fallback(
    app_client: AsyncClient, temp_storage: UploadStorage, monkeypatch: pytest.MonkeyPatch,
    endpoint: str, required_operation: str, retry_result: bytes | str,
) -> None:
    """A failure in a standard file must remain a failed request rather than an optional-export recovery."""
    # Given complete standard inputs and a required operation that would succeed if incorrectly retried.
    file_id = await upload_content(app_client, create_csv_content([["stage"], ["I"]]), "data.csv")
    meta = temp_storage.load(file_id)
    assert meta is not None
    path = create_harmonized_csv(temp_storage, file_id, meta.saved_path, {})
    store_test_completed_harmonization(temp_storage, file_id, path)
    create_manifest_for_file(temp_storage, file_id, meta.saved_path, {0: {"stage": "I"}})
    _save_mapping(file_id)
    exporter = Mock(return_value=(ExportFile("reports/review.txt", b"Report"),))
    monkeypatch.setattr(dependencies, "get_additional_exporter", lambda: exporter)
    required_output = Mock(side_effect=[OSError("Required standard output failed"), retry_result])
    monkeypatch.setattr(f"src.stage_5_review_summary.use_cases.{required_operation}", required_output)
    app_transport = app_client._transport
    assert isinstance(app_transport, ASGITransport)
    transport = ASGITransport(app=app_transport.app, raise_app_exceptions=False)

    # When the production endpoint encounters the required-file failure while building its response.
    async with AsyncClient(transport=transport, base_url=app_client.base_url, headers=app_client.headers) as client:
        response = await client.post(endpoint, json={"file_id": file_id})

    # Then the request fails without retrying the required operation or returning a fallback ZIP.
    assert response.status_code == 500, response.text
    assert response.json() == {"detail": "We couldn't process this request. Please try again."}
    required_output.assert_called_once()
    if required_operation == "_tabular_bytes":
        exporter.assert_not_called()
    else:
        exporter.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["/stage-5/download", "/stage-5/review"])
async def test_download_packages_generic_export_files_without_reference_reads(
    app_client: AsyncClient, temp_storage: UploadStorage, monkeypatch: pytest.MonkeyPatch, endpoint: str,
) -> None:
    """Given a generic exporter, when downloading, then Stage 5 packages its files without knowing their purpose."""
    # Given completed reviewed data and an exporter unrelated to Auto-Model or node relationships.
    file_id = await upload_content(app_client, create_csv_content([["stage"], ["I"]]), "data.csv")
    meta = temp_storage.load(file_id)
    assert meta is not None
    path = create_harmonized_csv(temp_storage, file_id, meta.saved_path, {})
    _select_node_mappings(file_id)
    store_test_completed_harmonization(temp_storage, file_id, path)
    create_manifest_for_file(temp_storage, file_id, meta.saved_path, {0: {"stage": "I"}})
    _save_mapping(file_id)
    contexts: list[ExportContext] = []

    def export_report(context: ExportContext) -> tuple[ExportFile, ...]:
        """Record the export context and return a client-specific report."""
        contexts.append(context)
        return (ExportFile("reports/review.txt", b"Department report"),)

    monkeypatch.setattr(dependencies, "get_additional_exporter", lambda: export_report)
    repository_factory = Mock(side_effect=AssertionError("Generic export must not read Auto-Model"))
    monkeypatch.setattr(dependencies, "get_reference_data_repository", repository_factory)

    # When either production endpoint generates the final package.
    response = await app_client.post(endpoint, json={"file_id": file_id})

    # Then generic files accompany the unchanged standard download without Auto-Model calls or outputs.
    assert response.status_code == 200, response.text
    repository_factory.assert_not_called()
    assert len(contexts) == 1
    assert contexts[0].reviewed_dataset.rows == [["I"]]
    assert contexts[0].column_mappings.mappings[column_key_from_string("col_0000")] == "stage"
    archive_bytes = ReviewPackage.read(response).archive if endpoint.endswith("review") else response.content
    with ZipFile(io.BytesIO(archive_bytes)) as archive:
        full_name = next(name for name in archive.namelist() if name.endswith(".csv"))
        base_name = full_name.removesuffix(".csv")
        assert sorted(archive.namelist()) == sorted([
            full_name, f"{base_name}_cde_mapping.json", f"{base_name}_manifest.json", "reports/review.txt",
        ])
        assert archive.read("reports/review.txt") == b"Department report"
