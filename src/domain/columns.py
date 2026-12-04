"""Stable tabular column identity shared across review, manifest, and cache logic."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import NewType

from netrias_client import TabularColumn
from netrias_client import column_key_for_index as _sdk_column_key_for_index

ColumnKey = NewType("ColumnKey", str)


def column_key_for_index(index: int) -> ColumnKey:
    return ColumnKey(_sdk_column_key_for_index(index))


def column_key_from_string(value: str) -> ColumnKey:
    return ColumnKey(value)


@dataclass(frozen=True)
class ColumnIdentity:
    key: ColumnKey
    header: str


def column_positions(columns: Iterable[TabularColumn]) -> Mapping[ColumnKey, int]:
    """Resolve keys through the dataset's own columns; a key is not a position."""
    return MappingProxyType({column_key_from_string(column.key): column.index for column in columns})


__all__ = [
    "ColumnIdentity",
    "ColumnKey",
    "column_key_for_index",
    "column_key_from_string",
    "column_positions",
]
