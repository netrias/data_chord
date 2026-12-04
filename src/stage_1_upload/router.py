"""HTTP routes for dataset upload and column analysis."""

from __future__ import annotations

import asyncio
import errno
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, NoReturn

from fastapi import APIRouter, BackgroundTasks, File, Form, HTTPException, Request, UploadFile, status
from fastapi.concurrency import contextmanager_in_threadpool, run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse

import src.app.dependencies as dependencies
from src.api.schemas import SegmentationPayload
from src.app.demo_mode import get_demo_upload
from src.app.dependencies import get_upload_constraints
from src.domain.cde import CDEInfo, DataModelSummary
from src.domain.cde_catalog import CdeCatalog
from src.domain.cde_pv_catalog import CdePvCatalog
from src.domain.cde_recommendation import ProfiledColumn, RecommendationUnavailableError
from src.domain.column_profile import ColumnProfile
from src.domain.columns import ColumnIdentity, column_key_from_string
from src.domain.dataset_workflow_ids import DatasetWorkflowId, dataset_workflow_id_from_string, new_dataset_workflow_id
from src.domain.manifest import ColumnMappingManifest
from src.domain.match_counts import column_value_overlap_ratio
from src.domain.reference_data import ReferenceDataError, ReferenceModel, ReferenceModelNotFoundError
from src.domain.upload_integrity import UploadFingerprint
from src.domain.workflow_state import WorkflowState
from src.observability.events import (
    WorkflowEvent,
    WorkflowOperation,
    WorkflowOutcome,
    WorkflowStage,
    log_workflow_event,
)
from src.persistence.harmonization_job_store import HarmonizationJobUnreadableError, load_harmonization_job
from src.persistence.workflow_artifacts import (
    open_upload_artifact,
    save_upload_artifacts,
    stage_upload,
)
from src.persistence.workflow_state_store import (
    LoadedWorkflowState,
    load_workflow_state,
    save_initial_workflow_state,
)
from src.settings import ApplicationMode, get_application_mode
from src.shared.jinja import templates_for_stage
from src.shared.model_recovery import REFERENCE_UNAVAILABLE_DETAIL, model_recovery_path, retired_model_response
from src.storage import (
    UnsupportedUploadError,
    UploadedFileMeta,
    UploadStorage,
    UploadTooLargeError,
    UserContext,
    WorkflowStorage,
    WorkflowStorageFullError,
    describe_constraints,
    resolve_selected_sheet,
)
from src.storage.file_operation import run_file_operation
from src.storage.workflow_cleanup import WorkflowCleanup

from .schemas import (
    AnalyzeRequest,
    AnalyzeResponse,
    ColumnOverlapRatio,
    ColumnSummary,
    SheetPreview,
    UploadResponse,
)
from .services import analyze_columns, read_workbook_sheet_previews

MODULE_DIR = Path(__file__).parent
TEMPLATE_DIR = MODULE_DIR / "templates"

_upload_constraints = get_upload_constraints()
_templates = templates_for_stage(TEMPLATE_DIR)
_router_logger = logging.getLogger(__name__)

stage_one_router = APIRouter(prefix="/stage-1", tags=["Stage 1 Upload"])


@stage_one_router.get("", response_class=HTMLResponse, name="stage_one_upload_page")
async def render_stage_one(
    request: Request,
    file_id: str | None = None,
    reselect_model: bool = False,
) -> HTMLResponse:
    demo_upload = None
    if get_application_mode() is ApplicationMode.DEMO:
        with get_demo_upload() as sample:
            demo_upload = (await _upload_response(sample)).model_dump(mode="json")
    context = {
        "request": request,
        "ui_constraints": describe_constraints(_upload_constraints),
        "demo_upload": demo_upload,
        "reselect_model": reselect_model,
        "recovery": await _load_model_recovery(file_id) if reselect_model and file_id else None,
    }
    return _templates.TemplateResponse(request, "stage_1_upload.html", context)


@stage_one_router.get(
    "/data-models",
    response_model=list[DataModelSummary],
    name="stage_one_data_models",
)
async def list_data_models() -> list[DataModelSummary]:
    """Decouples frontend from model list changes; labels may vary by deployment."""
    try:
        return list(await run_in_threadpool(dependencies.get_reference_data_repository().list_models))
    except ReferenceDataError:
        _router_logger.warning("Reference data unavailable")
        raise HTTPException(
            status_code=503,
            detail="Data models are currently unavailable. Please try again later.",
        ) from None


