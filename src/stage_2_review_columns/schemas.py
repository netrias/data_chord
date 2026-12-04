"""Stage 2 HTTP request/response schemas.

Defines the column-detail response consumed by the takeover modal: per-CDE
match counts, per-CDE type, PV overlap ratios, and the PV list for the
currently-selected CDE.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from src.api.schemas import DatasetWorkflowIdField
from src.domain.column_profile import ColumnProfilePayload
from src.domain.column_renames import clean_output_name
from src.domain.columns import ColumnKey, column_key_from_string
from src.domain.segmentation import SegmentationExample, SegmentationSpec, SegmentLetter, SegmentPart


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


class SegmentPartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    letter: SegmentLetter
    cde_key: str = Field(min_length=1)
    output_name: str


class SegmentationExampleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_value: str
    parts: dict[SegmentLetter, str] = Field(default_factory=dict)


class SegmentationRequest(BaseModel):
    """One source column split into derived columns. The key of the request map is the source column key."""

    model_config = ConfigDict(extra="forbid")

    parts: list[SegmentPartRequest]
    examples: list[SegmentationExampleRequest] = Field(default_factory=list)

    def to_domain(self, source_key: ColumnKey) -> SegmentationSpec:
        """Raises ``InvalidSegmentationError`` when the request breaks a segmentation rule."""
        return SegmentationSpec(
            source_key=source_key,
            parts=tuple(
                SegmentPart(part.letter, part.cde_key, clean_output_name(part.output_name)) for part in self.parts
            ),
            examples=tuple(SegmentationExample(example.source_value, example.parts) for example in self.examples),
        )


class SaveMappingChoicesRequest(BaseModel):
    """Stage 2 choices to persist before the user enters harmonization."""

    file_id: DatasetWorkflowIdField
    plan_version: str | None = None
    manual_overrides: dict[str, str | None] = Field(default_factory=dict)
    column_renames: dict[str, str] = Field(default_factory=dict)
    # Omit to keep the current segmentations. Send an empty map to clear them.
    segmentations: dict[str, SegmentationRequest] | None = None

    def segmentation_specs(self) -> dict[ColumnKey, SegmentationSpec]:
        by_source = {}
        for raw_key, request in (self.segmentations or {}).items():
            source_key = column_key_from_string(raw_key)
            by_source[source_key] = request.to_domain(source_key)
        return by_source


class SaveMappingChoicesResponse(BaseModel):
    plan_version: str
    file_id: DatasetWorkflowIdField
