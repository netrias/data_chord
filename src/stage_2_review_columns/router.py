"""
HTTP routes for displaying and confirming column-to-CDE mappings.

Coordinates CDE discovery API calls and browser state for Stage 2.
"""

from __future__ import annotations

import logging
from pathlib import Path as _Path
from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Query, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

import src.app.dependencies as dependencies
from src.api.schemas import DatasetWorkflowIdField
from src.domain.cde import CDEInfo
from src.domain.data_model_version_reference import DataModelVersionReference
from src.domain.reference_data import ReferenceDataError, ReferenceModelNotFoundError
from src.domain.segmentation import InvalidSegmentationError, SegmentationError
from src.persistence.segmented_tabular import UnsupportedWorkbookFormulaError
from src.persistence.workflow_state_store import WorkflowStateUnreadableError, load_workflow_state
from src.settings import is_segmentation_enabled
from src.shared.jinja import templates_for_stage
from src.shared.model_recovery import model_recovery_path, retired_model_response

from .schemas import (
    ColumnDetailResponse,
    PermissibleValuesResponse,
    SaveMappingChoicesRequest,
    SaveMappingChoicesResponse,
    SegmentationCheckRequest,
    SegmentationCheckResponse,
)
from .use_cases import (
    ColumnDetailNotFound,
    MappingWorkflowStateConflictError,
    MappingWorkflowStateNotFoundError,
    PermissibleValuesNotFound,
    SegmentationDisabledError,
    check_segmentation,
    compute_column_detail,
    load_permissible_values,
    save_confirmed_mapping_choices,
)

_logger = logging.getLogger(__name__)
_SEGMENTATION_DISABLED_DETAIL = "Column segmentation is not enabled."

MODULE_DIR = _Path(__file__).parent
TEMPLATE_DIR = MODULE_DIR / "templates"

_templates = templates_for_stage(TEMPLATE_DIR)
stage_two_router = APIRouter(tags=["Stage 2 Mapping"])


@stage_two_router.get("/stage-2", response_class=HTMLResponse, name="stage_two_mapping_page")
async def render_stage_two(
    request: Request,
    file_id: Annotated[DatasetWorkflowIdField | None, Query()] = None,
    data_model_key: Annotated[str | None, Query(min_length=1)] = None,
    external_version_number: Annotated[str | None, Query(min_length=1)] = None,
) -> Response:
    cde_catalog: list[CDEInfo] = []
    try:
        data_model_version = _data_model_version_for_request(file_id, data_model_key, external_version_number)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except WorkflowStateUnreadableError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Workflow state is unreadable. Please rerun analysis.",
        ) from exc

    if file_id and data_model_version:
        try:
            model = await run_in_threadpool(
                dependencies.get_reference_data_repository().load_model,
                data_model_version,
            )
            cde_catalog = model.catalog.to_list()
        except ReferenceModelNotFoundError:
            return RedirectResponse(model_recovery_path(request, file_id), status_code=status.HTTP_303_SEE_OTHER)
        except ReferenceDataError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Reference data is currently unavailable. Please try again later.",
            ) from exc

    context = {
        "request": request,
        "default_data_model_key": data_model_version.data_model_key if data_model_version else data_model_key or "",
        "default_external_version_number": (
            data_model_version.external_version_number
            if data_model_version
            else external_version_number
        ),
        "cde_catalog": [_cde_catalog_item(cde) for cde in cde_catalog],
        "segmentation_enabled": is_segmentation_enabled(),
    }
    return _templates.TemplateResponse(request, "stage_2_mappings.html", context)


def _data_model_version_for_request(
    file_id: str | None,
    data_model_key: str | None,
    external_version_number: str | None,
) -> DataModelVersionReference | None:
    if file_id:
        state = load_workflow_state(
            dependencies.get_workflow_storage(),
            dependencies.get_user_context(),
            file_id,
        )
        if state is not None:
            return state.state.data_model_version
    if data_model_key is None:
        return None
    if external_version_number is not None:
        return DataModelVersionReference(
            data_model_key=data_model_key,
            external_version_number=external_version_number,
        )
    return None


def _cde_catalog_item(cde: CDEInfo) -> dict[str, object]:
    """Project the domain CDE into the small browser picker payload."""
    return {
        "cde_key": cde.cde_key,
        "description": cde.description or "",
        "cde_type": cde.cde_type.value,
    }


