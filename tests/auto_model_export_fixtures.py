"""Independently constructed Auto-Model publications for exporter tests."""

from __future__ import annotations

import base64
import hashlib
import json

from src.domain.data_model_version_reference import DataModelVersionReference
from tests.test_flat_dynamodb_reference_data import Table as MockTable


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


def node_table(
    version: DataModelVersionReference, *, without_nodes: bool = False, missing_descriptions: bool = False,
) -> MockTable:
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
    if missing_descriptions:
        for cde in cdes:
            for relation in cde["node_relations"]:
                relation["description"] = None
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
    return MockTable(items={(str(row["pk"]), str(row["sk"])): row for row in rows})

