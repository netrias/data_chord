"""Pydantic models for Stage 5 summary and download requests."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from src.api.schemas import DatasetWorkflowIdField
from src.domain.column_outcomes import FinalValueReviewStatus, FinalValueSource
from src.domain.review_overrides import ReviewOverrideAction


class StageFiveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_id: DatasetWorkflowIdField


class PreparedReviewRequest(StageFiveRequest):
    job_id: str | None = None


class ColumnSummary(BaseModel):
    column: str
    column_key: str
    output_column_index: int
    distinct_terms: int
    changed_distinct_values: int
    total_rows: int
    changed_rows: int
    reviewer_edited_rows: int
    non_conformant_values: int
    review_status: FinalValueReviewStatus
    ai_changes: int
    manual_changes: int
    unchanged: int


class DatasetSummary(BaseModel):
    """Display metadata for the dataset and selected model version."""

    filename: str | None = None
    tabular_format: str | None = None
    data_model_key: str
    external_version_number: str


class TransformationStep(BaseModel):
    value: str
    source: str  # "original", "ai", "user"
    action: ReviewOverrideAction | None = None
    timestamp: str | None = None
    review_status: FinalValueReviewStatus = FinalValueReviewStatus.NOT_CHECKED


class TermMapping(BaseModel):
    column: str
    column_key: str
    output_column_index: int
    original_value: str
    final_value: str
    is_changed: bool
    final_value_source: FinalValueSource
    review_status: FinalValueReviewStatus
    row_count: int
    row_indices: list[int] = Field(default_factory=list)
    history: list[TransformationStep] = Field(default_factory=list)


class NonConformantItem(BaseModel):
    """One distinct final value that needs reviewer attention."""

    column: str
    column_key: str
    # Position in the exported table; a derived column has no upload position.
    output_column_index: int
    value: str
    original: str


class StageFiveSummaryResponse(BaseModel):
    audit_warning: str | None = None
    history_available: bool = True
    dataset: DatasetSummary
    column_summaries: list[ColumnSummary]
    term_mappings: list[TermMapping]
    non_conformant_items: list[NonConformantItem]


__all__ = [
    "ColumnSummary",
    "DatasetSummary",
    "NonConformantItem",
    "StageFiveRequest",
    "StageFiveSummaryResponse",
    "TermMapping",
    "TransformationStep",
]