@stage_one_router.post(
    "/upload",
    response_model=UploadResponse,
    status_code=status.HTTP_201_CREATED,
    name="stage_one_upload_upload",
)
async def upload_dataset(
    background_tasks: BackgroundTasks,
    file: Annotated[UploadFile, File(...)],
    expected_sha256: Annotated[str, Form(min_length=64, max_length=64, pattern=r"^[0-9a-fA-F]{64}$")],
    expected_size_bytes: Annotated[int, Form(ge=0)],
) -> UploadResponse:
    if get_application_mode() is ApplicationMode.DEMO:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Demo mode uses the packaged sample file.",
        )
    storage = dependencies.get_upload_storage()
    cleanup = dependencies.get_workflow_cleanup()
    user = dependencies.get_user_context()
    dataset_workflow_id = new_dataset_workflow_id()
    log_workflow_event(
        WorkflowEvent(
            stage=WorkflowStage.STAGE_1,
            operation=WorkflowOperation.UPLOAD,
            outcome=WorkflowOutcome.STARTED,
            file_id=dataset_workflow_id,
            metadata={"content_type": file.content_type or "unknown"},
        ),
        user,
    )
    try:
        workflow_storage = dependencies.get_workflow_storage()
        expected = UploadFingerprint(expected_sha256, expected_size_bytes)
        async with (
            _upload_lease(cleanup),
            stage_upload(storage, workflow_storage, file, dataset_workflow_id, expected) as meta,
        ):
            workflow_storage.create_workflow(user, meta.dataset_workflow_id)
            save_upload_artifacts(workflow_storage, user, storage, meta)
            response = await _upload_response(meta)
    except Exception as exc:
        _raise_upload_error(exc, user, dataset_workflow_id)
    log_workflow_event(
        WorkflowEvent(
            stage=WorkflowStage.STAGE_1,
            operation=WorkflowOperation.UPLOAD,
            outcome=WorkflowOutcome.COMPLETED,
            file_id=meta.file_id,
            metadata={
                "size_bytes": meta.size_bytes,
                "content_type": meta.content_type,
                "tabular_format": meta.tabular_format.value,
                "sheet_count": len(meta.sheet_names),
                "integrity_verified": meta.verification is not None,
            },
        ),
        user,
    )
    if cleanup is not None:
        background_tasks.add_task(cleanup.run_safely)

    return response


async def _upload_response(meta: UploadedFileMeta) -> UploadResponse:
    return UploadResponse(
        file_id=meta.file_id,
        file_name=meta.original_name,
        human_size=meta.human_size,
        content_type=meta.content_type,
        uploaded_at=meta.uploaded_at,
        tabular_format=meta.tabular_format.value,
        sheet_names=meta.sheet_names,
        selected_sheet=meta.selected_sheet,
        verification=meta.verification,
        sheet_previews=await run_file_operation(_load_sheet_previews_safe, meta),
    )


async def _load_model_recovery(file_id: str) -> dict[str, object] | None:
    try:
        workflow_id = dataset_workflow_id_from_string(file_id)
    except ValueError:
        return None
    user = dependencies.get_user_context()
    workflow_storage = dependencies.get_workflow_storage()
    source = open_upload_artifact(dependencies.get_upload_storage(), workflow_storage, user, workflow_id)
    async with contextmanager_in_threadpool(source) as meta:
        if meta is None:
            return None
        upload = await _upload_response(meta)
    workflow = await run_in_threadpool(load_workflow_state, workflow_storage, user, workflow_id)
    if workflow and workflow.state.selected_sheet:
        upload.selected_sheet = workflow.state.selected_sheet
    completed_job = await run_in_threadpool(_completed_recovery_job, workflow_storage, user, workflow_id, workflow)
    return {"upload": upload.model_dump(mode="json"), "completedJobId": completed_job}


