"""Write the upload with segmented source columns replaced by their derived columns.

Stage 3 harmonizes this copy in place of the upload. Only the derived columns
are new. Every other cell keeps its native type and value, so a number, a date
or a formula in an unsegmented column is not turned into text.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from netrias_client import TabularDataset, TabularFormat, write_tabular
from openpyxl import load_workbook
from openpyxl.cell.cell import MergedCell
from openpyxl.formula.tokenizer import Token, Tokenizer
from openpyxl.utils.cell import column_index_from_string, get_column_letter
from openpyxl.worksheet.formula import ArrayFormula
from openpyxl.worksheet.worksheet import Worksheet

from src.domain.columns import ColumnKey, column_positions
from src.domain.segmentation import SegmentationSpec

# A cell ("$B$2"), a cell range ("B2:C9") or a column range ("B:C"). Row ranges
# ("1:1"), names and table references do not match and are left as they are.
_CELL_END: Final = r"(\$?)([A-Z]{1,3})(\$?\d+)"
_COLUMN_END: Final = r"(\$?)([A-Z]{1,3})()"
_REFERENCE: Final = re.compile(
    rf"^{_CELL_END}(?::{_CELL_END})?$|^{_COLUMN_END}:{_COLUMN_END}$"
)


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
    workbook = load_workbook(upload)
    sheet = workbook[segmented.sheet_name] if segmented.sheet_name is not None else workbook.worksheets[0]
    original_positions = column_positions(original.columns)
    shift = _ColumnShift(
        {original_positions[source_key] + 1: len(spec.parts) - 1 for source_key, spec in segmentations.items()}
    )
    for worksheet in workbook.worksheets:
        _shift_formulas(worksheet, sheet.title, shift)
    for source_column in sorted(shift.extra_by_source, reverse=True):
        sheet.insert_cols(source_column + 1, shift.extra_by_source[source_column])
    segmented_positions = column_positions(segmented.columns)
    for source_key, spec in segmentations.items():
        first_column = shift.new_column(original_positions[source_key] + 1)
        for offset, part in enumerate(spec.parts):
            position = segmented_positions[spec.derived_column(part).key]
            _write_column(sheet, first_column + offset, segmented, position)
    # Moved formulas have no cached values; ask the spreadsheet to recalculate on open.
    workbook.calculation.fullCalcOnLoad = True
    workbook.save(output)


@dataclass(frozen=True)
class _ColumnShift:
    """Where each sheet column moves when segmented columns gain extra columns.

    ``extra_by_source`` maps a 1-based source column to the columns added after
    it. A reference to the source column itself then points to its first part.
    """

    extra_by_source: Mapping[int, int]

    def new_column(self, column: int) -> int:
        return column + sum(extra for source, extra in self.extra_by_source.items() if source < column)


def _write_column(sheet: Worksheet, column: int, dataset: TabularDataset, position: int) -> None:
    sheet.cell(row=1, column=column, value=dataset.columns[position].header or None)
    for row_number, row in enumerate(dataset.rows, start=2):
        sheet.cell(row=row_number, column=column, value=row[position] or None)


def _shift_formulas(worksheet: Worksheet, segmented_sheet: str, shift: _ColumnShift) -> None:
    for row in worksheet.iter_rows():
        for cell in row:
            if isinstance(cell, MergedCell):
                continue
            if isinstance(cell.value, ArrayFormula):
                cell.value = ArrayFormula(
                    ref=_shift_reference(cell.value.ref, worksheet.title, segmented_sheet, shift),
                    text=_shift_formula(cell.value.text or "", worksheet.title, segmented_sheet, shift),
                )
            elif cell.data_type == "f" and isinstance(cell.value, str):
                cell.value = _shift_formula(cell.value, worksheet.title, segmented_sheet, shift)


def _shift_formula(formula: str, home_sheet: str, segmented_sheet: str, shift: _ColumnShift) -> str:
    tokenizer = Tokenizer(formula)
    changed = False
    for token in tokenizer.items:
        if token.type != Token.OPERAND or token.subtype != Token.RANGE:
            continue
        shifted = _shift_reference(token.value, home_sheet, segmented_sheet, shift)
        changed = changed or shifted != token.value
        token.value = shifted
    return str(tokenizer.render()) if changed else formula


def _shift_reference(reference: str, home_sheet: str, segmented_sheet: str, shift: _ColumnShift) -> str:
    """Shift the columns of one A1 reference when it points into the segmented sheet."""
    prefix, separator, cells = reference.rpartition("!")
    sheet = _sheet_name(prefix) if separator else home_sheet
    if sheet != segmented_sheet:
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


__all__ = ["write_segmented_tabular"]
