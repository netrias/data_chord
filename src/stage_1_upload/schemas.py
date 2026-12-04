"""Pydantic models for upload metadata and analyze responses."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from src.api.schemas import DatasetWorkflowIdField, SegmentationPayload
from src.domain.cde import ModelSuggestion
from src.domain.data_model_version_reference import DataModelVersionReference
from src.domain.manifest import ConfidenceBucket
from src.domain.upload_integrity import UploadFingerprint


class SheetPreview(BaseModel):
    headers: list[str] = Field(default_factory=list)
    rows: list[list[str]] = Field(default_factory=list)
    truncated_rows: bool = False
    truncated_columns: bool = False


class UploadResponse(BaseModel):
    file_id: DatasetWorkflowIdField
    file_name: str
    human_size: str
    content_type: str
    uploaded_at: datetime
    tabular_format: str
    sheet_names: list[str] = Field(default_factory=list)
    selected_sheet: str | None = None
    sheet_previews: dict[str, SheetPreview] = Field(default_factory=dict)
    verification: UploadFingerprint | None = None


class AnalyzeRequest(BaseModel):
    file_id: DatasetWorkflowIdField
    data_model_key: str = Field(..., min_length=1)
    external_version_number: str = Field(..., min_length=1)
    sheet_name: str | None = None

    def data_model_version(self) -> DataModelVersionReference:
        return DataModelVersionReference(
            data_model_key=self.data_model_key,
            external_version_number=self.external_version_number,
        )


class ColumnSummary(BaseModel):
    """Small Stage 1/2 column summary."""

    column_name: str
    column_key: str
    source_index: int
    header: str
    inferred_type: str
    has_non_empty_values: bool = Field(
        description="True when the full uploaded column has at least one non-empty value.",
    )
    confidence_bucket: ConfidenceBucket
    confidence_score: float = Field(ge=0.0, le=1.0)


class ColumnOverlapRatio(BaseModel):
    """Precomputed selected-candidate PV overlap; None means the ratio is undefined."""

    value_overlap_ratio: float | None = Field(default=None, ge=0.0, le=1.0)


class AnalyzeResponse(BaseModel):
    """Small Stage 1 response used by the Stage 2 mapping page."""

    file_id: DatasetWorkflowIdField
    file_name: str
    plan_version: str
    external_version_number: str
    total_rows: int = Field(ge=0)
    columns: list[ColumnSummary]
    column_summaries: dict[str, ColumnOverlapRatio] = Field(default_factory=dict)
    cde_targets: dict[str, list[ModelSuggestion]]
    manual_overrides: dict[str, str | None] = Field(default_factory=dict)
    column_renames: dict[str, str] = Field(default_factory=dict)
    segmentations: dict[str, SegmentationPayload] = Field(default_factory=dict)
