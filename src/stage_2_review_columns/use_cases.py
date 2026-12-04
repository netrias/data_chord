"""Stage 2 use cases for mapping review and confirmed workflow state."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from fastapi.concurrency import run_in_threadpool
from netrias_client import TabularFormat, read_tabular

from src.domain.cde import CdeType
from src.domain.cde_catalog import CdeCatalog
from src.domain.cde_pv_catalog import CdePvCatalog
from src.domain.column_profile import (
    ColumnProfile,
    build_column_profile,
    column_profile_to_payload,
)
from src.domain.columns import ColumnKey, column_key_from_string
from src.domain.match_counts import compute_column_overlap_by_cde, compute_match_counts
from src.domain.reference_data import ReferenceDataRepository
from src.domain.segmentation import (
    SegmentationSpec,
    require_no_derived_choices,
    require_valid_segmentations,
)
from src.domain.workflow_state import ConfirmedMappingChoices
from src.persistence.segmented_tabular import validate_segmented_workbook_formulas
from src.persistence.workflow_artifacts import open_upload_artifact
from src.persistence.workflow_state_store import (
    LoadedWorkflowState,
    WorkflowStateConflictError,
    WorkflowStateNotFoundError,
    WorkflowStateUnreadableError,
    load_workflow_state,
    save_confirmed_mapping_choices_to_state,
)
from src.storage import UploadStorage, UserContext, WorkflowStorage

from .schemas import ColumnDetailResponse, SaveMappingChoicesRequest, SaveMappingChoicesResponse


class ColumnDetailNotFound(Exception):
    """Raised when no profile exists for the requested file_id / column_key."""


class MappingWorkflowStateNotFoundError(Exception):
    """Raised when Stage 2 choices are saved before Stage 1 creates workflow state."""


class MappingWorkflowStateConflictError(Exception):
    """Raised when Stage 2 choices race with another workflow state update."""


class SegmentationDisabledError(Exception):
    """Raised when choices include segmentations while the feature is off."""


@dataclass(frozen=True)
class CdeCatalogSnapshot:
    """CDE metadata plus PV sets as known at one point in a session."""

    catalog: CdeCatalog
    pv_sets: CdePvCatalog

    @property
    def cde_types(self) -> dict[str, str]:
        return self.catalog.cde_types_payload()


async def compute_column_detail(
    *,
    upload_storage: UploadStorage,
    workflow_storage: WorkflowStorage,
    user: UserContext,
    file_id: str,
    column_key: str,
    selected_cde_key: str | None,
    reference_repository: ReferenceDataRepository,
) -> ColumnDetailResponse:
    """Build the takeover's column-detail payload."""
    loaded_state = load_workflow_state(
        workflow_storage,
        user,
        file_id,
    )
    if loaded_state is None:
        raise ColumnDetailNotFound(f"No workflow found for {file_id}")
    source_column_key = column_key_from_string(column_key)
    profile = await run_in_threadpool(
        _build_column_profile_from_upload,
        upload_storage,
        workflow_storage,
        user,
        file_id,
        source_column_key,
        loaded_state.state.selected_sheet,
    )
    model = await run_in_threadpool(reference_repository.load_model, loaded_state.state.data_model_version)
    catalog = CdeCatalogSnapshot(model.catalog, model.pvs)

    distinct = frozenset(dv.value for dv in profile.distinct_values)
    return ColumnDetailResponse(
        column_key=str(source_column_key),
        profile=column_profile_to_payload(profile),
        match_counts=compute_match_counts(distinct, catalog.catalog, catalog.pv_sets),
        overlap_by_cde=compute_column_overlap_by_cde(distinct, catalog.catalog, catalog.pv_sets),
        cde_types=catalog.cde_types,
        selected_pvs=_selected_pvs(selected_cde_key, catalog.catalog, catalog.pv_sets),
    )


