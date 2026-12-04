"""Write the upload with segmented source columns replaced by their derived columns.

Stage 3 harmonizes this copy in place of the upload. Only the derived columns
are new. Every other cell keeps its native type and value, so a number, a date
or a formula in an unsegmented column is not turned into text.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from netrias_client import TabularDataset, TabularFormat, write_tabular
from openpyxl import load_workbook
from openpyxl.cell.cell import Cell, MergedCell
from openpyxl.formula.tokenizer import Token, Tokenizer, TokenizerError
from openpyxl.utils.cell import column_index_from_string, get_column_letter
from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula
from openpyxl.worksheet.worksheet import Worksheet

from src.domain.columns import ColumnKey, column_positions
from src.domain.segmentation import SegmentationSpec

# A cell ("$B$2"), a cell range ("B2:C9") or a column range ("B:C"). Row ranges
# ("1:1"), names and table references do not match and are left as they are.
_CELL_END: Final = r"(\$?)([A-Z]{1,3})(\$?\d+)"
_COLUMN_END: Final = r"(\$?)([A-Z]{1,3})()"
_REFERENCE: Final = re.compile(
    rf"^{_CELL_END}(?::{_CELL_END})?$|^{_COLUMN_END}:{_COLUMN_END}$", re.IGNORECASE | re.ASCII
)

# Excel also accepts a sheet qualifier on each end of an A1 range.
_QUALIFIED_CELL: Final = r"(?:'(?:[^']|'')+'|[^'!:]+)!\$?[A-Z]{1,3}\$?\d+"
_QUALIFIED_RANGE: Final = re.compile(
    rf"^({_QUALIFIED_CELL}):({_QUALIFIED_CELL})$", re.IGNORECASE | re.ASCII
)


class UnsupportedWorkbookFormulaError(Exception):
    """A workbook contains a formula that cannot be shifted safely."""


def validate_segmented_workbook_formulas(upload: Path) -> None:
    """Check formula support before a segmented plan starts harmonization."""
    with closing(load_workbook(upload)) as workbook:
        for worksheet in workbook.worksheets:
            for cell in _formula_cells(worksheet):
                formula = cell.value
                if isinstance(formula, ArrayFormula):
                    formula = formula.text
                if isinstance(formula, str):
                    _tokenize(formula)


def write_segmented_tabular(
    output: Path,
    upload: Path,
    original: TabularDataset,
    segmented: TabularDataset,
    segmentations: Mapping[ColumnKey, SegmentationSpec],
) -> None:
    """Write ``upload`` with each segmented source column replaced by its derived columns.

    CSV and TSV hold only text, so the segmented dataset is written as it is;
    this is the same text round trip as an unsegmented output.
    """
    if segmented.source_format is not TabularFormat.XLSX:
        write_tabular(output, segmented)
        return
    with closing(load_workbook(upload)) as workbook:
        sheet = workbook[segmented.sheet_name] if segmented.sheet_name is not None else workbook.worksheets[0]
        original_positions = column_positions(original.columns)
        shift = _ColumnShift(
            {original_positions[source_key] + 1: len(spec.parts) - 1 for source_key, spec in segmentations.items()}
        )
        for worksheet in workbook.worksheets:
            _shift_formulas(worksheet, sheet.title, shift)
        _move_columns(sheet, shift)
        _write_derived_columns(sheet, original_positions, segmented, segmentations, shift)
        # Moved formulas have no cached values; ask the spreadsheet to recalculate on open.
        workbook.calculation.fullCalcOnLoad = True
        workbook.save(output)


def _write_derived_columns(
    sheet: Worksheet,
    original_positions: Mapping[ColumnKey, int],
    segmented: TabularDataset,
    segmentations: Mapping[ColumnKey, SegmentationSpec],
    shift: _ColumnShift,
) -> None:
    segmented_positions = column_positions(segmented.columns)
    for source_key, spec in segmentations.items():
        first_column = shift.new_column(original_positions[source_key] + 1)
        for offset, part in enumerate(spec.parts):
            position = segmented_positions[spec.derived_column(part).key]
            _write_column(sheet, first_column + offset, segmented, position)


@dataclass(frozen=True)
class _ColumnShift:
    """Where each sheet column moves when segmented columns gain extra columns.

    ``extra_by_source`` maps a 1-based source column to the columns added after
    it. A reference to the source column itself then points to its first part.
    """

    extra_by_source: Mapping[int, int]

    def new_column(self, column: int) -> int:
        return column + sum(extra for source, extra in self.extra_by_source.items() if source < column)


def _move_columns(sheet: Worksheet, shift: _ColumnShift) -> None:
    # insert_cols materializes the full worksheet rectangle. Move only cells openpyxl already loaded,
    # starting on the right so a moved cell cannot overwrite a cell that has yet to move.
    for row, column in sorted(sheet._cells, key=lambda position: position[1], reverse=True):
        offset = shift.new_column(column) - column
        if offset:
            sheet.move_range(f"{get_column_letter(column)}{row}", cols=offset)


def _write_column(sheet: Worksheet, column: int, dataset: TabularDataset, position: int) -> None:
    _write_text(sheet.cell(row=1, column=column), dataset.columns[position].header)
    for row_number, row in enumerate(dataset.rows, start=2):
        _write_text(sheet.cell(row=row_number, column=column), row[position])


def _write_text(cell: Cell | MergedCell, text: str) -> None:
    if isinstance(cell, MergedCell):
        raise ValueError("Segmentation cannot replace a merged cell.")
    # A blank part must overwrite the old source cell. Nonempty parts are literal text.
    cell.value = text or None
    if text:
        cell.data_type = "s"


def _formula_cells(worksheet: Worksheet) -> Iterator[Cell]:
    # iter_rows materializes even the gaps between cells on sparse worksheets.
    for cell in worksheet._cells.values():
        if not isinstance(cell, Cell) or cell.data_type != "f":
            continue
        if isinstance(cell.value, DataTableFormula):
            # What-if tables carry separate range and input references beyond the formula tokens.
            raise UnsupportedWorkbookFormulaError()
        yield cell


def _shift_formulas(worksheet: Worksheet, segmented_sheet: str, shift: _ColumnShift) -> None:
    for cell in _formula_cells(worksheet):
        formula = cell.value
        if isinstance(formula, ArrayFormula):
            cell.value = ArrayFormula(
                ref=_shift_reference(formula.ref, worksheet.title, segmented_sheet, shift),
                text=_shift_formula(formula.text or "", worksheet.title, segmented_sheet, shift),
            )
        elif isinstance(formula, str):
            cell.value = _shift_formula(formula, worksheet.title, segmented_sheet, shift)


def _tokenize(formula: str) -> Tokenizer:
    try:
        return Tokenizer(formula)
    except TokenizerError:
        raise UnsupportedWorkbookFormulaError() from None


def _shift_formula(formula: str, home_sheet: str, segmented_sheet: str, shift: _ColumnShift) -> str:
    tokenizer = _tokenize(formula)
    changed = False
    for token in tokenizer.items:
        if token.type != Token.OPERAND or token.subtype != Token.RANGE:
            continue
        shifted = _shift_range(token.value, home_sheet, segmented_sheet, shift)
        changed = changed or shifted != token.value
        token.value = shifted
    return str(tokenizer.render()) if changed else formula


def _shift_range(reference: str, home_sheet: str, segmented_sheet: str, shift: _ColumnShift) -> str:
    qualified = _QUALIFIED_RANGE.fullmatch(reference)
    if qualified is None:
        return _shift_reference(reference, home_sheet, segmented_sheet, shift)
    return ":".join(_shift_reference(end, home_sheet, segmented_sheet, shift) for end in qualified.groups())


def _shift_reference(reference: str, home_sheet: str, segmented_sheet: str, shift: _ColumnShift) -> str:
    """Shift the columns of one A1 reference when it points into the segmented sheet."""
    prefix, separator, cells = reference.rpartition("!")
    sheet = _sheet_name(prefix) if separator else home_sheet
    if sheet is None or sheet.casefold() != segmented_sheet.casefold():
        return reference
    match = _REFERENCE.match(cells)
    if match is None:
        return reference
    groups = list(match.groups())
    ends = [groups[index : index + 3] for index in range(0, len(groups), 3) if groups[index + 1] is not None]
    shifted = [
        f"{absolute}{get_column_letter(shift.new_column(column_index_from_string(letters)))}{row}"
        for absolute, letters, row in ends
    ]
    return f"{prefix}{separator}{':'.join(shifted)}"


def _sheet_name(prefix: str) -> str | None:
    """The sheet a reference prefix names; None for an external or multi-sheet prefix."""
    if prefix.startswith("'") and prefix.endswith("'") and len(prefix) >= 2:
        return prefix[1:-1].replace("''", "'")
    if prefix.startswith("[") or ":" in prefix:
        return None
    return prefix


__all__ = ["UnsupportedWorkbookFormulaError", "validate_segmented_workbook_formulas", "write_segmented_tabular"]