def _completed_recovery_job(
    storage: WorkflowStorage, user: UserContext, file_id: DatasetWorkflowId, workflow: LoadedWorkflowState | None
) -> str | None:
    if workflow is None:
        return None
    try:
        saved_job = load_harmonization_job(storage, user, file_id)
    except HarmonizationJobUnreadableError:
        return None
    if saved_job is None or not saved_job.job.is_completed_for_plan(workflow.version.value):
        return None
    return saved_job.job.polling_job_id


@stage_one_router.post(
    "/analyze",
    response_model=AnalyzeResponse,
    name="stage_one_upload_analyze",
)
async def analyze_dataset(payload: AnalyzeRequest) -> AnalyzeResponse | JSONResponse:
    storage = dependencies.get_upload_storage()
    user = dependencies.get_user_context()
    log_workflow_event(
        WorkflowEvent(
            stage=WorkflowStage.STAGE_1,
            operation=WorkflowOperation.ANALYZE,
            outcome=WorkflowOutcome.STARTED,
            file_id=payload.file_id,
            metadata={
                "data_model_key": payload.data_model_key,
                "external_version_number": payload.external_version_number,
            },
        ),
        user,
    )
    workflow_storage = dependencies.get_workflow_storage()
    data_model_version = payload.data_model_version()
    try:
        analyzed = await _analyze_with_reference(storage, workflow_storage, payload, user)
    except ReferenceModelNotFoundError:
        return retired_model_response()
    analysis = analyzed.profile
    reference_model = analyzed.reference
    mapping_manifest = analyzed.manifest
    state = WorkflowState.from_data_model_version(
        analysis.file_id, data_model_version, mapping_manifest, selected_sheet=analysis.selected_sheet,
    )
    column_summaries = _build_column_summaries(
        analysis.profiles,
        mapping_manifest,
        reference_model.catalog,
        reference_model.pvs,
    )
    cde_targets = mapping_manifest.suggestions_by_column()
    saved = save_initial_workflow_state(workflow_storage, user, state)
    _log_analysis_results(payload.file_id, analysis.total_rows, analysis.columns, mapping_manifest)
    log_workflow_event(
        WorkflowEvent(
            stage=WorkflowStage.STAGE_1,
            operation=WorkflowOperation.ANALYZE,
            outcome=WorkflowOutcome.COMPLETED,
            file_id=payload.file_id,
            metadata={
                "total_rows": analysis.total_rows,
                "column_count": len(analysis.columns),
                "mapped_columns": len(mapping_manifest.records),
            },
        ),
        user,
    )

    return AnalyzeResponse(
        file_id=analysis.file_id,
        file_name=analysis.filename,
        plan_version=saved.version.value,
        external_version_number=data_model_version.external_version_number,
        total_rows=analysis.total_rows,
        columns=analysis.columns,
        column_summaries=column_summaries,
        cde_targets=cde_targets,
    )


@stage_one_router.get(
    "/analysis/{file_id}",
    response_model=AnalyzeResponse,
    name="stage_one_analysis_state",
)
async def load_analysis_state(request: Request, file_id: str) -> AnalyzeResponse | JSONResponse:
    """Rebuild browser analysis state without changing the durable workflow."""
    storage = dependencies.get_upload_storage()
    workflow_storage = dependencies.get_workflow_storage()
    user = dependencies.get_user_context()
    loaded_state = load_workflow_state(workflow_storage, user, file_id)
    if loaded_state is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found. Please rerun analysis.")
    state = loaded_state.state
    if state.mapping_manifest is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Workflow analysis is incomplete.")
    try:
        analysis, reference_model = await asyncio.gather(
            run_in_threadpool(_profile_stored_upload, storage, workflow_storage, user, file_id, state.selected_sheet),
            run_in_threadpool(
                dependencies.get_reference_data_repository().load_model,
                state.data_model_version,
            ),
        )
    except ReferenceModelNotFoundError:
        return retired_model_response(model_recovery_path(request, state.file_id))
    except ReferenceDataError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=REFERENCE_UNAVAILABLE_DETAIL,
        ) from exc
    choices = state.mapping_choices
    return AnalyzeResponse(
        file_id=analysis.file_id,
        file_name=analysis.filename,
        plan_version=loaded_state.version.value,
        external_version_number=state.data_model_version.external_version_number,
        total_rows=analysis.total_rows,
        columns=analysis.columns,
        column_summaries=_build_column_summaries(
            analysis.profiles,
            state.mapping_manifest,
            reference_model.catalog,
            reference_model.pvs,
        ),
        cde_targets=state.mapping_manifest.suggestions_by_column(),
        manual_overrides=(
            {str(key): value for key, value in choices.column_overrides.overrides.items()}
            if choices is not None
            else {}
        ),
        column_renames=(
            {str(key): value for key, value in choices.column_renames.renames.items()} if choices is not None else {}
        ),
        segmentations=(
            {str(key): SegmentationPayload.from_domain(spec) for key, spec in choices.segmentations.items()}
            if choices is not None
            else {}
        ),
    )


