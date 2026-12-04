"""Tests for AI output whitespace stripping at the reader boundary.

Validates that artifact whitespace from the harmonization service is preserved
when reading manifest parquet, while user data (to_harmonize) is preserved.
"""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

from src.domain.columns import ColumnKey
from src.domain.harmonization import MatchFidelity
from src.domain.manifest.models import ManifestRow
from src.persistence.manifest_reader import read_manifest_parquet
from src.persistence.manifest_writer import _write_manifest_parquet


def _make_row(
    to_harmonize: str = "lung cancer",
    top_harmonization: str = "Lung Cancer",
    top_harmonizations: list[str] | None = None,
) -> ManifestRow:
    return ManifestRow(
        job_id="j1",
        column_key=ColumnKey("col_0000"),
        column_id=0,
        column_name="dx",
        to_harmonize=to_harmonize,
        top_harmonization=top_harmonization,
        ontology_id=None,
        top_harmonizations=top_harmonizations or ["Lung Cancer"],
        match_fidelity=MatchFidelity.STRONG,
        error=None,
        row_indices=[0],
    )


def _write_and_read_back(row: ManifestRow) -> ManifestRow:
    with TemporaryDirectory() as tmpdir:
        path = Path(tmpdir) / "manifest.parquet"
        _write_manifest_parquet(path, [row])
        summary = read_manifest_parquet(path)
    assert summary is not None, "read_manifest_parquet returned None"
    assert len(summary.rows) == 1
    return summary.rows[0]


class TestReaderPreservesExactValues:
    """Read the exact strings recorded in the audit."""

    def test_top_harmonization_is_preserved(self) -> None:
        """Artifact whitespace on top_harmonization survives the audit round trip."""
        # Given: manifest row with whitespace in AI output
        row = _make_row(top_harmonization="  Lung Cancer  ")
        assert row.top_harmonization == "  Lung Cancer  "  # negative: whitespace exists

        # When: written to parquet and read back
        result = _write_and_read_back(row)

        # Then: top_harmonization is preserved
        assert result.top_harmonization == row.top_harmonization

    def test_top_harmonizations_list_items_are_preserved(self) -> None:
        """Each suggestion in the alternatives list is preserved."""
        # Given: manifest with whitespace in suggestion list
        suggestions = [" Lung Cancer ", "  Breast Cancer"]
        row = _make_row(top_harmonizations=suggestions)
        assert row.top_harmonizations[0] == " Lung Cancer "  # negative: whitespace exists

        # When: written and read back
        result = _write_and_read_back(row)

        # Then: each suggestion is preserved
        assert result.top_harmonizations == suggestions

    def test_to_harmonize_is_NOT_stripped(self) -> None:
        """User data (to_harmonize) must preserve whitespace — it is semantically significant."""
        # Given: manifest where user's original data has trailing space
        row = _make_row(to_harmonize="lung cancer ")
        assert row.to_harmonize == "lung cancer "  # negative: whitespace exists

        # When: written and read back
        result = _write_and_read_back(row)

        # Then: to_harmonize retains its trailing space
        assert result.to_harmonize == "lung cancer "
