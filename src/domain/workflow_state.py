"""Durable workflow facts that should survive browser or cache loss."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final, cast

from src.domain.column_cde_map import ColumnCdeOverrides
from src.domain.column_renames import ColumnRenameSet
from src.domain.columns import ColumnKey, column_key_from_string
from src.domain.data_model_version_reference import DataModelVersionReference
from src.domain.dataset_workflow_ids import DatasetWorkflowId, dataset_workflow_id_from_value
from src.domain.manifest import ColumnMappingManifest, InvalidMappingManifestError
from src.domain.segmentation import (
    InvalidSegmentationError,
    SegmentationExample,
    SegmentationSpec,
    SegmentLetter,
    SegmentPart,
)

# Schema 4 adds segmentations. A plan without segmentations is still written
# as schema 3, so a release that predates segmentation can read it after a rollback.
_SCHEMA_VERSION_WITH_SEGMENTATIONS: Final = 4
_SCHEMA_VERSION_WITHOUT_SEGMENTATIONS: Final = 3
_SUPPORTED_SCHEMA_VERSIONS: Final = frozenset(
    {_SCHEMA_VERSION_WITHOUT_SEGMENTATIONS, _SCHEMA_VERSION_WITH_SEGMENTATIONS}
)
_FIELD_SCHEMA_VERSION: Final = "schema_version"

_FIELD_FILE_ID: Final = "file_id"
_FIELD_DATA_MODEL_KEY: Final = "data_model_key"
_FIELD_EXTERNAL_VERSION_NUMBER: Final = "external_version_number"
_FIELD_SELECTED_SHEET: Final = "selected_sheet"
_FIELD_MANUAL_OVERRIDES: Final = "manual_overrides"
_FIELD_COLUMN_RENAMES: Final = "column_renames"
_FIELD_MAPPING_MANIFEST: Final = "mapping_manifest"
_FIELD_SEGMENTATIONS: Final = "segmentations"
_FIELD_PARTS: Final = "parts"
_FIELD_EXAMPLES: Final = "examples"
_FIELD_LETTER: Final = "letter"
_FIELD_CDE_KEY: Final = "cde_key"
_FIELD_OUTPUT_NAME: Final = "output_name"
_FIELD_SOURCE_VALUE: Final = "source_value"


class WorkflowStateSchemaError(Exception):
    """Raised when a stored workflow state is not the current canonical schema."""


@dataclass(frozen=True)
class ConfirmedMappingChoices:
    """Stage 2 choices confirmed by the user before harmonization."""

    column_overrides: ColumnCdeOverrides
    column_renames: ColumnRenameSet
    segmentations: Mapping[ColumnKey, SegmentationSpec] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        object.__setattr__(self, "segmentations", MappingProxyType(dict(self.segmentations)))

    @classmethod
    def from_raw(
        cls,
        manual_overrides: Mapping[str, str | None],
        column_renames: Mapping[str, str],
        segmentations: Mapping[ColumnKey, SegmentationSpec],
    ) -> ConfirmedMappingChoices:
        return cls(
            column_overrides=ColumnCdeOverrides.from_strings(manual_overrides),
            column_renames=ColumnRenameSet.from_dict(column_renames),
            segmentations=segmentations,
        )

    def effective_overrides(self) -> ColumnCdeOverrides:
        """CDE choices as harmonization sees them.

        Each segmented source column is skipped, and each derived column maps
        to its part's CDE. Derived keys are then ordinary mapped columns.
        """
        overrides: dict[ColumnKey, str | None] = dict(self.column_overrides.overrides)
        for spec in self.segmentations.values():
            overrides[spec.source_key] = None
            overrides.update({spec.derived_column(part).key: part.cde_key for part in spec.parts})
        return ColumnCdeOverrides(overrides)

    def effective_renames(self) -> ColumnRenameSet:
        """Output names, including each derived column's name from its part."""
        renames = dict(self.column_renames.renames)
        for spec in self.segmentations.values():
            renames.update({spec.derived_column(part).key: part.output_name for part in spec.parts})
        return ColumnRenameSet(renames)

    @classmethod
    def from_store(cls, payload: Mapping[str, object], schema_version: int) -> ConfirmedMappingChoices | None:
        overrides_present = _FIELD_MANUAL_OVERRIDES in payload
        renames_present = _FIELD_COLUMN_RENAMES in payload
        if not overrides_present and not renames_present:
            if _FIELD_SEGMENTATIONS in payload:
                raise WorkflowStateSchemaError("workflow state has invalid mapping choices")
            return None
        if not overrides_present or not renames_present:
            raise WorkflowStateSchemaError("workflow state has invalid mapping choices")
        raw_overrides = payload.get(_FIELD_MANUAL_OVERRIDES)
        raw_renames = payload.get(_FIELD_COLUMN_RENAMES)
        if not isinstance(raw_overrides, Mapping) or not isinstance(raw_renames, Mapping):
            raise WorkflowStateSchemaError("workflow state has invalid mapping choices")
        manual_overrides = _manual_overrides_from_store(raw_overrides)
        column_renames = _column_renames_from_store(raw_renames)
        segmentations = _segmentations_from_store(payload, schema_version)
        try:
            return cls.from_raw(manual_overrides, column_renames, segmentations)
        except ValueError as exc:
            raise WorkflowStateSchemaError("workflow state has invalid mapping choices") from exc

    def to_store(self) -> dict[str, object]:
        payload: dict[str, object] = {
            _FIELD_MANUAL_OVERRIDES: self.column_overrides.to_strings(),
            _FIELD_COLUMN_RENAMES: self.column_renames.to_strings(),
        }
        if self.segmentations:
            payload[_FIELD_SEGMENTATIONS] = {
                str(source_key): _segmentation_to_store(spec) for source_key, spec in self.segmentations.items()
            }
        return payload