@dataclass(frozen=True)
class _UploadProfile:
    file_id: DatasetWorkflowId
    filename: str
    selected_sheet: str | None
    total_rows: int
    columns: list[ColumnSummary]
    profiles: dict[str, ColumnProfile]


def _profile_stored_upload(
    uploads: UploadStorage, storage: WorkflowStorage, user: UserContext, file_id: str, sheet_name: str | None,
) -> _UploadProfile:
    with open_upload_artifact(uploads, storage, user, file_id) as meta:
        if meta is None:
            _log_analyze_failed(user, file_id, "upload_not_found")
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Upload not found. Please upload again.")
        selected = _resolve_sheet_safe(meta, sheet_name)
        rows, columns, profiles = _analyze_columns_safe(meta.saved_path, file_id, selected)
        return _UploadProfile(meta.dataset_workflow_id, meta.original_name, selected, rows, columns, profiles)


def _resolve_sheet_safe(meta: UploadedFileMeta, sheet_name: str | None) -> str | None:
    try:
        return resolve_selected_sheet(meta, sheet_name)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


def _analyze_columns_safe(
    csv_path: Path, file_id: str, sheet_name: str | None
) -> tuple[int, list[ColumnSummary], dict[str, ColumnProfile]]:
    try:
        return analyze_columns(csv_path, sheet_name=sheet_name)
    except (UnicodeDecodeError, ValueError) as exc:
        _router_logger.warning("Upload failed validation during analysis", extra={"file_id": file_id})
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        _router_logger.exception("Upload missing on disk", extra={"file_id": file_id})
        raise HTTPException(status_code=status.HTTP_410_GONE, detail="Upload missing. Please upload again.") from exc


def _load_sheet_previews_safe(meta: UploadedFileMeta) -> dict[str, SheetPreview]:
    if not meta.sheet_names:
        return {}
    try:
        return read_workbook_sheet_previews(meta.saved_path, meta.sheet_names)
    except Exception as exc:
        _router_logger.warning(
            "Worksheet previews unavailable",
            extra={"file_id": meta.dataset_workflow_id, "error": type(exc).__name__},
        )
        return {}


def _build_column_summaries(
    profiles: dict[str, ColumnProfile],
    mapping_manifest: ColumnMappingManifest,
    cde_catalog: CdeCatalog,
    pv_sets: CdePvCatalog,
) -> dict[str, ColumnOverlapRatio]:
    """Analyze summaries are keyed by column_key so Stage 2 can render without row scans."""
    summaries: dict[str, ColumnOverlapRatio] = {}
    for column_key, profile in profiles.items():
        cde = _top_catalog_cde(column_key, mapping_manifest, cde_catalog)
        distinct = frozenset(dv.value for dv in profile.distinct_values)
        ratio = (
            column_value_overlap_ratio(distinct, cde.cde_type, pv_sets.get(cde.cde_key)) if cde is not None else None
        )
        summaries[column_key] = ColumnOverlapRatio(value_overlap_ratio=ratio)
    return summaries


def _top_catalog_cde(
    column_key: str,
    mapping_manifest: ColumnMappingManifest,
    cde_catalog: CdeCatalog,
) -> CDEInfo | None:
    record = mapping_manifest.records.get(column_key_from_string(column_key))
    if record is None:
        return None
    for suggestion in record.suggestions():
        if cde := cde_catalog.get(suggestion.target):
            return cde
    return None


