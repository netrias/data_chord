"""Stage 2 HTTP request/response schemas.

Defines the column-detail response consumed by the takeover modal: per-CDE
match counts, per-CDE type, PV overlap ratios, and the PV list for the
currently-selected CDE.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from src.api.schemas import (
    DatasetWorkflowIdField,
    SegmentationExamplePayload,
    SegmentationPayload,
    SegmentPartPayload,
)
from src.domain.column_profile import ColumnProfilePayload
from src.domain.columns import ColumnKey, column_key_from_string
from src.domain.segmentation import SegmentationSpec, SegmentLetter


class ColumnDetailResponse(BaseModel):
    """Combined payload for one column's takeover view.

    Bundling match counts + types + selected PVs into one round-trip avoids
    multiple sequential fetches when the takeover opens. The browser caches
    the response for the session.
    """

    column_key: str
    profile: ColumnProfilePayload | None = None
    match_counts: dict[str, int] = Field(default_factory=dict)
    overlap_by_cde: dict[str, float] = Field(default_factory=dict)
    cde_types: dict[str, str] = Field(default_factory=dict)
    selected_pvs: list[str] | None = None


class PermissibleValuesResponse(BaseModel):
    """One PV CDE's permissible values, sorted for display."""

    cde_key: str
    permissible_values: list[str]


class SegmentationCheckRequest(BaseModel):
    """Try a draft segmentation on a few of the column's values. Nothing is saved.

    The parts and examples have the same shape as a saved segmentation, so the
    check and harmonization send the segmenter the same spec.
    """

    model_config = ConfigDict(extra="forbid")

    file_id: DatasetWorkflowIdField
    source_column_key: str = Field(min_length=1)
    parts: list[SegmentPartPayload]
    examples: list[SegmentationExamplePayload] = Field(default_factory=list)
    preferred_value: str | None = None

    def to_domain(self) -> SegmentationSpec:
        """Raises ``InvalidSegmentationError`` when the draft breaks a segmentation rule."""
        draft = SegmentationPayload(parts=self.parts, examples=self.examples)
        return draft.to_domain(column_key_from_string(self.source_column_key))


class SegmentationCheckSample(BaseModel):
    """One sample value and its parts. A part the segmenter did not find is null."""

    source_value: str
    parts: dict[SegmentLetter, str | None]


class SegmentationCheckResponse(BaseModel):
    samples: list[SegmentationCheckSample]


class SaveMappingChoicesRequest(BaseModel):
    """Stage 2 choices to persist before the user enters harmonization."""

    file_id: DatasetWorkflowIdField
    plan_version: str | None = None
    manual_overrides: dict[str, str | None] = Field(default_factory=dict)
    column_renames: dict[str, str] = Field(default_factory=dict)
    # Omit to keep the current segmentations. Send an empty map to clear them.
    segmentations: dict[str, SegmentationPayload] | None = None

    def segmentation_specs(self) -> dict[ColumnKey, SegmentationSpec]:
        by_source = {}
        for raw_key, request in (self.segmentations or {}).items():
            source_key = column_key_from_string(raw_key)
            by_source[source_key] = request.to_domain(source_key)
        return by_source


class SaveMappingChoicesResponse(BaseModel):
    plan_version: str
    file_id: DatasetWorkflowIdField
