"""Tests for RecommendationType enum and computation logic."""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import AsyncClient

from src.domain.change import RecommendationType
from src.storage import UploadStorage
from tests.conftest import (
    create_harmonized_csv,
    create_manifest_for_file,
    save_test_pvs_by_column,
    store_test_harmonization_manifest,
    upload_file,
)


def _create_completed_manifest(
    storage: UploadStorage,
    file_id: str,
    original_path: Path,
    changes: dict[int, dict[str, str]],
) -> None:
    create_harmonized_csv(storage, file_id, original_path, changes)
    create_manifest_for_file(storage, file_id, original_path, changes)


class TestRecommendationTypeEnum:
    """Tests for RecommendationType enum properties."""

    def test_enum_values_are_strings(self) -> None:
        """Enum values serialize to expected string literals."""

        # Given: the enum values

        # When/Then: values match expected strings
        assert RecommendationType.AI_CHANGED.value == "ai_changed"
        assert RecommendationType.AI_UNCHANGED.value == "ai_unchanged"
        assert RecommendationType.NO_RECOMMENDATION.value == "no_recommendation"

    def test_enum_is_string_subclass(self) -> None:
        """RecommendationType is a str enum for JSON serialization."""

        # Given: the enum class

        # When/Then: enum values are string instances
        assert isinstance(RecommendationType.AI_CHANGED, str)
        assert isinstance(RecommendationType.AI_UNCHANGED, str)
        assert isinstance(RecommendationType.NO_RECOMMENDATION, str)


def _find_transformation(columns: list[dict], column_key: str, original_value: str) -> dict | None:
    """Find a transformation by column and original value in the public Stage 4 response."""
    for col in columns:
        if col["columnKey"] == column_key or col.get("columnLabel") == column_key:
            for transformation in col["transformations"]:
                if transformation["originalValue"] == original_value:
                    return transformation
    return None


def _find_changed_transformation(columns: list[dict], column_key: str) -> dict | None:
    """Find first transformation where original != harmonized for given column."""
    for col in columns:
        if col["columnKey"] == column_key or col.get("columnLabel") == column_key:
            for t in col["transformations"]:
                if t["originalValue"] != t["harmonizedValue"]:
                    return t
    return None


class TestStage4RecommendationTypeContract:
    """Contract tests for recommendationType in Stage 4 API responses."""

    async def test_rows_response_includes_recommendation_type(
        self,
        app_client: AsyncClient,
        temp_storage: UploadStorage,
        sample_csv_path: Path,
    ) -> None:
        """Stage 4 /rows response includes recommendationType field in cells."""
        # Given: uploaded file with manifest containing harmonization data
        file_id = await upload_file(app_client, sample_csv_path)
        changes = {0: {"primary_diagnosis": "Harmonized Value"}}
        _create_completed_manifest(temp_storage, file_id, sample_csv_path, changes)

        # When: requesting rows from Stage 4
        response = await app_client.post(
            "/stage-4/rows",
            json={"file_id": file_id},
        )

        # Then: response is successful and transformations include recommendationType
        assert response.status_code == 200
        data = response.json()
        assert "columns" in data
        assert len(data["columns"]) > 0

        first_column = data["columns"][0]
        assert "transformations" in first_column
        assert len(first_column["transformations"]) > 0

        first_transformation = first_column["transformations"][0]
        assert "recommendationType" in first_transformation
        assert first_transformation["recommendationType"] in [
            "ai_changed",
            "ai_unchanged",
            "no_recommendation",
        ]

    async def test_recommendation_type_reflects_ai_changed(
        self,
        app_client: AsyncClient,
        temp_storage: UploadStorage,
        sample_csv_path: Path,
    ) -> None:
        """recommendationType is ai_changed when harmonized differs from original."""
        # Given: uploaded file with manifest where AI changed a value
        file_id = await upload_file(app_client, sample_csv_path)
        # Change original value to something different
        changes = {0: {"primary_diagnosis": "Different Harmonized Value"}}
        _create_completed_manifest(temp_storage, file_id, sample_csv_path, changes)

        # When: requesting rows from Stage 4
        response = await app_client.post(
            "/stage-4/rows",
            json={"file_id": file_id},
        )

        # Then: the changed transformation has recommendationType = ai_changed
        assert response.status_code == 200
        data = response.json()

        transformation = _find_changed_transformation(data["columns"], "primary_diagnosis")
        assert transformation is not None, "No ai_changed transformation found"
        assert transformation["recommendationType"] == "ai_changed"

    async def test_recommendation_type_reflects_ai_unchanged(
        self,
        app_client: AsyncClient,
        temp_storage: UploadStorage,
        sample_csv_path: Path,
    ) -> None:
        """recommendationType is ai_unchanged when AI kept original value."""
        # Given: uploaded file with manifest where AI kept original value
        file_id = await upload_file(app_client, sample_csv_path)
        # No changes - AI keeps original values
        changes: dict[int, dict[str, str]] = {}
        _create_completed_manifest(temp_storage, file_id, sample_csv_path, changes)

        # When: requesting rows from Stage 4
        response = await app_client.post(
            "/stage-4/rows",
            json={"file_id": file_id},
        )

        # Then: transformations where original == harmonized have recommendationType = ai_unchanged
        assert response.status_code == 200
        data = response.json()

        found_unchanged = False
        for col in data["columns"]:
            for t in col["transformations"]:
                if t["originalValue"] and t["originalValue"] == t["harmonizedValue"]:
                    assert t["recommendationType"] == "ai_unchanged"
                    found_unchanged = True

        assert found_unchanged, "No ai_unchanged transformations found"

    @pytest.mark.parametrize(
        ("source_value", "model_value", "permissible_values", "expected_conformance"),
        [
            pytest.param("Adamantinoma", "", frozenset({"Carcinoma NOS"}), False, id="source-outside-pvs"),
            pytest.param("Lung Cancer", "   ", frozenset({"Lung Cancer"}), True, id="source-inside-pvs"),
        ],
    )
    async def test_no_recommendation_conformance_uses_source_value(
        self,
        app_client: AsyncClient,
        temp_storage: UploadStorage,
        sample_csv_path: Path,
        source_value: str,
        model_value: str,
        permissible_values: frozenset[str],
        expected_conformance: bool,
    ) -> None:
        """A blank model result checks the displayed source value against PVs."""

        # Given: a source value, a blank model result, and a known permissible-value set
        file_id = await upload_file(app_client, sample_csv_path)
        create_harmonized_csv(temp_storage, file_id, sample_csv_path, {})
        store_test_harmonization_manifest(
            temp_storage,
            file_id,
            [{
                "job_id": f"test-job-{file_id}",
                "column_key": "col_0000",
                "column_id": 0,
                "column_name": "primary_diagnosis",
                "to_harmonize": source_value,
                "top_harmonization": model_value,
                "ontology_id": None,
                "top_harmonizations": [],
                "match_fidelity": "approximate",
                "error": None,
                "row_indices": [0],
                "manual_overrides": [],
            }],
        )
        save_test_pvs_by_column(file_id, {"col_0000": permissible_values})

        # When: the client requests Stage 4 review rows
        response = await app_client.post(
            "/stage-4/rows",
            json={"file_id": file_id},
        )

        # Then: conformance describes the source value that Stage 4 displays
        assert response.status_code == 200
        transformation = _find_transformation(response.json()["columns"], "primary_diagnosis", source_value)
        assert transformation is not None, "No transformation found for primary_diagnosis"
        assert transformation["recommendationType"] == "no_recommendation"
        assert transformation["isPVConformant"] is expected_conformance
