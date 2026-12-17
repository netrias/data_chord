"""Read download node memberships from actual DynamoDB row shapes."""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Mapping

import pytest

from src.domain.data_model_version_reference import DataModelVersionReference
from src.domain.reference_data import ReferenceDataCorruptError
from src.integrations.dynamodb_reference_data import DynamoDbReferenceDataRepository
from tests.test_flat_dynamodb_reference_data import Table as FakeTable


def _digest(value: object) -> str:
    """Hash an independently constructed publisher-format fixture payload."""
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _id(version: DataModelVersionReference, key: str, node: str | None = None) -> int:
    """Generate fixture IDs using the documented publication identity rule."""
    parts = ["CDE", version.data_model_key, version.external_version_number]
    if node is not None:
        parts.append(node)
    return int.from_bytes(hashlib.sha256("|".join([*parts, key]).encode()).digest()[:8], "big") & 0x7FFFFFFFFFFFFFFF


def _fixture_cde(version: DataModelVersionReference, key: str, nodes: list[str]) -> dict:
    """Specify all CDE relationship fields independently of the reader."""
    return {
        "cde_key": key,
        "cde_id": _id(version, key),
        "values": [],
        "node_relations": [
            {
                "node_name": node,
                "node_cde_id": _id(version, key, node),
                "source_node_cde_id": f"{node}-{key}",
                "description": f"{node} stage description" if key == "stage" else None,
                "data_type": "string",
                "is_key": False,
                "is_required": False,
            }
            for node in nodes
        ],
    }


def node_table(version: DataModelVersionReference, *, without_nodes: bool = False) -> FakeTable:
    """Seed a complete paginated publication independently of production reader helpers."""

    def encoded(text: str) -> str:
        """Encode a fixture key in the documented publisher format."""
        return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")

    pk = f"MODEL#{encoded(version.data_model_key)}#VERSION#{encoded(version.external_version_number)}"
    nodes = [] if without_nodes else ["diagnosis", "sample", "unused"]
    cdes = [
        _fixture_cde(version, "sample_type", [] if without_nodes else ["sample"]),
        _fixture_cde(version, "stage", [] if without_nodes else ["diagnosis", "sample"]),
    ]
    identity: dict[str, object] = {
        "pk": pk,
        "schema_version": 2,
        "data_model_key": version.data_model_key,
        "external_version_number": version.external_version_number,
    }
    payload = {
        "schema_version": 2,
        "data_model_key": version.data_model_key,
        "external_version_number": version.external_version_number,
        "label": "Model",
        "nodes": nodes,
        "cdes": cdes,
    }
    rows: list[dict[str, object]] = [
        identity | {"sk": "IMPORT", "digest": _digest(payload)},
        identity
        | {
            "sk": "META",
            "label": "Model",
            "nodes": nodes,
            "node_count": len(nodes),
            "node_cde_count": 0 if without_nodes else 3,
            "cde_key_count": 2,
            "value_count": 0,
            "digest": _digest(payload),
        },
    ]
    for cde in cdes:
        rows.append(
            {
                "pk": pk,
                "sk": f"CDE#{encoded(cde['cde_key'])}#META",
                "schema_version": 2,
                "cde_key": cde["cde_key"],
                "cde_id": cde["cde_id"],
                "node_relations": cde["node_relations"],
                "value_count": 0,
                "chunk_count": 0,
                "digest": _digest([]),
            }
        )
    catalog = [
        {
            "data_model_key": version.data_model_key,
            "external_version_number": version.external_version_number,
            "label": "Model",
        }
    ]
    for sk in ("IMPORT", "META"):
        rows.append(
            {
                "pk": "CATALOG",
                "sk": sk,
                "schema_version": 2,
                "model_count": 1,
                "digest": _digest(catalog),
                "source_digest": "a" * 64,
            }
        )
    rows.append({"pk": "CATALOG", "sk": pk, "schema_version": 2, **catalog[0]})
    return FakeTable(items={(str(row["pk"]), str(row["sk"])): row for row in rows})


