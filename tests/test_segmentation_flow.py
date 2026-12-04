"""Segmented columns through Stage 2 choices, Stage 3 harmonization, review, and export."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import zipfile
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock

import pytest
from httpx import AsyncClient
from openpyxl import Workbook, load_workbook
from openpyxl.worksheet.formula import DataTableFormula

import src.app.dependencies as deps
from backend.app.error_handlers import GENERIC_API_ERROR_DETAIL
from src.domain.cde import CDEInfo, CdeType
from src.domain.cde_catalog import CdeCatalog
from src.domain.columns import column_key_from_string
from src.domain.data_model_version_reference import DataModelVersionReference
from src.domain.dataset_workflow_ids import DatasetWorkflowId
from src.domain.harmonization import MatchFidelity
from src.domain.manifest import ColumnMappingManifest
from src.domain.segmentation import (
    SegmentationError,
    SegmentationResult,
    SegmentationSpec,
    Segmenter,
    SegmentLetter,
    SegmentPart,
)
from src.domain.workflow_state import ConfirmedMappingChoices, WorkflowState
from src.integrations.fake_segmenter import FakeSegmenter
from src.integrations.harmonize import FileHarmonizationService, TermHarmonizationResponse
from src.persistence.segmented_dataset_store import (
    read_review_dataset,
    save_segmented_dataset,
    write_segmented_dataset,
)
from src.persistence.workflow_state_store import load_workflow_state
from src.storage import (
    LocalWorkflowStorage,
    S3WorkflowStorage,
    UserContext,
    WorkflowConflictError,
    WorkflowFile,
    WorkflowStorage,
)
from tests.conftest import (
    TEST_TARGET_EXTERNAL_VERSION_NUMBER,
    TEST_TARGET_SCHEMA,
    TEST_XLSX_CONTENT_TYPE,
    create_xlsx_content,
    review_precondition,
    review_state_payload,
    upload_content,
)
from tests.test_s3_workflow_storage import FakeS3Client, dataset_workflow_id
from tests.test_stage_1_to_3_features import _wait_for_stage_three_job

pytestmark = pytest.mark.asyncio

_SOURCE_CSV = b"id,stage,site\n1,IIIA (AJCC 8),Lung\n2,IV (AJCC 7),Breast\n3,IIIA (AJCC 8),Lung\n4,iv,Heart\n"
_STAGE_PVS = frozenset({"IIIA", "IV"})
_SYSTEM_PVS = frozenset({"AJCC 8", "AJCC 7"})
_UNMAPPED = {"col_0000": None, "col_0002": None}


def _segmentation(
    parts: list[dict[str, str]] | None = None, examples: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    return {
        "parts": parts if parts is not None else [
            {"letter": "A", "cde_key": "tumor_stage", "output_name": "Stage"},
            {"letter": "B", "cde_key": "staging_system", "output_name": "System"},
        ],
        "examples": examples if examples is not None else [
            {"source_value": "IIIA (AJCC 8)", "parts": {"A": "IIIA", "B": "AJCC 8"}},
        ],
    }


class _Provider:
    """Harmonize the one non-exact stage value; record what was asked."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, tuple[str, ...]]] = []

    def harmonize(self, requests):
        responses = []
        for request in requests:
            self.requests.append((request.cde, request.input_term, request.permissible_values))
            matched = "IV" if request.input_term == "iv" else None
            fidelity = MatchFidelity.STRONG if matched else MatchFidelity.NONE
            responses.append(TermHarmonizationResponse(matched, fidelity))
        return tuple(responses)


class _RecordingSegmenter:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple[str, tuple[str, ...]]] = []
        self._fail = fail

    async def segment(self, spec: SegmentationSpec, distinct_values: tuple[str, ...]) -> SegmentationResult:
        self.calls.append((str(spec.source_key), distinct_values))
        if self._fail:
            raise SegmentationError("secret provider text")
        return await FakeSegmenter().segment(spec, distinct_values)


class _FixedSegmenter:
    """Return the same parts whatever it is asked, to prove results are checked."""

    def __init__(self, parts_by_value: dict[str, dict[SegmentLetter, str]]) -> None:
        self._parts_by_value = parts_by_value

    async def segment(self, spec: SegmentationSpec, distinct_values: tuple[str, ...]) -> SegmentationResult:
        return SegmentationResult(self._parts_by_value)


