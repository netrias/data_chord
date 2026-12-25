"""Generic inputs and additional files for optional download integrations."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from netrias_client import TabularDataset

from src.domain.column_cde_map import ColumnCdeMap
from src.domain.data_model_version_reference import DataModelVersionReference


@dataclass(frozen=True)
class ExportContext:
    """Provide the selected standard, confirmed mappings, and final reviewed data to an exporter."""

    model_version: DataModelVersionReference
    source_dataset: TabularDataset
    reviewed_dataset: TabularDataset
    column_mappings: ColumnCdeMap


@dataclass(frozen=True)
class ExportFile:
    """One additional ZIP member produced by an integration."""

    archive_path: str
    content: bytes


AdditionalExporter = Callable[[ExportContext], Iterable[ExportFile]]