def test_reader_loads_all_node_memberships_across_pages() -> None:
    """Given shared relationships, when reading, then every node gets its CDEs."""
    # Given a published model with a shared CDE, a node-specific CDE and an empty node.
    version = DataModelVersionReference("gc", "13.0.0")
    table = node_table(version)
    repository = DynamoDbReferenceDataRepository(table)

    # When the production reader loads this exact model's node associations.
    result = repository.load_node_cdes(version)

    # Then shared CDEs remain associated with both nodes and pagination is consumed.
    assert result == {"diagnosis": ("stage",), "sample": ("sample_type", "stage"), "unused": ()}
    assert table.query_calls == 4


def test_reader_loads_node_specific_descriptions_and_normalizes_missing_descriptions() -> None:
    """Given node-specific and missing descriptions, when reading, then both are represented accurately."""
    # Given published rows with different stage descriptions and no sample_type description.
    version = DataModelVersionReference("gc", "13.0.0")
    repository = DynamoDbReferenceDataRepository(node_table(version))

    # When the production reader loads descriptions for the selected model version.
    descriptions = repository.load_node_cde_descriptions(version)

    # Then descriptions belong to their own nodes and missing descriptions are empty strings.
    assert descriptions == {
        "diagnosis": {"stage": "diagnosis stage description"},
        "sample": {"sample_type": "", "stage": "sample stage description"},
        "unused": {},
    }


@pytest.mark.parametrize(
    ("damage", "expected_error"),
    [
        ("missing_meta", "no complete marker"),
        ("seal", "model digest is invalid"),
        ("unknown_node", "id is invalid"),
        ("duplicate", "node CDE ids must be unique"),
        ("count", "node cde count is invalid"),
    ],
)
def test_reader_rejects_incomplete_or_inconsistent_node_metadata(damage: str, expected_error: str) -> None:
    """Given corrupt node metadata, when loading memberships, then the reader reports corruption."""
    # Given one published model with a damaged completion marker or relationship.
    version = DataModelVersionReference("gc", "13.0.0")
    table = node_table(version)
    meta_key = next(key for key in table.items if key[0] != "CATALOG" and key[1] == "META")
    cde = next(row for row in table.items.values() if row.get("cde_key") == "stage")
    _damage_rows(table, meta_key, cde, damage)
    repository = DynamoDbReferenceDataRepository(table)

    # When the production reader tries to load node memberships.
    with pytest.raises(ReferenceDataCorruptError) as captured:
        repository.load_node_cdes(version)

    # Then the invalid source is rejected rather than treated as a schema without nodes.
    assert expected_error in str(captured.value)


def _damage_rows(table: FakeTable, meta_key: tuple[str, str], cde: dict[str, object], damage: str) -> None:
    """Apply the one metadata defect selected by the rejection test."""
    if damage == "missing_meta":
        del table.items[meta_key]
    elif damage == "seal":
        table.items[meta_key]["digest"] = "b" * 64
    elif damage == "count":
        table.items[meta_key]["node_cde_count"] = 99
    else:
        cde["node_relations"] = (
            [dict(cde["node_relations"][0], node_name="unknown")]
            if damage == "unknown_node"
            else [cde["node_relations"][0], cde["node_relations"][0]]
        )


def test_schema_without_nodes_returns_empty_memberships() -> None:
    """Given a node-free model, when reading memberships, then the reader returns an empty mapping."""
    # Given schema-2 metadata explicitly declaring no nodes and no relationships.
    version = DataModelVersionReference("gc", "13.0.0")
    table = node_table(version, without_nodes=True)
    repository = DynamoDbReferenceDataRepository(table)

    # When the production reader reads the model.
    result: Mapping[str, tuple[str, ...]] = repository.load_node_cdes(version)

    # Then an explicitly node-free schema produces the required empty result.
    assert result == {}
