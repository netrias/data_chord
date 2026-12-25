"""Selection and lazy construction of optional download integrations."""

from unittest.mock import Mock

import pytest
from netrias_client import TabularFormat, dataset_from_rows

from src.app import dependencies
from src.domain.column_cde_map import ColumnCdeMap
from src.domain.data_model_version_reference import DataModelVersionReference
from src.domain.download_export import ExportContext
from src.integrations.dynamodb_reference_data import DynamoDbReferenceDataRepository
from src.settings import ConfigurationError, get_additional_exporter_name
from tests.auto_model_export_fixtures import node_table


def test_standard_export_selection_does_not_construct_reference_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    """Given no configured exporter, when selecting, then no exporter or repository is constructed."""
    # Given standard configuration and a reference repository factory that must never run.
    monkeypatch.delenv("DATA_CHORD_ADDITIONAL_EXPORTER", raising=False)
    factory = Mock(side_effect=AssertionError("No optional reference reads expected"))
    monkeypatch.setattr(dependencies, "get_reference_data_repository", factory)

    # When dependencies select an additional exporter.
    exporter = dependencies.get_additional_exporter()

    # Then standard download packaging needs no exporter or reference client.
    assert exporter is None
    factory.assert_not_called()


def test_demo_ignores_auto_model_export_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    """Given demo mode with an inherited export setting, when selecting, then demo downloads stay standard."""
    # Given demo mode, an Auto-Model setting, and a forbidden reference repository factory.
    monkeypatch.setenv("DATA_CHORD_MODE", "demo")
    monkeypatch.setenv("DATA_CHORD_ADDITIONAL_EXPORTER", "auto_model")
    factory = Mock(side_effect=AssertionError("Demo export must not initialize Auto-Model"))
    monkeypatch.setattr(dependencies, "get_reference_data_repository", factory)

    # When the application selects the demo's optional exporter.
    exporter = dependencies.get_additional_exporter()

    # Then no client-specific export is enabled in the demo.
    assert exporter is None
    factory.assert_not_called()


def test_auto_model_repository_is_initialized_only_during_export(monkeypatch: pytest.MonkeyPatch) -> None:
    """Given Auto-Model configuration, when selecting and exporting, then repository creation is deferred."""
    # Given a published model, an observable repository constructor, and final reviewed data.
    monkeypatch.setenv("DATA_CHORD_MODE", "normal")
    monkeypatch.setenv("DATA_CHORD_ADDITIONAL_EXPORTER", "auto_model")
    version = DataModelVersionReference("gc", "13.0.0")
    factory = Mock(side_effect=lambda: DynamoDbReferenceDataRepository(node_table(version)))
    monkeypatch.setattr(dependencies, "get_reference_data_repository", factory)
    dataset = dataset_from_rows(headers=["stage"], rows=[["I"]], source_format=TabularFormat.CSV)
    context = ExportContext(version, dataset, dataset, ColumnCdeMap.from_strings({"col_0000": "stage"}))

    # When an exporter is selected, followed by executing its lazy export operation.
    exporter = dependencies.get_additional_exporter()
    calls_after_selection = factory.call_count
    files = tuple(exporter(context)) if exporter is not None else ()

    # Then construction occurs only during execution and produces the Auto-Model files.
    assert calls_after_selection == 0
    assert exporter is not None
    factory.assert_called_once()
    assert {file.archive_path for file in files} == {
        "nodes/diagnosis.csv", "nodes/sample.csv", "node_suggestions.json",
    }


def test_invalid_export_setting_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """Given an unknown exporter setting, when reading configuration, then the setting is rejected explicitly."""
    # Given an unsupported integration name.
    monkeypatch.setenv("DATA_CHORD_ADDITIONAL_EXPORTER", "unknown")

    # When configuration reads the optional export selection.
    with pytest.raises(ConfigurationError) as captured:
        get_additional_exporter_name()

    # Then the error identifies the setting and supported value.
    assert str(captured.value) == "DATA_CHORD_ADDITIONAL_EXPORTER must be empty or auto_model"