async def save_confirmed_mapping_choices(
    *,
    upload_storage: UploadStorage,
    workflow_storage: WorkflowStorage,
    user: UserContext,
    payload: SaveMappingChoicesRequest,
    reference_repository: ReferenceDataRepository,
    segmentation_enabled: bool,
) -> SaveMappingChoicesResponse:
    """Persist confirmed Stage 2 choices as durable workflow state.

    Raises ``InvalidSegmentationError`` when a segmentation breaks a rule.
    """
    if bool(payload.segmentations) and not segmentation_enabled:
        raise SegmentationDisabledError()
    choices = ConfirmedMappingChoices.from_raw(
        payload.manual_overrides, payload.column_renames, payload.segmentation_specs(),
    )
    require_no_derived_choices([*choices.column_overrides.overrides, *choices.column_renames.renames])
    expected_plan_version = payload.plan_version
    if choices.segmentations:
        checked = await _check_segmentations(
            upload_storage, workflow_storage, user, payload.file_id, choices.segmentations, reference_repository,
        )
        # Save only onto the plan the segmentations were checked against.
        expected_plan_version = expected_plan_version or checked.version.value
    try:
        saved = save_confirmed_mapping_choices_to_state(
            workflow_storage,
            user,
            payload.file_id,
            choices,
            expected_plan_version,
            preserve_segmentations=payload.segmentations is None,
        )
    except WorkflowStateNotFoundError as exc:
        raise MappingWorkflowStateNotFoundError() from exc
    except (WorkflowStateConflictError, WorkflowStateUnreadableError) as exc:
        raise MappingWorkflowStateConflictError() from exc
    return SaveMappingChoicesResponse(file_id=payload.file_id, plan_version=saved.version.value)


async def _check_segmentations(
    upload_storage: UploadStorage,
    workflow_storage: WorkflowStorage,
    user: UserContext,
    file_id: str,
    segmentations: Mapping[ColumnKey, SegmentationSpec],
    reference_repository: ReferenceDataRepository,
) -> LoadedWorkflowState:
    try:
        loaded = load_workflow_state(workflow_storage, user, file_id)
    except WorkflowStateUnreadableError as exc:
        raise MappingWorkflowStateConflictError() from exc
    if loaded is None:
        raise MappingWorkflowStateNotFoundError()
    columns = await run_in_threadpool(
        _segmentation_source_columns, upload_storage, workflow_storage, user, file_id, loaded.state.selected_sheet,
    )
    model = await run_in_threadpool(reference_repository.load_model, loaded.state.data_model_version)
    require_valid_segmentations(segmentations, columns, model.catalog)
    return loaded


def _segmentation_source_columns(
    upload_storage: UploadStorage, workflow_storage: WorkflowStorage, user: UserContext, file_id: str,
    selected_sheet: str | None,
) -> list[ColumnKey]:
    with open_upload_artifact(upload_storage, workflow_storage, user, file_id) as meta:
        if meta is None:
            raise MappingWorkflowStateNotFoundError()
        dataset = read_tabular(meta.saved_path, sheet_name=selected_sheet)
        if dataset.source_format is TabularFormat.XLSX:
            validate_segmented_workbook_formulas(meta.saved_path)
    return [column_key_from_string(column.key) for column in dataset.columns]


def _build_column_profile_from_upload(
    upload_storage: UploadStorage,
    workflow_storage: WorkflowStorage,
    user: UserContext,
    file_id: str,
    column_key: ColumnKey,
    selected_sheet: str | None,
) -> ColumnProfile:
    with open_upload_artifact(upload_storage, workflow_storage, user, file_id) as meta:
        if meta is None:
            raise ColumnDetailNotFound(f"No upload found for {file_id}")

        profile = _build_column_profile_from_tabular(
            meta.saved_path,
            column_key,
            selected_sheet,
        )
    if profile is None:
        raise ColumnDetailNotFound(f"No profile available for {file_id}/{column_key}")
    return profile


def _build_column_profile_from_tabular(
    tabular_path: Path,
    column_key: ColumnKey,
    sheet_name: str | None,
) -> ColumnProfile | None:
    """Read the Stage 1 artifact and convert one source column into a profile."""
    dataset = read_tabular(tabular_path, sheet_name=sheet_name)
    column = next(
        (candidate for candidate in dataset.columns if candidate.key == str(column_key)),
        None,
    )
    if column is None:
        return None
    return build_column_profile(
        column.key,
        (row[column.index] if column.index < len(row) else "" for row in dataset.rows),
    )


def _selected_pvs(
    selected_cde_key: str | None,
    catalog: CdeCatalog,
    pv_sets: CdePvCatalog,
) -> list[str] | None:
    """Return PVs sorted for display, or None for non-PV / unselected CDEs."""
    if not selected_cde_key:
        return None
    cde = catalog.get(selected_cde_key)
    if cde is None or cde.cde_type != CdeType.PV:
        return None
    pvs = pv_sets.get(selected_cde_key)
    if not pvs:
        return None
    return sorted(pvs)


__all__ = [
    "ColumnDetailNotFound",
    "MappingWorkflowStateConflictError",
    "MappingWorkflowStateNotFoundError",
    "SegmentationDisabledError",
    "compute_column_detail",
    "save_confirmed_mapping_choices",
]