@dataclass(frozen=True)
class WorkflowState:
    """Small durable record for workflow choices keyed by uploaded file."""

    file_id: DatasetWorkflowId
    data_model_version: DataModelVersionReference
    mapping_manifest: ColumnMappingManifest
    selected_sheet: str | None = None
    mapping_choices: ConfirmedMappingChoices | None = None

    @classmethod
    def from_data_model_version(
        cls,
        file_id: DatasetWorkflowId | str,
        data_model_version: DataModelVersionReference,
        mapping_manifest: ColumnMappingManifest,
        *,
        selected_sheet: str | None = None,
    ) -> WorkflowState:
        return cls(
            file_id=dataset_workflow_id_from_value(file_id),
            data_model_version=data_model_version,
            mapping_manifest=mapping_manifest,
            selected_sheet=selected_sheet,
        )

    def with_mapping_choices(self, choices: ConfirmedMappingChoices) -> WorkflowState:
        return WorkflowState(
            file_id=self.file_id,
            data_model_version=self.data_model_version,
            mapping_manifest=self.mapping_manifest,
            selected_sheet=self.selected_sheet,
            mapping_choices=choices,
        )

    def with_mapping_manifest(self, manifest: ColumnMappingManifest) -> WorkflowState:
        return WorkflowState(
            file_id=self.file_id,
            data_model_version=self.data_model_version,
            mapping_manifest=manifest,
            selected_sheet=self.selected_sheet,
            mapping_choices=self.mapping_choices,
        )

    def to_store(self) -> dict[str, object]:
        segmented = self.mapping_choices is not None and bool(self.mapping_choices.segmentations)
        payload: dict[str, object] = {
            _FIELD_SCHEMA_VERSION: (
                _SCHEMA_VERSION_WITH_SEGMENTATIONS if segmented else _SCHEMA_VERSION_WITHOUT_SEGMENTATIONS
            ),
            _FIELD_FILE_ID: self.file_id,
            _FIELD_DATA_MODEL_KEY: self.data_model_version.data_model_key,
            _FIELD_EXTERNAL_VERSION_NUMBER: self.data_model_version.external_version_number,
            _FIELD_SELECTED_SHEET: self.selected_sheet,
        }
        payload[_FIELD_MAPPING_MANIFEST] = self.mapping_manifest.to_payload()
        if self.mapping_choices is not None:
            payload.update(self.mapping_choices.to_store())
        return payload

    @classmethod
    def from_store(cls, payload: object, file_id: DatasetWorkflowId | str) -> WorkflowState:
        if not isinstance(payload, Mapping):
            raise WorkflowStateSchemaError("workflow state must be an object")
        dataset_workflow_id = dataset_workflow_id_from_value(file_id)
        schema_version = _schema_version(payload)
        data_model_version = _state_model_version(payload, dataset_workflow_id)
        selected_sheet = _selected_sheet_from_store(payload)
        return cls(
            file_id=dataset_workflow_id,
            data_model_version=data_model_version,
            mapping_manifest=_mapping_manifest_from_store(payload),
            selected_sheet=selected_sheet,
            mapping_choices=ConfirmedMappingChoices.from_store(payload, schema_version),
        )


def _mapping_manifest_from_store(
    payload: Mapping[str, object],
) -> ColumnMappingManifest:
    stored_manifest = payload.get(_FIELD_MAPPING_MANIFEST)
    if stored_manifest is None:
        raise WorkflowStateSchemaError("workflow state is missing mapping_manifest")
    try:
        return ColumnMappingManifest.from_payload_strict(stored_manifest)
    except InvalidMappingManifestError as exc:
        raise WorkflowStateSchemaError("workflow state has an invalid mapping_manifest") from exc


def _data_model_version_from_store(
    data_model_key: str,
    payload: Mapping[str, object],
) -> DataModelVersionReference | None:
    external_version_number = payload.get(_FIELD_EXTERNAL_VERSION_NUMBER)
    if isinstance(external_version_number, str):
        try:
            return DataModelVersionReference(
                data_model_key=data_model_key,
                external_version_number=external_version_number,
            )
        except ValueError:
            return None

    return None


