"""Split one source column into derived columns that each map to a PV-type CDE.

A curator segments one source column (for example ``"IIIA (AJCC 8)"``) into
2 to 6 parts. Each part becomes a new column. The derived columns replace the
source column in the reviewed dataset, at the source column's position and in
part order. A segmenter port produces the parts; the rest is pure.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Final, Protocol

from netrias_client import TabularColumn, TabularDataset

from src.domain.cde import CdeType
from src.domain.cde_catalog import CdeCatalog
from src.domain.column_renames import clean_output_name
from src.domain.columns import ColumnKey, column_key_from_string, column_positions
from src.domain.value_presence import is_missing_value

MIN_SEGMENT_PARTS: Final = 2
MAX_SEGMENT_PARTS: Final = 6
_DERIVED_KEY_SEPARATOR: Final = "~"


class SegmentLetter(StrEnum):
    """Part identity inside one segmentation, in output order."""

    A = "A"
    B = "B"
    C = "C"
    D = "D"
    E = "E"
    F = "F"


_LETTERS: Final = tuple(SegmentLetter)


class SegmentationRule(StrEnum):
    """The invariant a rejected segmentation violates."""

    PART_COUNT = "part_count"
    PART_LETTERS = "part_letters"
    REPEATED_CDE = "repeated_cde"
    BLANK_OUTPUT_NAME = "blank_output_name"
    REPEATED_OUTPUT_NAME = "repeated_output_name"
    DERIVED_SOURCE = "derived_source"
    UNKNOWN_EXAMPLE_LETTER = "unknown_example_letter"
    UNKNOWN_SOURCE_COLUMN = "unknown_source_column"
    NOT_PV_CDE = "not_pv_cde"
    DERIVED_COLUMN_CHOICE = "derived_column_choice"


class InvalidSegmentationError(Exception):
    """A segmentation request breaks one named rule."""

    def __init__(self, rule: SegmentationRule, detail: str) -> None:
        super().__init__(detail)
        self.rule = rule
        self.detail = detail


class SegmentationError(Exception):
    """The segmenter could not produce parts for a segmentation."""


class InvalidSegmentationResultError(SegmentationError):
    """The segmenter returned parts that do not fit the segmentation."""


@dataclass(frozen=True)
class DerivedColumn:
    """Identity of one derived column: its source column plus its part letter.

    Its key (for example ``col_0003~a``) never parses as a source position, so a
    derived column cannot be confused with an uploaded column.
    """

    source_key: ColumnKey
    letter: SegmentLetter

    @property
    def key(self) -> ColumnKey:
        return column_key_from_string(f"{self.source_key}{_DERIVED_KEY_SEPARATOR}{self.letter.value.lower()}")


def derived_column_from_key(key: ColumnKey) -> DerivedColumn | None:
    """Return the derived identity for a derived key, or None for a source column key."""
    source, separator, suffix = key.rpartition(_DERIVED_KEY_SEPARATOR)
    if not separator or not source or suffix != suffix.lower():
        return None
    try:
        letter = SegmentLetter(suffix.upper())
    except ValueError:
        return None
    return DerivedColumn(column_key_from_string(source), letter)


@dataclass(frozen=True)
class SegmentPart:
    """One derived column: its letter, its target CDE, and its output header."""

    letter: SegmentLetter
    cde_key: str
    output_name: str


@dataclass(frozen=True)
class SegmentationExample:
    """A curator's example: one source value and the parts it splits into.

    A letter absent from ``parts`` means the value has no such part.
    """

    source_value: str
    parts: Mapping[SegmentLetter, str]

    def __post_init__(self) -> None:
        object.__setattr__(self, "parts", MappingProxyType(dict(self.parts)))


@dataclass(frozen=True)
class SegmentationSpec:
    """How one source column splits into derived columns.

    Construction enforces the rules that need no reference data. Use
    ``require_valid_segmentations`` for the rules that need the dataset columns
    and the selected reference model.
    """

    source_key: ColumnKey
    parts: tuple[SegmentPart, ...]
    examples: tuple[SegmentationExample, ...] = ()

    def __post_init__(self) -> None:
        if derived_column_from_key(self.source_key) is not None:
            raise InvalidSegmentationError(
                SegmentationRule.DERIVED_SOURCE, "A derived column cannot be segmented again."
            )
        if not MIN_SEGMENT_PARTS <= len(self.parts) <= MAX_SEGMENT_PARTS:
            raise InvalidSegmentationError(
                SegmentationRule.PART_COUNT,
                f"A segmentation needs {MIN_SEGMENT_PARTS} to {MAX_SEGMENT_PARTS} parts.",
            )
        if tuple(part.letter for part in self.parts) != _LETTERS[: len(self.parts)]:
            raise InvalidSegmentationError(
                SegmentationRule.PART_LETTERS, "Parts must be lettered A, B, C, ... in order."
            )
        if len({part.cde_key for part in self.parts}) != len(self.parts):
            raise InvalidSegmentationError(SegmentationRule.REPEATED_CDE, "Each part must map to a different CDE.")
        if any(not part.output_name or part.output_name != clean_output_name(part.output_name) for part in self.parts):
            raise InvalidSegmentationError(SegmentationRule.BLANK_OUTPUT_NAME, "Each part needs an output column name.")
        if len({part.output_name for part in self.parts}) != len(self.parts):
            raise InvalidSegmentationError(
                SegmentationRule.REPEATED_OUTPUT_NAME, "Each part needs a different output column name."
            )
        letters = self.letters
        if any(letter not in letters for example in self.examples for letter in example.parts):
            raise InvalidSegmentationError(
                SegmentationRule.UNKNOWN_EXAMPLE_LETTER, "An example names a part this segmentation does not have."
            )

    @property
    def letters(self) -> frozenset[SegmentLetter]:
        return frozenset(part.letter for part in self.parts)

    def derived_column(self, part: SegmentPart) -> DerivedColumn:
        return DerivedColumn(self.source_key, part.letter)


def require_valid_segmentations(
    segmentations: Mapping[ColumnKey, SegmentationSpec],
    source_columns: Iterable[ColumnKey],
    catalog: CdeCatalog,
) -> None:
    """Check the rules that depend on the uploaded columns and the selected model."""
    known_columns = frozenset(source_columns)
    for source_key, spec in segmentations.items():
        if source_key != spec.source_key or source_key not in known_columns:
            raise InvalidSegmentationError(
                SegmentationRule.UNKNOWN_SOURCE_COLUMN, "A segmentation names a column that is not in the upload."
            )
        for part in spec.parts:
            cde = catalog.get(part.cde_key)
            if cde is None or cde.cde_type is not CdeType.PV:
                raise InvalidSegmentationError(
                    SegmentationRule.NOT_PV_CDE, "Each part must map to a CDE that has permissible values."
                )


def require_no_derived_choices(column_keys: Iterable[ColumnKey]) -> None:
    """Derived columns take their CDE and name only from their segmentation."""
    if any(derived_column_from_key(key) is not None for key in column_keys):
        raise InvalidSegmentationError(
            SegmentationRule.DERIVED_COLUMN_CHOICE, "Mapping choices cannot name a derived column."
        )


@dataclass(frozen=True)
class SegmentationResult:
    """The segmenter's parts for each distinct source value.

    A letter absent for a value means that value has no such part. The
    segmenter never invents a part, and values are kept exactly as returned.
    """

    parts_by_value: Mapping[str, Mapping[SegmentLetter, str]]

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "parts_by_value",
            MappingProxyType({value: MappingProxyType(dict(parts)) for value, parts in self.parts_by_value.items()}),
        )


class Segmenter(Protocol):
    """Port to the service that splits source values into parts.

    Callers send every distinct value of one source column in one call.
    Implementations raise ``SegmentationError`` when they cannot segment.
    """

    async def segment(self, spec: SegmentationSpec, distinct_values: tuple[str, ...]) -> SegmentationResult: ...


def distinct_source_values(dataset: TabularDataset, source_key: ColumnKey) -> tuple[str, ...]:
    """Distinct present values in first-seen order; missing cells are not segmented."""
    position = column_positions(dataset.columns)[source_key]
    return tuple(dict.fromkeys(row[position] for row in dataset.rows if not is_missing_value(row[position])))


def build_segmented_dataset(
    dataset: TabularDataset,
    segmentations: Mapping[ColumnKey, SegmentationSpec],
    results: Mapping[ColumnKey, SegmentationResult],
) -> TabularDataset:
    """Replace each source column, in place, with its derived columns in part order.

    A missing part, or a missing source cell, gives an empty derived cell.
    """
    for source_key, spec in segmentations.items():
        _require_result_fits(dataset, spec, results.get(source_key))
    plan = [_column_plan(column, segmentations.get(column_key_from_string(column.key))) for column in dataset.columns]
    cells = [cell for column_cells in plan for cell in column_cells]
    columns = [
        TabularColumn(key=str(cell.key), index=index, header=cell.header) for index, cell in enumerate(cells)
    ]
    rows = [[_cell_value(cell, row, results) for cell in cells] for row in dataset.rows]
    return TabularDataset(
        columns=columns, rows=rows, source_format=dataset.source_format, sheet_name=dataset.sheet_name,
    )


def review_context_dataset(
    original: TabularDataset,
    segmented: TabularDataset,
    segmentations: Mapping[ColumnKey, SegmentationSpec],
) -> TabularDataset:
    """Show each segmented source column just before its derived columns.

    The curator then sees the source value next to the parts made from it.
    """
    segmented_by_key = {column.key: column for column in segmented.columns}
    picks: list[_ContextColumn] = []
    for column in original.columns:
        spec = segmentations.get(column_key_from_string(column.key))
        if spec is None:
            picks.append(_ContextColumn(segmented, segmented_by_key[column.key]))
            continue
        picks.append(_ContextColumn(original, column))
        picks.extend(
            _ContextColumn(segmented, segmented_by_key[str(spec.derived_column(part).key)]) for part in spec.parts
        )
    columns = [
        TabularColumn(key=pick.column.key, index=index, header=pick.column.header) for index, pick in enumerate(picks)
    ]
    rows = [
        [pick.dataset.rows[row_index][pick.column.index] for pick in picks]
        for row_index in range(len(segmented.rows))
    ]
    return TabularDataset(columns=columns, rows=rows, source_format=segmented.source_format,
                          sheet_name=segmented.sheet_name)


@dataclass(frozen=True)
class _ContextColumn:
    """One row-context column and the dataset that holds its values."""

    dataset: TabularDataset
    column: TabularColumn


@dataclass(frozen=True)
class _Cell:
    """Where one output column takes its values from; ``derived`` is set for a derived column."""

    key: ColumnKey
    header: str
    source_position: int
    derived: DerivedColumn | None


def _column_plan(column: TabularColumn, spec: SegmentationSpec | None) -> list[_Cell]:
    if spec is None:
        return [_Cell(column_key_from_string(column.key), column.header, column.index, None)]
    return [
        _Cell(spec.derived_column(part).key, part.output_name, column.index, spec.derived_column(part))
        for part in spec.parts
    ]


def _cell_value(cell: _Cell, row: list[str], results: Mapping[ColumnKey, SegmentationResult]) -> str:
    value = row[cell.source_position]
    if cell.derived is None:
        return value
    if is_missing_value(value):
        return ""
    return results[cell.derived.source_key].parts_by_value[value].get(cell.derived.letter, "")


def _require_result_fits(dataset: TabularDataset, spec: SegmentationSpec, result: SegmentationResult | None) -> None:
    if result is None:
        raise InvalidSegmentationResultError("The segmenter returned no result for a segmented column.")
    letters = spec.letters
    if any(letter not in letters for parts in result.parts_by_value.values() for letter in parts):
        raise InvalidSegmentationResultError("The segmenter returned a part the segmentation does not have.")
    if any(value not in result.parts_by_value for value in distinct_source_values(dataset, spec.source_key)):
        raise InvalidSegmentationResultError("The segmenter did not return parts for every source value.")


__all__ = [
    "MAX_SEGMENT_PARTS",
    "MIN_SEGMENT_PARTS",
    "DerivedColumn",
    "InvalidSegmentationError",
    "InvalidSegmentationResultError",
    "SegmentLetter",
    "SegmentPart",
    "SegmentationError",
    "SegmentationExample",
    "SegmentationResult",
    "SegmentationRule",
    "SegmentationSpec",
    "Segmenter",
    "build_segmented_dataset",
    "derived_column_from_key",
    "distinct_source_values",
    "require_no_derived_choices",
    "require_valid_segmentations",
    "review_context_dataset",
]
