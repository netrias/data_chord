"""
Shared request/response schemas for cross-stage API contracts.

Used by multiple stages; stage-specific schemas belong in their respective packages.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, PlainSerializer, WithJsonSchema

from src.domain.column_renames import clean_output_name
from src.domain.columns import ColumnKey
from src.domain.dataset_workflow_ids import (
    DATASET_WORKFLOW_ID_LENGTH,
    DATASET_WORKFLOW_ID_PATTERN,
    DatasetWorkflowId,
    dataset_workflow_id_from_value,
)
from src.domain.harmonization import HarmonizationManifestSummary, HarmonizeStatus
from src.domain.segmentation import SegmentationExample, SegmentationSpec, SegmentLetter, SegmentPart

DatasetWorkflowIdField = Annotated[
    DatasetWorkflowId,
    BeforeValidator(dataset_workflow_id_from_value),
    PlainSerializer(str, return_type=str),
    Field(
        min_length=DATASET_WORKFLOW_ID_LENGTH,
        max_length=DATASET_WORKFLOW_ID_LENGTH,
        pattern=DATASET_WORKFLOW_ID_PATTERN,
    ),
    WithJsonSchema({
        "type": "string",
        "minLength": DATASET_WORKFLOW_ID_LENGTH,
        "maxLength": DATASET_WORKFLOW_ID_LENGTH,
        "pattern": DATASET_WORKFLOW_ID_PATTERN,
    }),
]


class SegmentPartPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    letter: SegmentLetter
    cde_key: str = Field(min_length=1)
    output_name: str


class SegmentationExamplePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_value: str
    parts: dict[SegmentLetter, str] = Field(default_factory=dict)


class SegmentationPayload(BaseModel):
    """One source column split into derived columns, keyed by source column key in its parent map.

    Stage 2 saves this shape and Stage 1's analysis state returns it, so a reload restores the plan.
    """

    model_config = ConfigDict(extra="forbid")

    parts: list[SegmentPartPayload]
    examples: list[SegmentationExamplePayload] = Field(default_factory=list)

    def to_domain(self, source_key: ColumnKey) -> SegmentationSpec:
        """Raises ``InvalidSegmentationError`` when the payload breaks a segmentation rule."""
        return SegmentationSpec(
            source_key=source_key,
            parts=tuple(
                SegmentPart(part.letter, part.cde_key, clean_output_name(part.output_name)) for part in self.parts
            ),
            examples=tuple(SegmentationExample(example.source_value, example.parts) for example in self.examples),
        )

    @classmethod
    def from_domain(cls, spec: SegmentationSpec) -> SegmentationPayload:
        return cls(
            parts=[
                SegmentPartPayload(letter=part.letter, cde_key=part.cde_key, output_name=part.output_name)
                for part in spec.parts
            ],
            examples=[
                SegmentationExamplePayload(source_value=example.source_value, parts=dict(example.parts))
                for example in spec.examples
            ],
        )


class HarmonizeRequest(BaseModel):
    plan_version: str | None = None
    model_config = ConfigDict(extra="forbid")

    file_id: DatasetWorkflowIdField


class HarmonizeResponse(BaseModel):
    plan_version: str
    job_id: str
    status: HarmonizeStatus
    detail: str
    next_stage_url: str
    recovery_url: str | None = None
    job_id_available: bool = False
    elapsed_seconds: int | None = None
    manifest_summary: HarmonizationManifestSummary | None = None