def _manual_overrides_from_store(raw: Mapping[object, object]) -> dict[str, str | None]:
    overrides: dict[str, str | None] = {}
    for column_key, cde_key in raw.items():
        if not isinstance(column_key, str) or (cde_key is not None and not isinstance(cde_key, str)):
            raise WorkflowStateSchemaError("workflow state has invalid mapping choices")
        overrides[column_key] = cde_key
    return overrides


def _column_renames_from_store(raw: Mapping[object, object]) -> dict[str, str]:
    renames: dict[str, str] = {}
    for key, name in raw.items():
        if not isinstance(key, str) or not isinstance(name, str):
            raise WorkflowStateSchemaError("workflow state has invalid mapping choices")
        renames[key] = name
    return renames


def _schema_version(payload: Mapping[str, object]) -> int:
    schema = payload.get(_FIELD_SCHEMA_VERSION)
    if isinstance(schema, bool) or not isinstance(schema, int):
        raise WorkflowStateSchemaError("workflow state has an invalid schema version")
    if schema not in _SUPPORTED_SCHEMA_VERSIONS:
        raise WorkflowStateSchemaError(f"workflow state schema {schema} is not supported")
    return schema


def _segmentations_from_store(
    payload: Mapping[str, object], schema_version: int,
) -> dict[ColumnKey, SegmentationSpec]:
    if schema_version == _SCHEMA_VERSION_WITHOUT_SEGMENTATIONS:
        if _FIELD_SEGMENTATIONS in payload:
            raise WorkflowStateSchemaError("workflow state schema 3 cannot have segmentations")
        return {}
    raw = payload.get(_FIELD_SEGMENTATIONS)
    if not isinstance(raw, Mapping) or not raw:
        raise WorkflowStateSchemaError("workflow state has invalid segmentations")
    try:
        return {
            column_key_from_string(_text(source_key)): _segmentation_from_store(_text(source_key), spec)
            for source_key, spec in raw.items()
        }
    except (InvalidSegmentationError, ValueError) as exc:
        raise WorkflowStateSchemaError("workflow state has invalid segmentations") from exc


def _segmentation_to_store(spec: SegmentationSpec) -> dict[str, object]:
    return {
        _FIELD_PARTS: [
            {_FIELD_LETTER: part.letter.value, _FIELD_CDE_KEY: part.cde_key, _FIELD_OUTPUT_NAME: part.output_name}
            for part in spec.parts
        ],
        _FIELD_EXAMPLES: [
            {
                _FIELD_SOURCE_VALUE: example.source_value,
                _FIELD_PARTS: {letter.value: value for letter, value in example.parts.items()},
            }
            for example in spec.examples
        ],
    }


def _segmentation_from_store(source_key: str, raw: object) -> SegmentationSpec:
    spec = _mapping(raw)
    return SegmentationSpec(
        source_key=column_key_from_string(source_key),
        parts=tuple(_part_from_store(part) for part in _list(spec.get(_FIELD_PARTS))),
        examples=tuple(_example_from_store(example) for example in _list(spec.get(_FIELD_EXAMPLES))),
    )


def _part_from_store(raw: object) -> SegmentPart:
    part = _mapping(raw)
    return SegmentPart(
        letter=SegmentLetter(_text(part.get(_FIELD_LETTER))),
        cde_key=_text(part.get(_FIELD_CDE_KEY)),
        output_name=_text(part.get(_FIELD_OUTPUT_NAME)),
    )


def _example_from_store(raw: object) -> SegmentationExample:
    example = _mapping(raw)
    parts = _mapping(example.get(_FIELD_PARTS))
    return SegmentationExample(
        source_value=_text(example.get(_FIELD_SOURCE_VALUE)),
        parts={SegmentLetter(_text(letter)): _text(value) for letter, value in parts.items()},
    )


def _mapping(value: object) -> Mapping[object, object]:
    if not isinstance(value, Mapping):
        raise ValueError("expected an object")
    return cast("Mapping[object, object]", value)


def _list(value: object) -> list[object]:
    if not isinstance(value, list):
        raise ValueError("expected a list")
    return cast("list[object]", value)


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("expected text")
    return value


def _state_model_version(payload: Mapping[str, object], file_id: DatasetWorkflowId) -> DataModelVersionReference:
    if payload.get(_FIELD_FILE_ID) != file_id:
        raise WorkflowStateSchemaError("workflow state file identity does not match")
    key = payload.get(_FIELD_DATA_MODEL_KEY)
    if not isinstance(key, str):
        raise WorkflowStateSchemaError("workflow state is missing its data model key")
    version = _data_model_version_from_store(key, payload)
    if version is None:
        raise WorkflowStateSchemaError("workflow state has an invalid data model version")
    return version


def _selected_sheet_from_store(payload: Mapping[str, object]) -> str | None:
    if _FIELD_SELECTED_SHEET not in payload:
        raise WorkflowStateSchemaError("workflow state is missing selected_sheet")
    sheet = payload[_FIELD_SELECTED_SHEET]
    if sheet is not None and not isinstance(sheet, str):
        raise WorkflowStateSchemaError("workflow state has an invalid selected_sheet")
    return sheet


__all__ = ["ConfirmedMappingChoices", "WorkflowState", "WorkflowStateSchemaError"]
