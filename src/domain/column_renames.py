"""User-selected output column names keyed by source column identity."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from src.domain.columns import ColumnKey, column_key_from_string


def clean_output_name(raw: str) -> str:
    """The one rule for a user-entered output column name: surrounding spaces are removed.

    Callers decide what a blank result means: a rename is dropped, a segment part is rejected.
    Duplicate output names across columns are valid (ADR 009).
    """
    return raw.strip()


@dataclass(frozen=True)
class ColumnRenameSet:
    """Immutable user-selected output names keyed by source column identity."""

    renames: Mapping[ColumnKey, str]

    def __post_init__(self) -> None:
        object.__setattr__(self, "renames", MappingProxyType(dict(self.renames)))

    @classmethod
    def from_dict(cls, renames: Mapping[str, str]) -> ColumnRenameSet:
        return cls(
            renames={
                column_key_from_string(column_key): cleaned_name
                for column_key, column_name in renames.items()
                if (cleaned_name := clean_output_name(column_name))
            }
        )

    def to_strings(self) -> dict[str, str]:
        return {str(column_key): column_name for column_key, column_name in self.renames.items()}


__all__ = ["ColumnRenameSet", "clean_output_name"]
