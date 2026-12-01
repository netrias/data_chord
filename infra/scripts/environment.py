#!/usr/bin/env python3
"""Validate one checked-in DataChord deployment environment."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Union, cast
from urllib.parse import urlsplit

_FIELDS = {
    "account_id",
    "application_repository_url",
    "application_role_boundary_arn",
    "application_role_path",
    "deployer_role_arn",
    "domain_name",
    "github_app_secret_name",
    "hosted_zone_name",
    "programmatic_api_key_secret_name",
    "region",
    "state_bucket_name",
}
_OPTIONAL_FIELDS = {
    "local_developer_role_arn",
    "existing_network",
    "reference_catalog",
    "programmatic_api_key_registry_secret_name",
}
_HANDOFF_FIELDS = {
    "account_id",
    "application_role_boundary_arn",
    "application_role_path",
    "assume_role_policy_statement",
    "deployer_boundary_arn",
    "deployer_role_arn",
    "partition",
    "protected_state_bucket_name",
    "region",
    "schema_version",
    "state_bucket_name",
    "state_key_prefix",
    "target",
}
_SLUG = re.compile(r"^[a-z][a-z0-9-]*$")
_ACCOUNT = re.compile(r"^[0-9]{12}$")
_REGION = re.compile(r"^[a-z]{2}(?:-[a-z]+)+-[0-9]$")
_BUCKET = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_FOUNDATION_ROLE_NAME = re.compile(r"^[a-z][a-z0-9-]*-deployer$")
_STAGES = {"dev", "qa", "staging", "prod"}


class EnvironmentError(ValueError):
    """The deployment environment is missing, unsafe, or malformed."""


class DeploymentRoot(str, Enum):
    FULL = "full"
    CUSTOMER_PLATFORM = "customer-platform"


@dataclass(frozen=True)
class ExistingNetwork:
    """Existing network resources retained when adopting a hosted deployment."""

    vpc_id: str
    public_subnet_ids: tuple[str, ...]
    load_balancer_name: str
    load_balancer_logs_bucket: str
    secretsmanager_endpoint_id: str
    additional_secretsmanager_client_security_group_ids: tuple[str, ...]

    def document(self) -> dict[str, object]:
        return {
            "vpc_id": self.vpc_id,
            "public_subnet_ids": list(self.public_subnet_ids),
            "load_balancer_name": self.load_balancer_name,
            "load_balancer_logs_bucket": self.load_balancer_logs_bucket,
            "secretsmanager_endpoint_id": self.secretsmanager_endpoint_id,
            "additional_secretsmanager_client_security_group_ids": list(
                self.additional_secretsmanager_client_security_group_ids
            ),
        }


@dataclass(frozen=True)
class Environment:
    account_id: str
    region: str
    state_bucket_name: str
    deployer_role_arn: str
    application_role_boundary_arn: str
    application_role_path: str
    domain_name: str
    hosted_zone_name: str
    application_repository_url: str
    github_app_secret_name: str
    programmatic_api_key_secret_name: str
    target: str
    stage: str
    # A private-infrastructure role that may assume the task role for local staging use.
    local_developer_role_arn: str | None = None
    existing_network: ExistingNetwork | None = None
    reference_catalog: str = "legacy"
    programmatic_api_key_registry_secret_name: str | None = None

    @property
    def partition(self) -> str:
        return "aws-us-gov" if self.region.startswith("us-gov-") else "aws"

    @property
    def state_key(self) -> str:
        return f"datachord/{self.target}/{self.stage}/tofu.tfstate"

    @property
    def domain_label(self) -> str:
        return self.domain_name[: -len(f".{self.hosted_zone_name}")]

    @property
    def deployer_role_name(self) -> str:
        return self.deployer_role_arn.rsplit("/", maxsplit=1)[-1]

    @property
    def foundation_name_prefix(self) -> str:
        return self.deployer_role_name.removesuffix("-deployer")

    @property
    def deployer_boundary_arn(self) -> str:
        return f"arn:{self.partition}:iam::{self.account_id}:policy/{self.foundation_name_prefix}-deployer-boundary"

    def tofu_variables(self) -> dict[str, object]:
        variables: dict[str, object] = {
            "application_repository_url": self.application_repository_url,
            "application_role_boundary_arn": self.application_role_boundary_arn,
            "application_role_path": self.application_role_path,
            "aws_region": self.region,
            "deployment_target": self.target,
            "domain_label": self.domain_label,
            "environment": self.stage,
            "expected_account_id": self.account_id,
            "github_app_secret_name": self.github_app_secret_name,
            "hosted_zone_name": self.hosted_zone_name,
            "local_developer_role_arn": self.local_developer_role_arn,
            "programmatic_api_key_secret_name": self.programmatic_api_key_secret_name,
            "reference_catalog": self.reference_catalog,
        }
        if self.existing_network is not None:
            variables["existing_network"] = self.existing_network.document()
        if self.programmatic_api_key_registry_secret_name is not None:
            variables["programmatic_api_key_registry_secret_name"] = self.programmatic_api_key_registry_secret_name
        return variables


@dataclass(frozen=True)
class CustomerPlatformEnvironment:
    account_id: str
    partition: str
    region: str
    state_bucket_name: str
    deployer_role_arn: str
    deployer_boundary_arn: str
    target: str
    stage: str

    @property
    def state_key(self) -> str:
        return f"datachord/{self.target}/{self.stage}/customer-platform/tofu.tfstate"

    @property
    def deployer_role_name(self) -> str:
        return self.deployer_role_arn.rsplit("/", maxsplit=1)[-1]

    def tofu_variables(self) -> dict[str, object]:
        return {
            "aws_region": self.region,
            "deployment_target": self.target,
            "environment": self.stage,
            "expected_account_id": self.account_id,
        }


# Deployment scripts also run with the macOS system Python 3.9.
SelectedEnvironment = Union[Environment, CustomerPlatformEnvironment]  # noqa: UP007


def load_environment(path: Path, target: str, stage: str) -> Environment:
    _validate_selection(target, stage)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise EnvironmentError(f"environment does not exist: {path}") from exc
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EnvironmentError(f"environment is unreadable: {path}") from exc
    if not isinstance(raw, dict):
        raise EnvironmentError("environment must contain one JSON object")
    document = {str(key): value for key, value in raw.items()}
    _require_exact_fields(document, _FIELDS | (set(document) & _OPTIONAL_FIELDS), "environment")
    environment = Environment(
        account_id=_string(document, "account_id"),
        region=_string(document, "region"),
        state_bucket_name=_string(document, "state_bucket_name"),
        deployer_role_arn=_string(document, "deployer_role_arn"),
        application_role_boundary_arn=_string(document, "application_role_boundary_arn"),
        application_role_path=_string(document, "application_role_path"),
        domain_name=_string(document, "domain_name"),
        hosted_zone_name=_string(document, "hosted_zone_name").removesuffix("."),
        application_repository_url=_string(document, "application_repository_url"),
        github_app_secret_name=_string(document, "github_app_secret_name"),
        programmatic_api_key_secret_name=_string(
            document,
            "programmatic_api_key_secret_name",
        ),
        target=target,
        stage=stage,
        local_developer_role_arn=(
            _string(document, "local_developer_role_arn") if "local_developer_role_arn" in document else None
        ),
        existing_network=_existing_network(document),
        reference_catalog=_string(document, "reference_catalog") if "reference_catalog" in document else "legacy",
        programmatic_api_key_registry_secret_name=_optional_string(
            document, "programmatic_api_key_registry_secret_name"
        ),
    )
    _validate(environment)
    if environment.reference_catalog not in {"legacy", "prepare_flat", "flat"}:
        raise EnvironmentError("reference_catalog must be legacy, prepare_flat, or flat")
    return environment


def _load_document(path: Path, label: str) -> dict[str, object]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise EnvironmentError(f"{label} does not exist: {path}") from exc
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EnvironmentError(f"{label} is unreadable: {path}") from exc
    if not isinstance(raw, dict):
        raise EnvironmentError(f"{label} must contain one JSON object")
    return {str(key): value for key, value in raw.items()}


def load_customer_platform_environment(path: Path, target: str, stage: str) -> CustomerPlatformEnvironment:
    _validate_selection(target, stage)
    document = _load_document(path, "handoff")
    _require_exact_fields(document, _HANDOFF_FIELDS, "handoff")
    if document.get("schema_version") != 2:
        raise EnvironmentError("handoff schema_version must be 2")
    handoff_target = _string(document, "target")
    if handoff_target != target:
        raise EnvironmentError(f"handoff target must be {target}")
    environment = CustomerPlatformEnvironment(
        account_id=_string(document, "account_id"),
        partition=_string(document, "partition"),
        region=_string(document, "region"),
        state_bucket_name=_string(document, "state_bucket_name"),
        deployer_role_arn=_string(document, "deployer_role_arn"),
        deployer_boundary_arn=_string(document, "deployer_boundary_arn"),
        target=target,
        stage=stage,
    )
    _validate_customer_platform(environment, _string(document, "state_key_prefix"))
    return environment


def load_selected_environment(
    path: Path, target: str, stage: str, deployment_root: DeploymentRoot
) -> SelectedEnvironment:
    if deployment_root is DeploymentRoot.FULL:
        return load_environment(path, target, stage)
    return load_customer_platform_environment(path, target, stage)


def canonical_digest(environment: SelectedEnvironment) -> str:
    document: dict[str, object] = {
        "account_id": environment.account_id,
        "deployer_role_arn": environment.deployer_role_arn,
        "partition": environment.partition,
        "region": environment.region,
        "stage": environment.stage,
        "state_bucket_name": environment.state_bucket_name,
        "state_key": environment.state_key,
        "target": environment.target,
    }
    if isinstance(environment, Environment):
        document.update(
            {
                "application_repository_url": environment.application_repository_url,
                "application_role_boundary_arn": environment.application_role_boundary_arn,
                "application_role_path": environment.application_role_path,
                "domain_name": environment.domain_name,
                "github_app_secret_name": environment.github_app_secret_name,
                "hosted_zone_name": environment.hosted_zone_name,
                "local_developer_role_arn": environment.local_developer_role_arn,
                "reference_catalog": environment.reference_catalog,
                "programmatic_api_key_secret_name": (environment.programmatic_api_key_secret_name),
                "programmatic_api_key_registry_secret_name": environment.programmatic_api_key_registry_secret_name,
            }
        )
        if environment.existing_network is not None:
            document["existing_network"] = environment.existing_network.document()
    else:
        document["deployer_boundary_arn"] = environment.deployer_boundary_arn
    encoded = json.dumps(document, separators=(",", ":"), sort_keys=True).encode()
    return hashlib.sha256(encoded).hexdigest()


def _network_ids(document: dict[str, object], key: str, prefix: str) -> tuple[str, ...]:
    values = document.get(key)
    if not isinstance(values, list) or not all(
        isinstance(value, str) and re.fullmatch(rf"{prefix}-[0-9a-f]{{8,17}}", value) for value in values
    ):
        raise EnvironmentError(f"existing_network.{key} must contain valid AWS resource IDs")
    if len(set(values)) != len(values):
        raise EnvironmentError(f"existing_network.{key} contains duplicate IDs")
    return tuple(sorted(cast(str, value) for value in values))


def _existing_network(document: dict[str, object]) -> ExistingNetwork | None:
    if "existing_network" not in document:
        return None
    raw = document["existing_network"]
    if not isinstance(raw, dict):
        raise EnvironmentError("existing_network must be an object")
    fields = {
        "vpc_id",
        "public_subnet_ids",
        "load_balancer_name",
        "load_balancer_logs_bucket",
        "secretsmanager_endpoint_id",
        "additional_secretsmanager_client_security_group_ids",
    }
    _require_exact_fields(raw, fields, "existing_network")
    vpc_id = _string(raw, "vpc_id")
    endpoint_id = _string(raw, "secretsmanager_endpoint_id")
    if not re.fullmatch(r"vpc-[0-9a-f]{8,17}", vpc_id):
        raise EnvironmentError("existing_network.vpc_id is invalid")
    if not re.fullmatch(r"vpce-[0-9a-f]{8,17}", endpoint_id):
        raise EnvironmentError("existing_network.secretsmanager_endpoint_id is invalid")
    subnets = _network_ids(raw, "public_subnet_ids", "subnet")
    if len(subnets) < 2:
        raise EnvironmentError("existing_network needs at least two public subnets")
    name = _string(raw, "load_balancer_name")
    bucket = _string(raw, "load_balancer_logs_bucket")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,31}", name):
        raise EnvironmentError("existing_network.load_balancer_name is invalid")
    if not _BUCKET.fullmatch(bucket):
        raise EnvironmentError("existing_network.load_balancer_logs_bucket is invalid")
    return ExistingNetwork(
        vpc_id=vpc_id,
        public_subnet_ids=subnets,
        load_balancer_name=name,
        load_balancer_logs_bucket=bucket,
        secretsmanager_endpoint_id=endpoint_id,
        additional_secretsmanager_client_security_group_ids=_network_ids(
            raw, "additional_secretsmanager_client_security_group_ids", "sg"
        ),
    )


def _validate_selection(target: str, stage: str) -> None:
    if not _SLUG.fullmatch(target):
        raise EnvironmentError("target must be a lowercase slug")
    if stage not in _STAGES:
        raise EnvironmentError("stage must be dev, qa, staging, or prod")


def _validate(environment: Environment) -> None:
    if not _ACCOUNT.fullmatch(environment.account_id):
        raise EnvironmentError("account_id must be a 12-digit AWS account id")
    if not _REGION.fullmatch(environment.region):
        raise EnvironmentError("region is invalid")
    if environment.partition == "aws-us-gov":
        raise EnvironmentError(
            "this branch does not support GovCloud because its ALB Cognito authentication is unavailable"
        )
    if not _BUCKET.fullmatch(environment.state_bucket_name):
        raise EnvironmentError("state_bucket_name is invalid")
    _validate_foundation_names(environment)
    _validate_local_developer_role(environment)
    suffix = f".{environment.hosted_zone_name}"
    if not environment.hosted_zone_name or not environment.domain_name.endswith(suffix):
        raise EnvironmentError("domain_name must be inside hosted_zone_name")
    if "." in environment.domain_label or not _SLUG.fullmatch(environment.domain_label):
        raise EnvironmentError("domain_name must add one lowercase DNS label")
    _validate_repository_url(environment.application_repository_url)


def _validate_customer_platform(environment: CustomerPlatformEnvironment, state_key_prefix: str) -> None:
    if not _ACCOUNT.fullmatch(environment.account_id):
        raise EnvironmentError("account_id must be a 12-digit AWS account id")
    if not _REGION.fullmatch(environment.region):
        raise EnvironmentError("region is invalid")
    expected_partition = "aws-us-gov" if environment.region.startswith("us-gov-") else "aws"
    if environment.partition != expected_partition:
        raise EnvironmentError(f"handoff partition must be {expected_partition}")
    if not _BUCKET.fullmatch(environment.state_bucket_name):
        raise EnvironmentError("state_bucket_name is invalid")
    role_prefix = f"arn:{environment.partition}:iam::{environment.account_id}:role/foundation/"
    if not environment.deployer_role_arn.startswith(role_prefix):
        raise EnvironmentError("deployer role must use the /foundation/ path")
    if not _FOUNDATION_ROLE_NAME.fullmatch(environment.deployer_role_name):
        raise EnvironmentError("deployer role name must end with -deployer")
    expected_boundary = (
        f"arn:{environment.partition}:iam::{environment.account_id}:policy/"
        f"{environment.deployer_role_name.removesuffix('-deployer')}-deployer-boundary"
    )
    if environment.deployer_boundary_arn != expected_boundary:
        raise EnvironmentError(f"deployer_boundary_arn must be {expected_boundary}")
    if state_key_prefix != f"datachord/{environment.target}/":
        raise EnvironmentError(f"handoff state_key_prefix must be datachord/{environment.target}/")


def _validate_foundation_names(environment: Environment) -> None:
    role_prefix = f"arn:{environment.partition}:iam::{environment.account_id}:role/foundation/"
    if not environment.deployer_role_arn.startswith(role_prefix):
        raise EnvironmentError("deployer role must use the /foundation/ path")
    if not _FOUNDATION_ROLE_NAME.fullmatch(environment.deployer_role_name):
        raise EnvironmentError("deployer role name must end with -deployer")
    expected_boundary = (
        f"arn:{environment.partition}:iam::{environment.account_id}:"
        f"policy/{environment.foundation_name_prefix}-application-role-boundary"
    )
    if environment.application_role_boundary_arn != expected_boundary:
        raise EnvironmentError(f"application_role_boundary_arn must be {expected_boundary}")
    if environment.application_role_path != "/application/":
        raise EnvironmentError("application_role_path must be /application/")


def _validate_local_developer_role(environment: Environment) -> None:
    role_arn = environment.local_developer_role_arn
    if role_arn is None:
        return
    if environment.stage != "staging":
        raise EnvironmentError("local_developer_role_arn is only supported in staging")
    role_pattern = (
        rf"arn:{environment.partition}:iam::{environment.account_id}:"
        r"role/(?:[A-Za-z0-9_+=,.@-]+/)*[A-Za-z0-9_+=,.@-]{1,64}"
    )
    if not re.fullmatch(role_pattern, role_arn):
        raise EnvironmentError("local_developer_role_arn must be an IAM role ARN in account_id")


def _validate_repository_url(value: str) -> None:
    parsed = urlsplit(value)
    if parsed.username is not None or parsed.password is not None:
        raise EnvironmentError("application_repository_url must not contain credentials")
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or not parsed.path.endswith(".git")
        or parsed.query
        or parsed.fragment
    ):
        raise EnvironmentError("application_repository_url must be a credential-free HTTPS Git URL ending in .git")


def _require_exact_fields(document: dict[str, object], expected: set[str], label: str) -> None:
    extra = sorted(set(document) - expected)
    missing = sorted(expected - set(document))
    if not extra and not missing:
        return
    messages: list[str] = []
    if extra:
        messages.append(f"unsupported {label} fields: {', '.join(extra)}")
    if missing:
        messages.append(f"missing {label} fields: {', '.join(missing)}")
    raise EnvironmentError("; ".join(messages))


def _string(document: dict[str, object], key: str) -> str:
    value = document.get(key)
    if not isinstance(value, str) or not value:
        raise EnvironmentError(f"{key} must be a non-empty string")
    return value


def _optional_string(document: dict[str, object], key: str) -> str | None:
    return _string(document, key) if key in document else None


def _field(environment: SelectedEnvironment, key: str) -> str:
    values = {
        "account_id": environment.account_id,
        "deployer_role_arn": environment.deployer_role_arn,
        "deployer_role_name": environment.deployer_role_name,
        "partition": environment.partition,
        "region": environment.region,
        "stage": environment.stage,
        "state_bucket_name": environment.state_bucket_name,
        "state_key": environment.state_key,
        "target": environment.target,
    }
    if isinstance(environment, Environment):
        values.update(
            {
                "application_repository_url": environment.application_repository_url,
                "application_role_boundary_arn": environment.application_role_boundary_arn,
                "application_role_path": environment.application_role_path,
                "deployer_boundary_arn": environment.deployer_boundary_arn,
                "domain_label": environment.domain_label,
                "domain_name": environment.domain_name,
                "github_app_secret_name": environment.github_app_secret_name,
                "hosted_zone_name": environment.hosted_zone_name,
                "programmatic_api_key_secret_name": (environment.programmatic_api_key_secret_name),
                "reference_catalog": environment.reference_catalog,
            }
        )
    else:
        values["deployer_boundary_arn"] = environment.deployer_boundary_arn
    try:
        return values[key]
    except KeyError as exc:
        raise EnvironmentError(f"unknown environment field: {key}") from exc


def _main(arguments: list[str]) -> int:
    try:
        if len(arguments) < 4:
            raise EnvironmentError("usage: environment.py validate|get|digest|tofu-vars FILE TARGET STAGE [VALUE]")
        action, path, target, stage = arguments[:4]
        values = arguments[4:]
        deployment_root = DeploymentRoot.FULL
        if values and values[-1] in {root.value for root in DeploymentRoot}:
            deployment_root = DeploymentRoot(values.pop())
        environment = load_selected_environment(Path(path), target, stage, deployment_root)
        if action == "validate" and not values:
            return 0
        if action == "get" and len(values) == 1:
            print(_field(environment, values[0]))
            return 0
        if action == "digest" and not values:
            print(canonical_digest(environment))
            return 0
        if action == "tofu-vars" and not values:
            print(json.dumps(environment.tofu_variables(), sort_keys=True))
            return 0
        raise EnvironmentError("usage: environment.py validate|get|digest|tofu-vars FILE TARGET STAGE [VALUE]")
    except EnvironmentError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