@stage_two_router.get(
    "/stage-2/column-detail/{file_id}/{column_key}",
    response_model=ColumnDetailResponse,
    name="stage_two_column_detail",
)
async def get_column_detail(
    request: Request,
    file_id: Annotated[DatasetWorkflowIdField, Path()],
    column_key: Annotated[str, Path(min_length=1)],
    selected_cde_key: Annotated[str | None, Query(min_length=1)] = None,
) -> ColumnDetailResponse | Response:
    """Returns match counts, CDE types, and selected PVs for one column."""
    try:
        return await compute_column_detail(
            upload_storage=dependencies.get_upload_storage(),
            workflow_storage=dependencies.get_workflow_storage(),
            user=dependencies.get_user_context(),
            file_id=file_id,
            column_key=column_key,
            selected_cde_key=selected_cde_key,
            reference_repository=dependencies.get_reference_data_repository(),
        )
    except ReferenceModelNotFoundError:
        return retired_model_response(model_recovery_path(request, file_id))
    except ReferenceDataError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Reference data is currently unavailable. Please try again later.",
        ) from exc
    except ColumnDetailNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc


@stage_two_router.get(
    "/stage-2/permissible-values/{file_id}/{cde_key}",
    response_model=PermissibleValuesResponse,
    name="stage_two_permissible_values",
)
async def get_permissible_values(
    request: Request,
    file_id: Annotated[DatasetWorkflowIdField, Path()],
    cde_key: Annotated[str, Path(min_length=1)],
) -> PermissibleValuesResponse | Response:
    """One PV CDE's permissible values, for the segmentation dialog. The upload is not read."""
    try:
        return await load_permissible_values(
            dependencies.get_workflow_storage(),
            dependencies.get_user_context(),
            file_id,
            cde_key,
            dependencies.get_reference_data_repository(),
        )
    except ReferenceModelNotFoundError:
        return retired_model_response(model_recovery_path(request, file_id))
    except ReferenceDataError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Reference data is currently unavailable. Please try again later.",
        ) from exc
    except (MappingWorkflowStateNotFoundError, PermissibleValuesNotFound) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Permissible values not found.") from exc
    except MappingWorkflowStateConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Workflow state changed. Please refresh and try again.",
        ) from exc


@stage_two_router.post(
    "/stage-2/segmentation/check",
    response_model=SegmentationCheckResponse,
    name="stage_two_check_segmentation",
)
async def check_draft_segmentation(
    request: Request, payload: SegmentationCheckRequest,
) -> SegmentationCheckResponse | Response:
    """Segment up to three sample values with a draft segmentation; nothing is saved."""
    try:
        return await check_segmentation(
            dependencies.get_upload_storage(),
            dependencies.get_workflow_storage(),
            dependencies.get_user_context(),
            payload,
            dependencies.get_reference_data_repository(),
            dependencies.get_segmenter(),
            is_segmentation_enabled(),
        )
    except SegmentationDisabledError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=_SEGMENTATION_DISABLED_DETAIL,
        ) from exc
    except InvalidSegmentationError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=exc.detail) from exc
    except SegmentationError as exc:
        _logger.warning("Segmentation check failed", extra={"file_id": payload.file_id}, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Column segmentation is currently unavailable. Please try again later.",
        ) from exc
    except ReferenceModelNotFoundError:
        return retired_model_response(model_recovery_path(request, payload.file_id))
    except ReferenceDataError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Reference data is currently unavailable. Please try again later.",
        ) from exc
    except MappingWorkflowStateNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Workflow state not found. Please rerun analysis.",
        ) from exc
    except MappingWorkflowStateConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Workflow state changed. Please refresh and try again.",
        ) from exc


@stage_two_router.post(
    "/stage-2/choices",
    response_model=SaveMappingChoicesResponse,
    name="stage_two_save_mapping_choices",
)
async def save_mapping_choices(
    request: Request, payload: SaveMappingChoicesRequest,
) -> SaveMappingChoicesResponse | Response:
    try:
        return await save_confirmed_mapping_choices(
            upload_storage=dependencies.get_upload_storage(),
            workflow_storage=dependencies.get_workflow_storage(),
            user=dependencies.get_user_context(),
            payload=payload,
            reference_repository=dependencies.get_reference_data_repository(),
            segmentation_enabled=is_segmentation_enabled(),
        )
    except SegmentationDisabledError as exc:
        # 422, not 403: 403 means another user owns the workflow. With the flag
        # off, segmentations are not a valid part of this request.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=_SEGMENTATION_DISABLED_DETAIL,
        ) from exc
    except UnsupportedWorkbookFormulaError:
        return JSONResponse(
            {"detail": "This workbook contains a formula Data Chord cannot adjust for segmentation. "
             "Replace unsupported formulas with values or upload a CSV."},
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    except InvalidSegmentationError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=exc.detail) from exc
    except ReferenceModelNotFoundError:
        return retired_model_response(model_recovery_path(request, payload.file_id))
    except ReferenceDataError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Reference data is currently unavailable. Please try again later.",
        ) from exc
    except MappingWorkflowStateNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Workflow state not found. Please rerun analysis.",
        ) from exc
    except MappingWorkflowStateConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Workflow state changed. Please refresh and try again.",
        ) from exc