def _log_analysis_results(
    file_id: str,
    total_rows: int,
    columns: list[ColumnSummary],
    mapping_manifest: ColumnMappingManifest,
) -> None:
    cde_target_keys = {str(column_key) for column_key in mapping_manifest.records}
    missing_count = sum(1 for col in columns if col.column_key not in cde_target_keys)
    _router_logger.info(
        "Analyze completed",
        extra={
            "file_id": file_id,
            "total_rows": total_rows,
            "column_count": len(columns),
            "mapped_columns": len(mapping_manifest.records),
            "missing_count": missing_count,
        },
    )


def _log_upload_failed(user: UserContext, file_id: str, error_type: str) -> None:
    log_workflow_event(
        WorkflowEvent(
            stage=WorkflowStage.STAGE_1,
            operation=WorkflowOperation.UPLOAD,
            outcome=WorkflowOutcome.FAILED,
            file_id=file_id,
            metadata={"error_type": error_type},
        ),
        user,
    )


def _log_analyze_failed(user: UserContext, file_id: str, error_type: str) -> None:
    log_workflow_event(
        WorkflowEvent(
            stage=WorkflowStage.STAGE_1,
            operation=WorkflowOperation.ANALYZE,
            outcome=WorkflowOutcome.FAILED,
            file_id=file_id,
            metadata={"error_type": error_type},
        ),
        user,
    )


@dataclass(frozen=True)
class _AnalyzedDataset:
    profile: _UploadProfile
    reference: ReferenceModel
    manifest: ColumnMappingManifest


async def _analyze_with_reference(
    storage: UploadStorage, workflow_storage: WorkflowStorage, payload: AnalyzeRequest, user: UserContext,
) -> _AnalyzedDataset:
    data_model_version = payload.data_model_version()
    try:
        analysis = await run_in_threadpool(
            _profile_stored_upload, storage, workflow_storage, user, payload.file_id, payload.sheet_name,
        )
        reference_model = await run_in_threadpool(
            dependencies.get_reference_data_repository().load_model,
            data_model_version,
        )
        mapping_manifest = await dependencies.get_cde_recommender().recommend(
            [
                ProfiledColumn(
                    identity=ColumnIdentity(
                        column_key_from_string(column.column_key),
                        column.header,
                    ),
                    profile=analysis.profiles[column.column_key],
                )
                for column in analysis.columns
            ],
            reference_model,
        )
    except ReferenceModelNotFoundError as exc:
        _log_analyze_failed(user, payload.file_id, type(exc).__name__)
        raise
    except ReferenceDataError as exc:
        _log_analyze_failed(user, payload.file_id, type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=REFERENCE_UNAVAILABLE_DETAIL,
        ) from exc
    except RecommendationUnavailableError as exc:
        _log_analyze_failed(user, payload.file_id, type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="CDE recommendations are currently unavailable. Please try again later.",
        ) from exc
    except Exception as exc:
        _log_analyze_failed(user, payload.file_id, type(exc).__name__)
        raise
    return _AnalyzedDataset(analysis, reference_model, mapping_manifest)


@asynccontextmanager
async def _upload_lease(cleanup: WorkflowCleanup | None) -> AsyncGenerator[None]:
    release = None
    try:
        if cleanup is not None:
            release = await run_in_threadpool(cleanup.acquire_upload_lease)
            await run_in_threadpool(cleanup.require_upload_space)
        yield
    finally:
        if release is not None:
            await run_in_threadpool(release)


def _raise_upload_error(error: Exception, user: UserContext, file_id: str) -> NoReturn:
    if isinstance(error, (WorkflowStorageFullError, OSError)):
        if isinstance(error, OSError) and error.errno not in {errno.ENOSPC, errno.EDQUOT}:
            raise error
        _log_upload_failed(user, file_id, "workflow_storage_full")
        raise HTTPException(
            status_code=507, detail="Storage is full. Please try again after older workflows are removed."
        ) from error
    if isinstance(error, UnsupportedUploadError):
        _log_upload_failed(user, file_id, "unsupported_upload")
        raise HTTPException(status_code=415, detail=str(error)) from error
    if isinstance(error, UploadTooLargeError):
        _log_upload_failed(user, file_id, "upload_too_large")
        raise HTTPException(status_code=413, detail=str(error)) from error
    _log_upload_failed(user, file_id, type(error).__name__)
    raise error