class _BlockingSegmenter:
    """Hold the worker inside segmentation until the test releases it."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def segment(self, spec: SegmentationSpec, distinct_values: tuple[str, ...]) -> SegmentationResult:
        self.started.set()
        await asyncio.wait_for(self.release.wait(), timeout=3)
        return await FakeSegmenter().segment(spec, distinct_values)


@pytest.fixture
def segmentation_model(app_client: AsyncClient) -> None:
    """Add two PV CDEs for the parts and one pass-through CDE to the test model."""
    repository = deps.get_reference_data_repository()
    assert isinstance(repository, Mock)
    model = repository.load_model.return_value
    extra = [
        CDEInfo(None, "tumor_stage", "Tumor stage", CdeType.PV),
        CDEInfo(None, "staging_system", "Staging system", CdeType.PV),
        CDEInfo(None, "free_text", "Free text", CdeType.PASSTHROUGH),
    ]
    repository.load_model.return_value = replace(
        model,
        catalog=CdeCatalog.from_cdes([*model.catalog, *extra]),
        pvs=model.pvs.with_values({"tumor_stage": _STAGE_PVS, "staging_system": _SYSTEM_PVS, "free_text": frozenset()}),
    )


@pytest.fixture
def segmentation_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATA_CHORD_SEGMENTATION_ENABLED", "true")


def _install(monkeypatch: pytest.MonkeyPatch, segmenter: Segmenter, provider: _Provider) -> None:
    monkeypatch.setattr(deps, "_harmonize_service", FileHarmonizationService(provider))
    monkeypatch.setattr(deps, "_segmenter", segmenter)
    monkeypatch.setattr(deps, "_harmonization_job_service", None)


async def _analyzed(client: AsyncClient, content: bytes = _SOURCE_CSV) -> DatasetWorkflowId:
    file_id = await upload_content(client, content, "stages.csv")
    analyzed = await client.post(
        "/stage-1/analyze",
        json={
            "file_id": file_id,
            "data_model_key": TEST_TARGET_SCHEMA,
            "external_version_number": TEST_TARGET_EXTERNAL_VERSION_NUMBER,
        },
    )
    assert analyzed.status_code == 200, analyzed.text
    return file_id


async def _save_choices(
    client: AsyncClient, file_id: str, segmentations: dict[str, object], overrides: dict[str, str | None] | None = None,
):
    return await client.post(
        "/stage-2/choices",
        json={
            "file_id": file_id,
            "manual_overrides": overrides if overrides is not None else _UNMAPPED,
            "column_renames": {},
            "segmentations": segmentations,
        },
    )


def _stored_state(file_id: str) -> WorkflowState:
    loaded = load_workflow_state(deps.get_workflow_storage(), deps.get_user_context(), file_id)
    assert loaded is not None
    return loaded.state


async def _harmonized(client: AsyncClient, file_id: str) -> dict[str, object]:
    start = await client.post("/stage-3/harmonize", json={"file_id": file_id})
    assert start.status_code == 200, start.text
    job = start.json()
    if job["status"] not in {"succeeded", "failed"}:
        job = await _wait_for_stage_three_job(client, job["job_id"], file_id)
    return job


@pytest.mark.usefixtures("segmentation_model")
async def test_flag_off_rejects_segmentations_without_writing(
    app_client: AsyncClient,
) -> None:
    # Given an analyzed upload, with segmentation not enabled
    file_id = await _analyzed(app_client)
    before = load_workflow_state(deps.get_workflow_storage(), deps.get_user_context(), file_id)
    assert before is not None

    # When Stage 2 saves choices that segment a column
    response = await _save_choices(app_client, file_id, {"col_0001": _segmentation()})

    # Then the request is invalid (the public detail stays generic) and the plan is unchanged
    assert response.status_code == 422, response.text
    after = load_workflow_state(deps.get_workflow_storage(), deps.get_user_context(), file_id)
    assert after is not None and after.version == before.version


@pytest.mark.usefixtures("segmentation_model", "segmentation_on")
async def test_flag_on_saves_segmentations_in_workflow_state_v4(
    app_client: AsyncClient,
) -> None:
    # Given an analyzed upload with segmentation enabled
    file_id = await _analyzed(app_client)

    # When Stage 2 saves a segmentation
    response = await _save_choices(app_client, file_id, {"col_0001": _segmentation()})

    # Then the stored v4 plan holds it
    assert response.status_code == 200, response.text
    state = _stored_state(file_id)
    assert state.to_store()["schema_version"] == 4
    assert state.mapping_choices is not None
    spec = state.mapping_choices.segmentations[column_key_from_string("col_0001")]
    assert [(part.letter, part.cde_key, part.output_name) for part in spec.parts] == [
        (SegmentLetter.A, "tumor_stage", "Stage"), (SegmentLetter.B, "staging_system", "System"),
    ]
    assert [(example.source_value, dict(example.parts)) for example in spec.examples] == [
        ("IIIA (AJCC 8)", {SegmentLetter.A: "IIIA", SegmentLetter.B: "AJCC 8"}),
    ]


_PART = {"letter": "A", "cde_key": "tumor_stage", "output_name": "Stage"}


@pytest.mark.parametrize("flag", ["true", "false"])
@pytest.mark.usefixtures("segmentation_model", "segmentation_on")
async def test_mapping_confirmation_keeps_an_omitted_segmentation(
    app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, flag: str,
) -> None:
    # Given a saved segmentation and a client that does not submit that field
    file_id = await _analyzed(app_client)
    saved = await _save_choices(app_client, file_id, {"col_0001": _segmentation()})
    assert saved.status_code == 200, saved.text
    before = _stored_state(file_id).mapping_choices
    assert before is not None and before.segmentations
    monkeypatch.setenv("DATA_CHORD_SEGMENTATION_ENABLED", flag)

    # When the client confirms mappings without changing segmentation
    response = await app_client.post(
        "/stage-2/choices",
        json={"file_id": file_id, "plan_version": saved.json()["plan_version"], "column_renames": {"col_0000": "ID"}},
    )

    # Then the new rename and the existing segmentation are both saved
    assert response.status_code == 200, response.text
    after = _stored_state(file_id).mapping_choices
    assert after is not None
    assert after.segmentations == before.segmentations
    assert dict(after.column_renames.renames) == {column_key_from_string("col_0000"): "ID"}


@pytest.mark.usefixtures("segmentation_model", "segmentation_on")
async def test_mapping_confirmation_clears_segmentations_with_an_explicit_empty_map(app_client: AsyncClient) -> None:
    # Given a workflow with a saved segmentation
    file_id = await _analyzed(app_client)
    response = await _save_choices(app_client, file_id, {"col_0001": _segmentation()})
    assert response.status_code == 200, response.text
    assert _stored_state(file_id).to_store()["schema_version"] == 4

    # When the client explicitly submits an empty segmentation map
    cleared = await _save_choices(app_client, file_id, {})

    # Then the plan is saved without segmentation in schema 3
    assert cleared.status_code == 200, cleared.text
    state = _stored_state(file_id)
    assert state.mapping_choices is not None
    assert dict(state.mapping_choices.segmentations) == {}
    assert state.to_store()["schema_version"] == 3


@pytest.mark.parametrize(
    ("source", "segmentation", "overrides"),
    [
        ("col_0001", _segmentation(parts=[_PART, {"letter": "B", "cde_key": "free_text", "output_name": "N"}]), None),
        ("col_0001", _segmentation(parts=[_PART]), None),
        (
            "col_0001",
            _segmentation(parts=[
                {"letter": letter, "cde_key": f"c{letter}", "output_name": letter} for letter in "ABCDEF"
            ] + [{"letter": "A", "cde_key": "cX", "output_name": "X"}]),
            None,
        ),
        ("col_0001", _segmentation(parts=[_PART, {**_PART, "letter": "B", "output_name": "Again"}]), None),
        ("col_0001~a", _segmentation(), None),
        ("col_0001", _segmentation(examples=[{"source_value": "x", "parts": {"C": "y"}}]), None),
        ("col_0009", _segmentation(), None),
        ("col_0001", _segmentation(), {"col_0001~a": "tumor_stage"}),
        ("col_0001", _segmentation(parts=[_PART, {**_PART, "letter": "B", "cde_key": "staging_system",
                                                  "output_name": "   "}]), None),
        ("col_0001", _segmentation(parts=[_PART, {**_PART, "letter": "B", "cde_key": "staging_system",
                                                  "output_name": " Stage "}]), None),
    ],
    ids=["pass-through-cde", "one-part", "seven-parts", "repeated-cde", "derived-source", "unknown-example-letter",
         "unknown-source-column", "derived-key-in-overrides", "blank-output-name", "repeated-output-name"],
)
@pytest.mark.usefixtures("segmentation_model", "segmentation_on")
async def test_invalid_segmentations_are_rejected_with_422(
    app_client: AsyncClient,
    source: str, segmentation: dict[str, object], overrides: dict[str, str | None] | None,
) -> None:
    # Given an analyzed upload with segmentation enabled
    file_id = await _analyzed(app_client)
    before = load_workflow_state(deps.get_workflow_storage(), deps.get_user_context(), file_id)
    assert before is not None

    # When Stage 2 saves a segmentation that breaks one rule
    response = await _save_choices(app_client, file_id, {source: segmentation}, overrides)

    # Then the request is rejected and nothing is written
    assert response.status_code == 422, response.text
    after = load_workflow_state(deps.get_workflow_storage(), deps.get_user_context(), file_id)
    assert after is not None and after.version == before.version


@pytest.mark.usefixtures("segmentation_model", "segmentation_on")
async def test_part_output_names_are_trimmed_like_column_renames(app_client: AsyncClient) -> None:
    # Given an analyzed upload with segmentation enabled
    file_id = await _analyzed(app_client)

    # When Stage 2 saves parts whose output names have surrounding spaces
    parts = [
        {**_PART, "output_name": "  Stage "},
        {"letter": "B", "cde_key": "staging_system", "output_name": "\tSystem"},
    ]
    response = await _save_choices(app_client, file_id, {"col_0001": _segmentation(parts=parts)})

    # Then the stored names are trimmed
    assert response.status_code == 200, response.text
    choices = _stored_state(file_id).mapping_choices
    assert choices is not None
    spec = choices.segmentations[column_key_from_string("col_0001")]
    assert [part.output_name for part in spec.parts] == ["Stage", "System"]


@pytest.mark.usefixtures("segmentation_model", "segmentation_on")
async def test_unknown_stored_schema_version_is_a_conflict(
    app_client: AsyncClient,
) -> None:
    # Given a stored plan with a schema version this release does not know
    file_id = await _analyzed(app_client)
    storage, user = deps.get_workflow_storage(), deps.get_user_context()
    stored = storage.read_json(user, file_id, WorkflowFile.WORKFLOW_STATE)
    assert stored is not None and isinstance(stored.data, dict)
    storage.write_json(
        user, file_id, WorkflowFile.WORKFLOW_STATE, {**stored.data, "schema_version": 99},
        expected_version=stored.version,
    )

    # When Stage 2 saves a segmentation
    response = await _save_choices(app_client, file_id, {"col_0001": _segmentation()})

    # Then it is a conflict and the record is not overwritten
    assert response.status_code == 409, response.text
    unchanged = storage.read_json(user, file_id, WorkflowFile.WORKFLOW_STATE)
    assert unchanged is not None and isinstance(unchanged.data, dict)
    assert unchanged.data["schema_version"] == 99


@pytest.mark.usefixtures("segmentation_model", "segmentation_on")
async def test_segmented_columns_flow_through_harmonization_review_and_export(
    app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a saved plan that splits the stage column into Stage and System
    segmenter, provider = _RecordingSegmenter(), _Provider()
    _install(monkeypatch, segmenter, provider)
    file_id = await _analyzed(app_client)
    saved = await _save_choices(app_client, file_id, {"col_0001": _segmentation()})
    assert saved.status_code == 200, saved.text

    # When Stage 3 harmonizes the plan
    job = await _harmonized(app_client, file_id)

    # Then the segmenter ran once with every distinct value, and only non-exact parts reached the provider
    assert job["status"] == "succeeded", job
    assert segmenter.calls == [("col_0001", ("IIIA (AJCC 8)", "IV (AJCC 7)", "iv"))]
    assert provider.requests == [("tumor_stage", "iv", ("IIIA", "IV"))]

    # And the durable segmented dataset replaces the source column in place
    storage, user = deps.get_workflow_storage(), deps.get_user_context()
    segmented = read_review_dataset(storage, user, _stored_state(file_id), Path("unused-upload.csv"))
    assert [(column.key, column.header) for column in segmented.columns] == [
        ("col_0000", "id"), ("col_0001~a", "Stage"), ("col_0001~b", "System"), ("col_0002", "site"),
    ]
    assert segmented.rows == [
        ["1", "IIIA", "AJCC 8", "Lung"], ["2", "IV", "AJCC 7", "Breast"],
        ["3", "IIIA", "AJCC 8", "Lung"], ["4", "iv", "", "Heart"],
    ]

    # And Stage 4 reviews the derived columns against their own PVs
    rows = await app_client.post("/stage-4/rows", json={"file_id": file_id})
    assert rows.status_code == 200, rows.text
    review = rows.json()
    assert [column["columnKey"] for column in review["columns"]] == ["col_0001~a", "col_0001~b"]
    assert review["columnPVs"] == {"col_0001~a": sorted(_STAGE_PVS), "col_0001~b": sorted(_SYSTEM_PVS)}
    stage = {item["originalValue"]: item["harmonizedValue"] for item in review["columns"][0]["transformations"]}
    assert stage == {"IIIA": "IIIA", "IV": "IV", "iv": "IV"}

    # And row context shows the source value before its parts
    context = await app_client.post("/stage-4/row-context", json={"file_id": file_id, "row_indices": [3]})
    assert context.status_code == 200, context.text
    assert context.json() == {
        "headers": ["id", "stage", "Stage", "System", "site"],
        "column_keys": ["col_0000", "col_0001", "col_0001~a", "col_0001~b", "col_0002"],
        "rows": [["4", "iv", "iv", "", "Heart"]],
    }

    # When the reviewer overrides one derived cell and downloads the result
    headers = await review_precondition(app_client, file_id)
    override = await app_client.post(
        "/stage-4/overrides",
        headers=headers,
        json={
            "file_id": file_id,
            "overrides": {"2": {"col_0001~b": {"human_value": "AJCC 8", "original_value": "AJCC 7"}}},
            "review_state": review_state_payload(),
        },
    )
    assert override.status_code == 200, override.text
    download = await app_client.post("/stage-5/download", json={"file_id": file_id})
    assert download.status_code == 200, download.text

    # Then the final table has the derived columns where the source was, with the override
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        names = archive.namelist()
        table = list(csv.reader(io.StringIO(archive.read(next(n for n in names if n.endswith(".csv"))).decode())))
        manifest = json.loads(archive.read(next(n for n in names if n.endswith("_manifest.json"))))
        audit = json.loads(archive.read(next(n for n in names if n.endswith("_cde_mapping.json"))))
    assert table == [
        ["id", "Stage", "System", "site"],
        ["1", "IIIA", "AJCC 8", "Lung"], ["2", "IV", "AJCC 8", "Breast"],
        ["3", "IIIA", "AJCC 8", "Lung"], ["4", "IV", "", "Heart"],
    ]

    # And the manifest JSON carries derived keys at their output positions
    assert sorted({(row["column_key"], row["column_id"], row["column_name"]) for row in manifest}) == [
        ("col_0001~a", 1, "Stage"), ("col_0001~b", 2, "System"),
    ]

    # And the audit links each derived column to its source, which records that it was segmented
    entries = {entry["column_key"]: entry for entry in audit["mappings"]}
    assert entries["col_0001"] == {
        "column_key": "col_0001", "source_column_name": "stage", "mapping_source": "segmented",
        "maps_values": False,
    }
    assert entries["col_0001~a"] == {
        "column_key": "col_0001~a", "source_column_name": "stage", "output_column_name": "Stage",
        "cde_key": "tumor_stage", "cde_description": "Tumor stage", "cde_type": "pv",
        "mapping_source": "segmented", "maps_values": True, "source_column_key": "col_0001",
        "segmentation_examples": [{"source_value": "IIIA (AJCC 8)", "value": "IIIA"}],
    }
    assert entries["col_0001~b"]["source_column_key"] == "col_0001"
    assert sorted(entries) == ["col_0000", "col_0001", "col_0001~a", "col_0001~b", "col_0002"]


@pytest.mark.usefixtures("segmentation_model", "segmentation_on")
async def test_segmenter_failure_fails_the_job_with_a_safe_message(
    app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a saved segmentation and a segmenter that fails
    segmenter, provider = _RecordingSegmenter(fail=True), _Provider()
    _install(monkeypatch, segmenter, provider)
    file_id = await _analyzed(app_client)
    assert (await _save_choices(app_client, file_id, {"col_0001": _segmentation()})).status_code == 200

    # When Stage 3 runs
    job = await _harmonized(app_client, file_id)

    # Then the durable job failed with the generic safe message, and nothing was harmonized or published
    assert (job["status"], job["detail"]) == ("failed", "Harmonization failed. Please retry.")
    assert "secret" not in json.dumps(job)
    assert provider.requests == []
    storage, user = deps.get_workflow_storage(), deps.get_user_context()
    assert storage.artifact_version(user, file_id, WorkflowFile.SEGMENTED_DATASET) is None
    assert storage.artifact_version(user, file_id, WorkflowFile.HARMONIZED_OUTPUT) is None


@pytest.mark.parametrize(
    "parts_by_value",
    [
        {value: {SegmentLetter.A: "IIIA", SegmentLetter.C: "x"} for value in ("IIIA (AJCC 8)", "IV (AJCC 7)", "iv")},
        {"IIIA (AJCC 8)": {SegmentLetter.A: "IIIA"}},
    ],
    ids=["unknown-letter", "missing-value"],
)
@pytest.mark.usefixtures("segmentation_model", "segmentation_on")
async def test_segmenter_result_that_does_not_fit_fails_the_job(
    app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, parts_by_value: dict[str, dict[SegmentLetter, str]],
) -> None:
    # Given a saved segmentation and a segmenter whose result does not fit it
    provider = _Provider()
    _install(monkeypatch, _FixedSegmenter(parts_by_value), provider)
    file_id = await _analyzed(app_client)
    assert (await _save_choices(app_client, file_id, {"col_0001": _segmentation()})).status_code == 200

    # When Stage 3 runs
    job = await _harmonized(app_client, file_id)

    # Then the job failed with the generic safe message, and nothing was harmonized or published
    assert (job["status"], job["detail"]) == ("failed", "Harmonization failed. Please retry.")
    assert provider.requests == []
    storage, user = deps.get_workflow_storage(), deps.get_user_context()
    assert storage.artifact_version(user, file_id, WorkflowFile.SEGMENTED_DATASET) is None
    assert storage.artifact_version(user, file_id, WorkflowFile.HARMONIZED_OUTPUT) is None


@pytest.mark.usefixtures("segmentation_model", "segmentation_on")
async def test_whitespace_only_source_cell_is_not_segmented(
    app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a stage column with a whitespace-only cell
    segmenter = _RecordingSegmenter()
    _install(monkeypatch, segmenter, _Provider())
    file_id = await _analyzed(app_client, b"id,stage,site\n1,IIIA (AJCC 8),Lung\n2,   ,Breast\n")
    assert (await _save_choices(app_client, file_id, {"col_0001": _segmentation()})).status_code == 200

    # When Stage 3 harmonizes the plan
    assert (await _harmonized(app_client, file_id))["status"] == "succeeded"

    # Then the segmenter never saw that cell, and its derived cells are empty
    assert segmenter.calls == [("col_0001", ("IIIA (AJCC 8)",))]
    storage, user = deps.get_workflow_storage(), deps.get_user_context()
    segmented = read_review_dataset(storage, user, _stored_state(file_id), Path("unused-upload.csv"))
    assert segmented.rows == [["1", "IIIA", "AJCC 8", "Lung"], ["2", "", "", "Breast"]]


@pytest.mark.usefixtures("segmentation_model", "segmentation_on")
async def test_superseded_worker_cannot_publish_the_segmented_dataset(
    app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a Stage 3 worker held inside segmentation
    segmenter = _BlockingSegmenter()
    _install(monkeypatch, segmenter, _Provider())
    file_id = await _analyzed(app_client)
    assert (await _save_choices(app_client, file_id, {"col_0001": _segmentation()})).status_code == 200
    accepted = await app_client.post("/stage-3/harmonize", json={"file_id": file_id})
    assert accepted.status_code == 200, accepted.text
    await asyncio.wait_for(segmenter.started.wait(), timeout=3)

    # When the curator saves a different plan, and then the worker continues
    edited = _segmentation(parts=[
        {"letter": "A", "cde_key": "tumor_stage", "output_name": "Tumor Stage"},
        {"letter": "B", "cde_key": "staging_system", "output_name": "System"},
    ])
    assert (await _save_choices(app_client, file_id, {"col_0001": edited})).status_code == 200
    segmenter.release.set()
    job = await _wait_for_stage_three_job(app_client, accepted.json()["job_id"], file_id)

    # Then the old worker fails, and neither the segmented dataset nor the output is published
    assert job["status"] == "failed"
    storage, user = deps.get_workflow_storage(), deps.get_user_context()
    assert storage.artifact_version(user, file_id, WorkflowFile.SEGMENTED_DATASET) is None
    assert storage.artifact_version(user, file_id, WorkflowFile.HARMONIZED_OUTPUT) is None


@pytest.mark.usefixtures("segmentation_model")
async def test_plan_stored_as_schema_3_by_an_older_release_harmonizes_as_before(
    app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given an analyzed upload whose plan is a schema 3 record as the release before segmentation wrote it
    segmenter, provider = _RecordingSegmenter(), _Provider()
    _install(monkeypatch, segmenter, provider)
    file_id = await _analyzed(app_client)
    storage, user = deps.get_workflow_storage(), deps.get_user_context()
    stored = storage.read_json(user, file_id, WorkflowFile.WORKFLOW_STATE)
    assert stored is not None and isinstance(stored.data, dict)
    assert stored.data["schema_version"] == 3
    storage.write_json(
        user, file_id, WorkflowFile.WORKFLOW_STATE,
        {
            **stored.data,
            "manual_overrides": {"col_0000": None, "col_0001": "tumor_stage", "col_0002": None},
            "column_renames": {"col_0001": "Stage"},
        },
        expected_version=stored.version,
    )

    # When Stage 3 harmonizes it and Stage 5 exports
    assert (await _harmonized(app_client, file_id))["status"] == "succeeded"
    download = await app_client.post("/stage-5/download", json={"file_id": file_id})
    assert download.status_code == 200, download.text

    # Then nothing is segmented, and the output is the unsegmented harmonized table
    assert segmenter.calls == []
    assert storage.artifact_version(user, file_id, WorkflowFile.SEGMENTED_DATASET) is None
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        name = next(n for n in archive.namelist() if n.endswith(".csv"))
        table = list(csv.reader(io.StringIO(archive.read(name).decode())))
    assert table == [
        ["id", "Stage", "site"],
        ["1", "IIIA (AJCC 8)", "Lung"], ["2", "IV (AJCC 7)", "Breast"],
        ["3", "IIIA (AJCC 8)", "Lung"], ["4", "IV", "Heart"],
    ]
    assert _stored_state(file_id).to_store()["schema_version"] == 3


@pytest.mark.usefixtures("segmentation_model", "segmentation_on")
async def test_editing_the_segmentation_after_a_run_makes_review_out_of_date(
    app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a successful run of one segmentation
    _install(monkeypatch, _RecordingSegmenter(), _Provider())
    file_id = await _analyzed(app_client)
    assert (await _save_choices(app_client, file_id, {"col_0001": _segmentation()})).status_code == 200
    assert (await _harmonized(app_client, file_id))["status"] == "succeeded"
    assert (await app_client.post("/stage-4/rows", json={"file_id": file_id})).status_code == 200

    # When the curator renames one part
    edited = _segmentation(parts=[
        {"letter": "A", "cde_key": "tumor_stage", "output_name": "Tumor Stage"},
        {"letter": "B", "cde_key": "staging_system", "output_name": "System"},
    ])
    assert (await _save_choices(app_client, file_id, {"col_0001": edited})).status_code == 200

    # Then Stages 4 and 5 report that the result is out of date
    rows = await app_client.post("/stage-4/rows", json={"file_id": file_id})
    summary = await app_client.post("/stage-5/summary", json={"file_id": file_id})
    for response in (rows, summary):
        assert response.status_code == 409, response.text
        assert "out of date" in response.json()["detail"]


def _storage(backend: str, tmp_path: Path) -> WorkflowStorage:
    if backend == "s3":
        return S3WorkflowStorage(bucket="bucket", prefix="app", client=FakeS3Client())
    return LocalWorkflowStorage(tmp_path / "workflow_storage")


@pytest.mark.parametrize("backend", ["local", "s3"])
async def test_segmented_dataset_artifact_has_local_and_s3_parity(backend: str, tmp_path: Path) -> None:
    # Given a workflow on each storage backend and a plan that segments one column
    storage = _storage(backend, tmp_path)
    user = UserContext(user_id="alice")
    file_id = dataset_workflow_id()
    storage.create_workflow(user, file_id)
    spec = SegmentationSpec(
        column_key_from_string("col_0000"),
        (SegmentPart(SegmentLetter.A, "a", "A"), SegmentPart(SegmentLetter.B, "b", "B")),
    )
    state = WorkflowState.from_data_model_version(
        file_id, DataModelVersionReference("model", "1"), ColumnMappingManifest.empty(),
    ).with_mapping_choices(ConfirmedMappingChoices.from_raw({}, {}, {spec.source_key: spec}))
    dataset = _segmented_fixture()
    path = tmp_path / "segmented.parquet"
    write_segmented_dataset(path, dataset)
    assert storage.artifact_version(user, file_id, WorkflowFile.SEGMENTED_DATASET) is None

    # When the dataset is published, read back, and then replaced with a stale version
    save_segmented_dataset(storage, user, file_id, path, None)
    restored = read_review_dataset(storage, user, state, tmp_path / "unused.csv")
    with pytest.raises(WorkflowConflictError):
        save_segmented_dataset(storage, user, file_id, path, None)

    # Then both backends return the same dataset and reject the stale replacement
    assert restored == dataset


def _segmented_fixture():
    from netrias_client import TabularColumn, TabularDataset, TabularFormat

    return TabularDataset(
        columns=[TabularColumn("col_0000~a", 0, "A"), TabularColumn("col_0000~b", 1, "B")],
        rows=[[" x ", ""], ["y", "z"]],
        source_format=TabularFormat.CSV,
    )


async def _analyzed_workbook(client: AsyncClient, sheets: dict[str, list[list[object]]]) -> DatasetWorkflowId:
    file_id = await upload_content(client, create_xlsx_content(sheets), "stages.xlsx", TEST_XLSX_CONTENT_TYPE)
    analyzed = await client.post(
        "/stage-1/analyze",
        json={
            "file_id": file_id, "data_model_key": TEST_TARGET_SCHEMA,
            "external_version_number": TEST_TARGET_EXTERNAL_VERSION_NUMBER, "sheet_name": "Patients",
        },
    )
    assert analyzed.status_code == 200, analyzed.text
    return file_id


async def _downloaded_workbook(client: AsyncClient, file_id: str) -> Workbook:
    download = await client.post("/stage-5/download", json={"file_id": file_id})
    assert download.status_code == 200, download.text
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        workbook_bytes = archive.read(next(n for n in archive.namelist() if n.endswith(".xlsx")))
    return load_workbook(io.BytesIO(workbook_bytes))


def _harmonized_workbook(file_id: str) -> Workbook:
    storage, user = deps.get_workflow_storage(), deps.get_user_context()
    with storage.materialize_artifact(user, file_id, WorkflowFile.HARMONIZED_OUTPUT) as path:
        return load_workbook(path)


def _sheet_values(workbook: Workbook, title: str) -> list[list[object]]:
    return [list(row) for row in workbook[title].iter_rows(values_only=True)]


@pytest.mark.usefixtures("segmentation_model", "segmentation_on")
async def test_segmented_workbook_exports_derived_columns_and_keeps_other_sheets(
    app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a workbook whose selected sheet has a stage column, and a second sheet
    _install(monkeypatch, _RecordingSegmenter(), _Provider())
    rows: list[list[object]] = [list(row) for row in csv.reader(io.StringIO(_SOURCE_CSV.decode()))]
    file_id = await _analyzed_workbook(app_client, {"Patients": rows, "Notes": [["keep"], ["me"]]})
    assert (await _save_choices(app_client, file_id, {"col_0001": _segmentation()})).status_code == 200

    # When Stage 3 harmonizes and Stage 5 exports
    assert (await _harmonized(app_client, file_id))["status"] == "succeeded"
    workbook = await _downloaded_workbook(app_client, file_id)

    # Then the selected sheet has the derived columns in place, and the other sheet is kept
    assert [[cell or "" for cell in row] for row in _sheet_values(workbook, "Patients")] == [
        ["id", "Stage", "System", "site"],
        ["1", "IIIA", "AJCC 8", "Lung"], ["2", "IV", "AJCC 7", "Breast"],
        ["3", "IIIA", "AJCC 8", "Lung"], ["4", "IV", "", "Heart"],
    ]
    assert _sheet_values(workbook, "Notes") == [["keep"], ["me"]]


@pytest.mark.usefixtures("segmentation_model", "segmentation_on")
async def test_segmented_workbook_keeps_native_numbers_dates_and_formulas(
    app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a workbook with an int, a date, a float, and formulas that read columns left and right of the
    # segmented stage column, plus a formula on another sheet that reads the selected sheet
    _install(monkeypatch, _RecordingSegmenter(), _Provider())
    visit = datetime(2024, 3, 1, 9, 30)
    patients: list[list[object]] = [
        ["id", "stage", "visit", "score", "double_id", "score_x10"],
        [1, "IIIA (AJCC 8)", visit, 2.5, "=A2*2", "=d2*10"],
        [2, "iv", visit, 4.0, "=A3*2", "=SUM($D$2:D3)"],
    ]
    file_id = await _analyzed_workbook(app_client, {"Patients": patients, "Notes": [["=patients!D2"]]})
    overrides: dict[str, str | None] = {f"col_000{index}": None for index in (0, 2, 3, 4, 5)}
    saved = await _save_choices(app_client, file_id, {"col_0001": _segmentation()}, overrides)
    assert saved.status_code == 200, saved.text

    # When Stage 3 harmonizes and Stage 5 exports
    assert (await _harmonized(app_client, file_id))["status"] == "succeeded"

    # Then, in both the Stage 3 output and the export, only the stage column changed: other cells keep their
    # native types and values, and formulas still read the same cells after the derived columns were inserted
    expected_patients: list[list[object]] = [
        ["id", "Stage", "System", "visit", "score", "double_id", "score_x10"],
        [1, "IIIA", "AJCC 8", visit, 2.5, "=A2*2", "=E2*10"],
        [2, "IV", None, visit, 4, "=A3*2", "=SUM($E$2:E3)"],
    ]
    for workbook in (_harmonized_workbook(file_id), await _downloaded_workbook(app_client, file_id)):
        values = _sheet_values(workbook, "Patients")
        assert values == expected_patients
        assert [type(value) for value in values[1]] == [int, str, str, datetime, float, str, str]
        assert _sheet_values(workbook, "Notes") == [["=patients!E2"]]


@pytest.mark.usefixtures("segmentation_model", "segmentation_on")
async def test_segmented_workbook_clears_absent_parts_and_writes_literal_text(
    app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a workbook whose first derived part is absent for one value and literal text for another
    segmenter = _FixedSegmenter({
        "unsplit original": {SegmentLetter.B: "AJCC 8"},
        "unapproved text": {SegmentLetter.A: "=1+1"},
    })
    _install(monkeypatch, segmenter, _Provider())
    file_id = await _analyzed_workbook(app_client, {
        "Patients": [["id", "stage", "site"], ["1", "unsplit original", "Lung"], ["2", "unapproved text", "Heart"]],
    })
    saved = await _save_choices(app_client, file_id, {"col_0001": _segmentation(parts=[
        {"letter": "A", "cde_key": "tumor_stage", "output_name": "=Stage"},
        {"letter": "B", "cde_key": "staging_system", "output_name": "System"},
    ], examples=[])})
    assert saved.status_code == 200, saved.text

    # When Stage 3 harmonizes and Stage 5 exports the workbook
    assert (await _harmonized(app_client, file_id))["status"] == "succeeded"

    # Then both XLSX files have a blank in place of the old value and represent new text as text
    for workbook in (_harmonized_workbook(file_id), await _downloaded_workbook(app_client, file_id)):
        sheet = workbook["Patients"]
        assert sheet["B2"].value is None
        assert sheet["C2"].value == "AJCC 8"
        assert (sheet["B1"].value, sheet["B1"].data_type) == ("=Stage", "s")
        assert (sheet["B3"].value, sheet["B3"].data_type) == ("=1+1", "s")


@pytest.mark.parametrize("formula", [
    pytest.param("=SUM(Patients!C2#)", id="spill"),
    pytest.param(DataTableFormula(ref="A1:C2", r1="C2"), id="what-if-table"),
])
@pytest.mark.usefixtures("segmentation_model", "segmentation_on")
async def test_workbook_with_unhandled_formula_is_rejected_before_saving(
    app_client: AsyncClient, formula: str | DataTableFormula,
) -> None:
    # Given a workbook with an unsupported formula on another sheet
    file_id = await _analyzed_workbook(app_client, {
        "Patients": [["id", "stage", "site"], ["1", "IV", "Lung"]],
        "Notes": [[formula]],
    })
    before = load_workflow_state(deps.get_workflow_storage(), deps.get_user_context(), file_id)
    assert before is not None

    # When the curator confirms choices that would segment the workbook
    response = await _save_choices(app_client, file_id, {"col_0001": _segmentation()})

    # Then the curator gets an actionable error and the plan remains unchanged
    assert response.status_code == 422, response.text
    assert response.json() == {
        "detail": "This workbook contains a formula Data Chord cannot adjust for segmentation. "
        "Replace unsupported formulas with values or upload a CSV.",
    }
    after = load_workflow_state(deps.get_workflow_storage(), deps.get_user_context(), file_id)
    assert after is not None and after.version == before.version



@pytest.mark.usefixtures("segmentation_model", "segmentation_on")
async def test_analysis_state_returns_saved_segmentations(
    app_client: AsyncClient,
) -> None:
    # Given a saved segmentation
    file_id = await _analyzed(app_client)
    initial = await app_client.get(f"/stage-1/analysis/{file_id}")
    assert initial.status_code == 200 and initial.json()["segmentations"] == {}
    assert (await _save_choices(app_client, file_id, {"col_0001": _segmentation()})).status_code == 200

    # When Stage 2 reloads the analysis state
    response = await app_client.get(f"/stage-1/analysis/{file_id}")

    # Then the segmentation comes back in the shape Stage 2 saves
    assert response.status_code == 200, response.text
    assert response.json()["segmentations"] == {"col_0001": _segmentation()}


# Five distinct present values in row order, a duplicate, and a blank cell.
_CHECK_CSV = b"id,stage\n1,IIIA (AJCC 8)\n2,\n3,IV (AJCC 7)\n4,IIIA (AJCC 8)\n5,iv\n6,IIB (AJCC 8)\n7,I (AJCC 6)\n"
_CHECK_PARTS = [
    {"letter": "A", "cde_key": "tumor_stage", "output_name": "Stage"},
    {"letter": "B", "cde_key": "staging_system", "output_name": "System"},
]


class _SpecRecordingSegmenter:
    """Record each spec and its values; fail on request with provider text that must not leak."""

    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple[SegmentationSpec, tuple[str, ...]]] = []
        self._fail = fail

    async def segment(self, spec: SegmentationSpec, distinct_values: tuple[str, ...]) -> SegmentationResult:
        self.calls.append((spec, distinct_values))
        if self._fail:
            raise SegmentationError("secret provider text")
        return await FakeSegmenter().segment(spec, distinct_values)


async def _check(client: AsyncClient, file_id: str, extra: dict[str, object] | None = None):
    return await client.post(
        "/stage-2/segmentation/check",
        json={"file_id": file_id, "source_column_key": "col_0001", "parts": _CHECK_PARTS, **(extra or {})},
    )


def _stored_versions(file_id: str) -> dict[WorkflowFile, object]:
    """The version of every durable workflow file, so a test can prove nothing was written."""
    storage, user = deps.get_workflow_storage(), deps.get_user_context()
    versions: dict[WorkflowFile, object] = {}
    for kind in WorkflowFile:
        if kind.is_json:
            stored = storage.read_json(user, file_id, kind)
            versions[kind] = stored.version if stored is not None else None
        else:
            versions[kind] = storage.artifact_version(user, file_id, kind)
    return versions


@pytest.mark.usefixtures("segmentation_model")
async def test_check_is_rejected_when_segmentation_is_off(
    app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given an analyzed upload, with segmentation not enabled
    segmenter = _SpecRecordingSegmenter()
    monkeypatch.setattr(deps, "_segmenter", segmenter)
    file_id = await _analyzed(app_client, _CHECK_CSV)

    # When the browser checks a draft segmentation
    response = await _check(app_client, file_id)

    # Then the request is invalid and the segmenter is not called
    assert (response.status_code, response.json()["detail"]) == (422, GENERIC_API_ERROR_DETAIL)
    assert segmenter.calls == []


@pytest.mark.parametrize(
    "extra",
    [
        {"parts": [_CHECK_PARTS[0]]},
        {"parts": [_CHECK_PARTS[0], {"letter": "B", "cde_key": "free_text", "output_name": "Notes"}]},
        {"parts": [_CHECK_PARTS[0], {"letter": "C", "cde_key": "staging_system", "output_name": "System"}]},
        {"source_column_key": "col_0009"},
        {"examples": [{"source_value": "iv", "parts": {"C": "IV"}}]},
    ],
    ids=["one-part", "pass-through-cde", "letter-gap", "unknown-column", "unknown-example-letter"],
)
@pytest.mark.usefixtures("segmentation_model", "segmentation_on")
async def test_check_rejects_an_invalid_draft_with_422(
    app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, extra: dict[str, object],
) -> None:
    # Given an analyzed upload with segmentation enabled
    segmenter = _SpecRecordingSegmenter()
    monkeypatch.setattr(deps, "_segmenter", segmenter)
    file_id = await _analyzed(app_client, _CHECK_CSV)

    # When the browser checks a draft that breaks one rule
    response = await _check(app_client, file_id, extra)

    # Then the draft is rejected before the segmenter runs
    assert response.status_code == 422, response.text
    assert segmenter.calls == []


@pytest.mark.usefixtures("segmentation_model", "segmentation_on")
async def test_check_segments_three_samples_with_the_preferred_value_first_and_saves_nothing(
    app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given an analyzed upload with five distinct stage values
    segmenter = _SpecRecordingSegmenter()
    monkeypatch.setattr(deps, "_segmenter", segmenter)
    file_id = await _analyzed(app_client, _CHECK_CSV)
    stored_before = _stored_versions(file_id)

    # When the browser checks the draft twice, preferring a later value
    first = await _check(app_client, file_id, {"preferred_value": "iv"})
    second = await _check(app_client, file_id, {"preferred_value": "iv"})

    # Then each response has the preferred value, then the next values in row order, and a missing part is null
    assert first.status_code == 200, first.text
    assert first.json() == {
        "samples": [
            {"source_value": "iv", "parts": {"A": "iv", "B": None}},
            {"source_value": "IIIA (AJCC 8)", "parts": {"A": "IIIA", "B": "AJCC 8"}},
            {"source_value": "IV (AJCC 7)", "parts": {"A": "IV", "B": "AJCC 7"}},
        ],
    }
    assert second.json() == first.json()
    assert [values for _, values in segmenter.calls] == [("iv", "IIIA (AJCC 8)", "IV (AJCC 7)")] * 2

    # And the check saved nothing
    assert _stored_versions(file_id) == stored_before


@pytest.mark.usefixtures("segmentation_model", "segmentation_on")
async def test_check_without_a_preferred_value_uses_the_first_values_in_row_order(
    app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given an analyzed upload with segmentation enabled
    segmenter = _SpecRecordingSegmenter()
    monkeypatch.setattr(deps, "_segmenter", segmenter)
    file_id = await _analyzed(app_client, _CHECK_CSV)

    # When the browser checks with a preferred value the column does not have
    response = await _check(app_client, file_id, {"preferred_value": "not in the column"})

    # Then the samples are the first three distinct present values in row order
    assert response.status_code == 200, response.text
    assert [sample["source_value"] for sample in response.json()["samples"]] == [
        "IIIA (AJCC 8)", "IV (AJCC 7)", "iv",
    ]


@pytest.mark.usefixtures("segmentation_model", "segmentation_on")
async def test_check_passes_the_curators_examples_to_the_segmenter(
    app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given an analyzed upload with segmentation enabled
    segmenter = _SpecRecordingSegmenter()
    monkeypatch.setattr(deps, "_segmenter", segmenter)
    file_id = await _analyzed(app_client, _CHECK_CSV)

    # When the browser checks with a correction for one sample value
    response = await _check(
        app_client, file_id, {"examples": [{"source_value": "iv", "parts": {"A": "IV", "B": "AJCC 8"}}]},
    )

    # Then the segmenter receives the example, and the sample follows it
    assert response.status_code == 200, response.text
    [(spec, _)] = segmenter.calls
    assert [(example.source_value, dict(example.parts)) for example in spec.examples] == [
        ("iv", {SegmentLetter.A: "IV", SegmentLetter.B: "AJCC 8"}),
    ]
    assert response.json()["samples"][2] == {"source_value": "iv", "parts": {"A": "IV", "B": "AJCC 8"}}


@pytest.mark.usefixtures("segmentation_model", "segmentation_on")
async def test_check_reports_a_segmenter_failure_as_503_with_a_safe_message(
    app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a segmenter that fails
    monkeypatch.setattr(deps, "_segmenter", _SpecRecordingSegmenter(fail=True))
    file_id = await _analyzed(app_client, _CHECK_CSV)
    stored_before = _stored_versions(file_id)

    # When the browser checks a draft
    response = await _check(app_client, file_id)

    # Then the response is a generic 503 that does not leak the provider text, and nothing is saved
    assert (response.status_code, response.json()["detail"]) == (503, GENERIC_API_ERROR_DETAIL)
    assert "secret" not in response.text
    assert _stored_versions(file_id) == stored_before


@pytest.mark.parametrize(("flag", "enabled"), [("false", False), ("true", True)])
async def test_stage_two_page_offers_segmentation_only_when_enabled(
    app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, flag: str, enabled: bool,
) -> None:
    # Given an analyzed upload and the segmentation flag set one way
    monkeypatch.setenv("DATA_CHORD_SEGMENTATION_ENABLED", flag)
    file_id = await _analyzed(app_client)

    # When the browser loads the Stage 2 page
    response = await app_client.get(f"/stage-2?file_id={file_id}")

    # Then the page config tells the script whether to show Segment buttons, and the dialog styles load only then
    assert response.status_code == 200, response.text
    assert f"segmentationEnabled: {json.dumps(enabled)}," in response.text
    assert ("segment_dialog.css" in response.text) is enabled
    assert ("mapping-list--segmentable" in response.text) is enabled


@pytest.mark.usefixtures("segmentation_model", "segmentation_on")
async def test_check_rejects_another_users_workflow(
    app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given an analyzed upload owned by the default user
    segmenter = _SpecRecordingSegmenter()
    monkeypatch.setattr(deps, "_segmenter", segmenter)
    file_id = await _analyzed(app_client, _CHECK_CSV)

    # When another user checks a draft for that file_id
    response = await app_client.post(
        "/stage-2/segmentation/check",
        json={"file_id": file_id, "source_column_key": "col_0001", "parts": _CHECK_PARTS},
        headers={"X-Data-Chord-User-ID": "different-user"},
    )

    # Then access is denied and the segmenter is not called
    assert (response.status_code, response.text) == (403, "Forbidden")
    assert segmenter.calls == []


@pytest.mark.usefixtures("segmentation_model")
async def test_permissible_values_come_from_the_reference_model_without_reading_the_upload(
    app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given an analyzed upload, and an upload reader that must not be used
    file_id = await _analyzed(app_client)
    upload_reader = Mock(side_effect=AssertionError("the upload was read"))
    monkeypatch.setattr("src.stage_2_review_columns.use_cases.open_upload_artifact", upload_reader)

    # When the dialog asks for a PV CDE's permissible values
    response = await app_client.get(f"/stage-2/permissible-values/{file_id}/staging_system")

    # Then the values are sorted, and the upload was not read
    assert response.status_code == 200, response.text
    assert response.json() == {"cde_key": "staging_system", "permissible_values": ["AJCC 7", "AJCC 8"]}
    assert upload_reader.call_count == 0


@pytest.mark.parametrize("cde_key", ["free_text", "not_a_cde"], ids=["pass-through-cde", "unknown-cde"])
@pytest.mark.usefixtures("segmentation_model")
async def test_permissible_values_are_not_found_for_a_cde_without_them(
    app_client: AsyncClient, cde_key: str,
) -> None:
    # Given an analyzed upload
    file_id = await _analyzed(app_client)

    # When the dialog asks for the values of a CDE that has none
    response = await app_client.get(f"/stage-2/permissible-values/{file_id}/{cde_key}")

    # Then the response is not found
    assert (response.status_code, response.json()["detail"]) == (404, GENERIC_API_ERROR_DETAIL)


@pytest.mark.usefixtures("segmentation_model")
async def test_permissible_values_reject_another_users_workflow(app_client: AsyncClient) -> None:
    # Given an analyzed upload owned by the default user
    file_id = await _analyzed(app_client)

    # When another user asks for permissible values through that file_id
    response = await app_client.get(
        f"/stage-2/permissible-values/{file_id}/staging_system",
        headers={"X-Data-Chord-User-ID": "different-user"},
    )

    # Then access is denied
    assert (response.status_code, response.text) == (403, "Forbidden")
