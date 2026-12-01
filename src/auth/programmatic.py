"""Authenticate API credentials and authorize short-lived artifact downloads."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from types import MappingProxyType
from typing import cast

from starlette.datastructures import QueryParams

from src.settings import ConfigurationError, get_programmatic_api_key

_REGISTRY_VARIABLE = "DATA_CHORD_API_KEY_REGISTRY"
_ID = re.compile(r"[a-f0-9]{32}")
_DIGEST = re.compile(r"[a-f0-9]{64}")
_ARTIFACT_TTL_SECONDS = 15 * 60
PROGRAMMATIC_USER_ID = "programmatic-api"
PROGRAMMATIC_ORGANIZATION_OWNER_PREFIX = "programmatic-org:"


class InvalidProgrammaticApiKeyError(RuntimeError):
    """The supplied credential or signed artifact link is invalid."""


class ProgrammaticApiNotConfiguredError(RuntimeError):
    """The deployment has no programmatic credentials."""


@dataclass(frozen=True)
class ProgrammaticIdentity:
    organization_id: str
    key_id: str

    @property
    def workflow_owner_id(self) -> str:
        if self == _LEGACY_IDENTITY:
            return PROGRAMMATIC_USER_ID
        return PROGRAMMATIC_ORGANIZATION_OWNER_PREFIX + self.organization_id


_LEGACY_IDENTITY = ProgrammaticIdentity("legacy", "legacy")


@dataclass(frozen=True)
class _Registry:
    signing_key: bytes = field(repr=False)
    by_fingerprint: Mapping[str, ProgrammaticIdentity] = field(repr=False)
    by_key_id: Mapping[str, ProgrammaticIdentity]


def _required_hex(fields: Mapping[str, object], name: str, pattern: re.Pattern[str]) -> str:
    value = fields.get(name)
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ConfigurationError(f"{_REGISTRY_VARIABLE} has an invalid {name}")
    return value


def _credential_fields(raw: object) -> dict[str, object]:
    if not isinstance(raw, dict) or set(raw) != {"organization_id", "key_id", "key_sha256"}:
        raise ConfigurationError(f"{_REGISTRY_VARIABLE} has an invalid key entry")
    return cast("dict[str, object]", raw)


@lru_cache(maxsize=1)
def _parse_registry(raw: str) -> _Registry:
    try:
        data: object = json.loads(raw)
    except ValueError:
        raise ConfigurationError(f"{_REGISTRY_VARIABLE} must be a JSON object") from None
    if not isinstance(data, dict) or set(data) != {"signing_key", "keys"}:
        raise ConfigurationError(f"{_REGISTRY_VARIABLE} requires signing_key and keys")
    fields = cast("dict[str, object]", data)
    signing_key = bytes.fromhex(_required_hex(fields, "signing_key", _DIGEST))
    keys = fields["keys"]
    if not isinstance(keys, list):
        raise ConfigurationError(f"{_REGISTRY_VARIABLE} keys must be a list")
    return _registry_with_keys(signing_key, cast("list[object]", keys))


def _registry_with_keys(signing_key: bytes, keys: list[object]) -> _Registry:
    by_fingerprint: dict[str, ProgrammaticIdentity] = {}
    by_key_id: dict[str, ProgrammaticIdentity] = {}
    for raw in keys:
        fields = _credential_fields(raw)
        identity = ProgrammaticIdentity(
            organization_id=_required_hex(fields, "organization_id", _ID),
            key_id=_required_hex(fields, "key_id", _ID),
        )
        fingerprint = _required_hex(fields, "key_sha256", _DIGEST)
        if fingerprint in by_fingerprint or identity.key_id in by_key_id:
            raise ConfigurationError(f"{_REGISTRY_VARIABLE} contains a duplicate credential")
        by_fingerprint[fingerprint] = identity
        by_key_id[identity.key_id] = identity
    return _Registry(signing_key, MappingProxyType(by_fingerprint), MappingProxyType(by_key_id))


def _fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _registry() -> _Registry | None:
    raw = os.getenv(_REGISTRY_VARIABLE)
    return _parse_registry(raw) if raw is not None else None


def validate_programmatic_registry() -> None:
    registry = _registry()
    legacy_key = get_programmatic_api_key()
    if registry is not None and legacy_key and _fingerprint(legacy_key) in registry.by_fingerprint:
        raise ConfigurationError(f"{_REGISTRY_VARIABLE} must not contain the legacy credential")


def authenticate_programmatic_key(presented: list[str]) -> ProgrammaticIdentity:
    legacy_key = get_programmatic_api_key()
    registry = _registry()
    if legacy_key is None and (registry is None or not registry.by_key_id):
        raise ProgrammaticApiNotConfiguredError
    if len(presented) != 1:
        raise InvalidProgrammaticApiKeyError
    value = presented[0]
    if legacy_key is not None and hmac.compare_digest(value.encode(), legacy_key.encode()):
        return _LEGACY_IDENTITY
    identity = registry.by_fingerprint.get(_fingerprint(value)) if registry is not None else None
    if identity is None:
        raise InvalidProgrammaticApiKeyError
    return identity


def _signature(key: bytes, message: str) -> str:
    return hmac.new(key, message.encode(), hashlib.sha256).hexdigest()


def _legacy_signing_key() -> bytes:
    key = get_programmatic_api_key()
    if key is None:
        raise InvalidProgrammaticApiKeyError
    return key.encode()


def _artifact_signature(identity: ProgrammaticIdentity, path: str, expires: int) -> str:
    if identity == _LEGACY_IDENTITY:
        return _signature(_legacy_signing_key(), f"{path}\n{expires}")
    registry = _registry()
    if registry is None or registry.by_key_id.get(identity.key_id) != identity:
        raise InvalidProgrammaticApiKeyError
    message = f"artifact-v1\n{identity.key_id}\n{identity.organization_id}\n{path}\n{expires}"
    return _signature(registry.signing_key, message)


def signed_artifact_query(identity: ProgrammaticIdentity, path: str) -> dict[str, str]:
    expires = int(time.time()) + _ARTIFACT_TTL_SECONDS
    query = {"expires": str(expires), "signature": _artifact_signature(identity, path, expires)}
    if identity != _LEGACY_IDENTITY:
        query["key_id"] = identity.key_id
    return query


def _artifact_identity(query: QueryParams) -> ProgrammaticIdentity:
    if set(query) == {"expires", "signature"} and len(query.multi_items()) == 2:
        return _LEGACY_IDENTITY
    if set(query) != {"expires", "signature", "key_id"} or len(query.multi_items()) != 3:
        raise InvalidProgrammaticApiKeyError
    registry = _registry()
    identity = registry.by_key_id.get(query["key_id"]) if registry is not None else None
    if identity is None:
        raise InvalidProgrammaticApiKeyError
    return identity


def authenticate_artifact(path: str, query: QueryParams) -> ProgrammaticIdentity:
    registry = _registry()
    if get_programmatic_api_key() is None and (registry is None or not registry.by_key_id):
        raise ProgrammaticApiNotConfiguredError
    identity = _artifact_identity(query)
    try:
        expires = int(query["expires"])
    except ValueError:
        raise InvalidProgrammaticApiKeyError from None
    remaining = expires - int(time.time())
    if remaining < 0 or (identity != _LEGACY_IDENTITY and remaining > _ARTIFACT_TTL_SECONDS):
        raise InvalidProgrammaticApiKeyError
    signature = query["signature"]
    expected = _artifact_signature(identity, path, expires)
    if not _DIGEST.fullmatch(signature) or not hmac.compare_digest(signature, expected):
        raise InvalidProgrammaticApiKeyError
    return identity
