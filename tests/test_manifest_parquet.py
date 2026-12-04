"""Feature tests for manifest parquet read/write operations."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from netrias_client import TabularColumn, TabularDataset, TabularFormat, dataset_from_rows, write_tabular

from src.domain.columns import ColumnKey
from src.domain.data_model_version_reference import DataModelVersionReference
from src.domain.harmonization import HarmonizeStatus, MatchFidelity
from src.domain.manifest import ColumnMappingManifest, ManifestRow
from src.integrations import harmonize
from src.integrations.harmonize import (
    FileHarmonizationService,
    TermHarmonizationRequest,
    TermHarmonizationResponse,
)
from src.persistence.manifest_reader import read_manifest_parquet
from src.persistence.manifest_schema import get_manifest_schema
from src.persistence.manifest_writer import _write_manifest_parquet
from src.persistence.pv_manifest_store import ColumnPvSets
from src.stage_5_review_summary.use_cases import _manifest_to_json


class TestManifestParquetSchema:
    """Manifest parquet schema structure."""

    def test_schema_includes_manual_overrides_field(self) -> None:
        """The manifest schema defines manual_overrides as a list of structs."""

        # Given: The manifest schema definition
        schema = get_manifest_schema()

        # When: Field names are extracted
        field_names = [field.name for field in schema]

        # Then: manual_overrides field exists
        assert "manual_overrides" in field_names

    def test_schema_does_not_include_pv_adjustment(self) -> None:
        """pv_adjustment was removed — schema should not contain it."""

        schema = get_manifest_schema()
        field_names = [field.name for field in schema]

        assert "pv_adjustment" not in field_names

    def test_schema_preserves_the_provider_field_types(self) -> None:
        # Given the provider's manual override field type
        override_struct = pa.struct([
            ("user_id", pa.string()),
            ("timestamp", pa.string()),
            ("value", pa.string()),
        ])

        # When Data Chord builds the manifest schema
        schema = get_manifest_schema()

        # Then the schema retains the provider fields and adds the stored column key
        assert schema == pa.schema([
            ("job_id", pa.string()),
            ("column_key", pa.string()),
            ("column_id", pa.int64()),
            ("column_name", pa.string()),
            ("to_harmonize", pa.string()),
            ("top_harmonization", pa.string()),
            ("ontology_id", pa.string()),
            ("top_harmonizations", pa.list_(pa.string())),
            ("match_fidelity", pa.string()),
            ("error", pa.string()),
            ("row_indices", pa.list_(pa.int64())),
            ("manual_overrides", pa.list_(override_struct)),
        ])

    def test_reader_rejects_partial_provider_schema(self, tmp_path: Path) -> None:
        """A valid Parquet container is not a valid harmonization manifest by accident."""
        path = tmp_path / "partial.parquet"
        pq.write_table(pa.table({"job_id": ["job-1"]}), path)

        assert read_manifest_parquet(path) is None

    def test_reader_accepts_provider_numeric_types_and_absent_overrides(self, tmp_path: Path) -> None:
        """Read the manifest shape returned by the live harmonization provider."""
        path = tmp_path / "provider.parquet"
        table = pa.table({
            "job_id": pa.array(["job-1"], type=pa.string()),
            "column_id": pa.array([3], type=pa.int32()),
            "column_name": pa.array(["diagnosis"], type=pa.string()),
            "to_harmonize": pa.array(["lung cancer"], type=pa.string()),
            "top_harmonization": pa.array(["Lung Cancer"], type=pa.string()),
            "ontology_id": pa.array([123], type=pa.int64()),
            "top_harmonizations": pa.array([["Lung Cancer"]], type=pa.list_(pa.string())),
            "confidence_score": pa.array([0.75], type=pa.float32()),
            "error": pa.array([None], type=pa.string()),
            "row_indices": pa.array([[7]], type=pa.list_(pa.int64())),
        })
        pq.write_table(table, path)

        summary = read_manifest_parquet(path)

        assert summary is not None
        assert len(summary.rows) == 1
        assert summary.rows[0].column_id == 3
        assert summary.rows[0].ontology_id == "123"
        assert summary.rows[0].match_fidelity is MatchFidelity.NONE
        assert summary.rows[0].column_name == "diagnosis"

    def test_reader_returns_the_stored_column_key(self, tmp_path: Path) -> None:
        # Given a manifest row whose column key does not match its output position
        row = ManifestRow(
            job_id="job-1",
            column_key=ColumnKey("col_0003"),
            column_id=0,
            column_name="diagnosis",
            to_harmonize="lung cancer",
            top_harmonization="Lung Cancer",
            ontology_id=None,
            top_harmonizations=["Lung Cancer"],
            match_fidelity=MatchFidelity.STRONG,
            error=None,
            row_indices=[0],
        )
        path = tmp_path / "manifest.parquet"
        assert _write_manifest_parquet(path, [row])

        # When the manifest is read
        summary = read_manifest_parquet(path)

        # Then the row is unchanged, with the stored key and the output position
        assert summary is not None
        assert summary.rows == [row]

    def test_reader_derives_the_column_key_for_a_legacy_manifest(self, tmp_path: Path) -> None:
        # Given a manifest written before column keys were stored
        path = tmp_path / "legacy.parquet"
        legacy_schema = pa.schema([field for field in get_manifest_schema() if field.name != "column_key"])
        pq.write_table(
            pa.table(
                {
                    "job_id": ["job-1", "job-1"],
                    "column_id": [0, 12],
                    "column_name": ["record_id", "diagnosis"],
                    "to_harmonize": ["R1", "lung cancer"],
                    "top_harmonization": ["", "Lung Cancer"],
                    "ontology_id": [None, None],
                    "top_harmonizations": [[], ["Lung Cancer"]],
                    "match_fidelity": ["none", "strong"],
                    "error": [None, None],
                    "row_indices": [[0], [0]],
                    "manual_overrides": [[], []],
                },
                schema=legacy_schema,
            ),
            path,
        )
        assert "column_key" not in pq.read_schema(path).names

        # When the manifest is read
        summary = read_manifest_parquet(path)

        # Then each column key comes from the row's column position, as before
        assert summary is not None
        assert [(row.column_id, row.column_key) for row in summary.rows] == [
            (0, ColumnKey("col_0000")),
            (12, ColumnKey("col_0012")),
        ]

    @pytest.mark.parametrize("stored_key", [None, ""])
    def test_reader_rejects_a_row_without_a_column_key(self, tmp_path: Path, stored_key: str | None) -> None:
        # Given a current-format manifest row with a missing or empty column key
        path = tmp_path / "corrupt.parquet"
        fields: dict[str, list[object]] = {name: [None] for name in get_manifest_schema().names}
        fields.update({
            "job_id": ["job-1"],
            "column_key": [stored_key],
            "column_id": [0],
            "column_name": ["diagnosis"],
            "to_harmonize": ["lung cancer"],
            "top_harmonization": ["Lung Cancer"],
            "match_fidelity": ["strong"],
            "row_indices": [[0]],
        })
        pq.write_table(pa.table(fields, schema=get_manifest_schema()), path)

        # When the manifest is read
        summary = read_manifest_parquet(path)

        # Then the corrupt manifest is unreadable instead of guessing a key from the position
        assert summary is None

    def test_writer_emits_empty_legacy_override_field(self, tmp_path: Path) -> None:
        """The provider field remains physical, but review state is not stored in it."""
        # Given a manifest row with no manual overrides
        row = ManifestRow(
            job_id="job-1",
            column_key=ColumnKey("col_0000"),
            column_id=0,
            column_name="diagnosis",
            to_harmonize="lung cancer",
            top_harmonization="Lung Cancer",
            ontology_id=None,
            top_harmonizations=["Lung Cancer"],
            match_fidelity=MatchFidelity.STRONG,
            error=None,
            row_indices=[0],
        )

        path = tmp_path / "manifest.parquet"

        # When the manifest is written and read back as Parquet
        assert _write_manifest_parquet(path, [row])
        table = pq.read_table(path)

        # Then the legacy provider field contains an empty list
        assert table["manual_overrides"].to_pylist() == [[]]


class _UnmatchedProvider:
    def harmonize(
        self,
        requests: tuple[TermHarmonizationRequest, ...],
    ) -> tuple[TermHarmonizationResponse, ...]:
        return tuple(TermHarmonizationResponse(None, MatchFidelity.NONE) for _request in requests)


def test_harmonization_service_writes_the_dataset_column_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a dataset whose only column has key col_0003 at position 0
    source = tmp_path / "source.csv"
    write_tabular(source, dataset_from_rows(headers=["diagnosis"], rows=[["lung"]], source_format=TabularFormat.CSV))
    keyed_dataset = TabularDataset(
        columns=[TabularColumn(key="col_0003", index=0, header="diagnosis")],
        rows=[["lung"]],
        source_format=TabularFormat.CSV,
    )
    monkeypatch.setattr(harmonize, "read_tabular", lambda _path, _sheet: keyed_dataset)
    mapping = ColumnMappingManifest.from_payload_strict(
        {"column_mappings": {"col_0003": {"cde_key": "primary_diagnosis", "cde_id": 1}}},
    )

    # When the production harmonization service runs and writes its manifest
    result = FileHarmonizationService(_UnmatchedProvider()).run(
        file_path=source,
        data_model_version=DataModelVersionReference("gc", "11.0.4"),
        prepared_manifest=mapping,
        column_pv_sets=ColumnPvSets({ColumnKey("col_0003"): frozenset({"Lung Cancer"})}),
        use_cache=False,
    )

    # Then the stored manifest records the dataset's key and the column's position
    assert result.status is HarmonizeStatus.SUCCEEDED
    assert result.manifest_path is not None
    table = pq.read_table(result.manifest_path)
    assert table.select(["column_key", "column_id"]).to_pylist() == [{"column_key": "col_0003", "column_id": 0}]


class TestManifestToJson:
    """JSON conversion preserves manifest data without review-audit state."""

    def test_manifest_to_json_handles_none_values(self) -> None:
        """Manifest JSON preserves nullable provider values."""
        # Given a manifest with an absent ontology identifier and a non-positional column key.
        row = ManifestRow(
            job_id="job-789",
            column_key=ColumnKey("col_0003"),
            column_id=0,
            column_name="col_without_extras",
            to_harmonize="value",
            top_harmonization="Value",
            ontology_id=None,
            top_harmonizations=["Value"],
            match_fidelity=MatchFidelity.STRONG,
            error=None,
            row_indices=[0],
        )

        with TemporaryDirectory() as tmpdir:
            manifest_path = Path(tmpdir) / "test_manifest.parquet"
            _write_manifest_parquet(manifest_path, [row])

            summary = read_manifest_parquet(manifest_path)
            assert summary is not None
            # When the parsed audit is exported as JSON.
            json_str = _manifest_to_json(summary)

            # Then the missing identifier and the distinct key and position survive in JSON.
            assert json_str is not None
            data = json.loads(json_str)
            parsed = data[0]

            assert parsed["ontology_id"] is None
            assert parsed["column_key"] == "col_0003"
            assert parsed["column_id"] == 0
