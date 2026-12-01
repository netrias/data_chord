#!/usr/bin/env python3
"""Approve a BDF staging image for deployment using its exact ECR digest."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

_MAX_SCAN_AGE_SECONDS = 24 * 60 * 60
_WAIT_SECONDS = 5 * 60
_POLL_SECONDS = 5


class ScanError(ValueError):
    """The candidate has no usable, passing scan."""


class UnfinishedScan(Enum):
    PENDING = "pending"
    MISSING = "missing"


@dataclass(frozen=True)
class CompletedScan:
    completed_at: float
    critical: int
    high: int


def _aws(arguments: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["aws", "ecr", *arguments, "--no-cli-pager"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def _output(result: subprocess.CompletedProcess[str]) -> str:
    if result.returncode:
        raise ScanError(result.stderr.strip() or "ECR command failed")
    return result.stdout.strip()


def _digest(repository: str, tag: str) -> str:
    result = _aws(
        [
            "describe-images",
            "--repository-name",
            repository,
            "--image-ids",
            f"imageTag={tag}",
            "--query",
            "imageDetails[0].imageDigest",
            "--output",
            "text",
        ]
    )
    if result.returncode and any(
        error in result.stderr for error in ("(ImageNotFoundException)", "(RepositoryNotFoundException)")
    ):
        return ""
    digest = _output(result)
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ScanError(f"ECR returned no valid digest for {repository}:{tag}")
    return digest


def _completed_at(value: object) -> float:
    if not isinstance(value, str):
        raise ScanError("ECR did not provide the scan completion time")
    completed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if completed.tzinfo is None or completed.timestamp() > time.time():
        raise ScanError("ECR returned an invalid scan completion time")
    return completed.timestamp()


def _count(values: dict[str, object], severity: str) -> int:
    count = values.get(severity, 0)
    if type(count) is not int or count < 0:
        raise ScanError(f"ECR returned an invalid {severity} count")
    return count


def _scan_facts(document: dict[str, object], digest: str) -> CompletedScan | UnfinishedScan:
    image = document.get("imageId")
    status = document.get("imageScanStatus")
    if not isinstance(image, dict) or image.get("imageDigest") != digest or not isinstance(status, dict):
        raise ScanError("ECR did not return a scan for the requested digest")
    state = status.get("status")
    if state in ("PENDING", "IN_PROGRESS"):
        return UnfinishedScan.PENDING
    if state != "COMPLETE":
        raise ScanError(f"ECR scan status is {state}")
    findings = document.get("imageScanFindings")
    if not isinstance(findings, dict) or not isinstance(counts := findings.get("findingSeverityCounts"), dict):
        raise ScanError("ECR did not provide a completed scan with severity counts")
    return CompletedScan(
        _completed_at(findings.get("imageScanCompletedAt")),
        _count(counts, "CRITICAL"),
        _count(counts, "HIGH"),
    )


def _describe_scan(repository: str, digest: str) -> CompletedScan | UnfinishedScan:
    result = _aws(
        [
            "describe-image-scan-findings",
            "--repository-name",
            repository,
            "--image-id",
            f"imageDigest={digest}",
            "--no-paginate",
            "--output",
            "json",
        ]
    )
    if result.returncode and "(ScanNotFoundException)" in result.stderr:
        return UnfinishedScan.MISSING
    document = json.loads(_output(result))
    if not isinstance(document, dict):
        raise ScanError("ECR returned invalid scan data")
    return _scan_facts(document, digest)


def _start_scan(repository: str, digest: str) -> None:
    result = _aws(
        [
            "start-image-scan",
            "--repository-name",
            repository,
            "--image-id",
            f"imageDigest={digest}",
            "--output",
            "json",
        ]
    )
    if result.returncode and "(LimitExceededException)" in result.stderr:
        # Scan-on-push or another operator may have started the same scan.
        scan = _describe_scan(repository, digest)
        if scan is UnfinishedScan.PENDING or _fresh(scan):
            return
    _output(result)


def _fresh(scan: CompletedScan | UnfinishedScan) -> bool:
    return isinstance(scan, CompletedScan) and time.time() - scan.completed_at < _MAX_SCAN_AGE_SECONDS


def _passing_scan(repository: str, digest: str) -> CompletedScan:
    scan = _describe_scan(repository, digest)
    if not _fresh(scan) and scan is not UnfinishedScan.PENDING:
        _start_scan(repository, digest)
    deadline = time.monotonic() + _WAIT_SECONDS
    while not _fresh(scan) and time.monotonic() < deadline:
        time.sleep(_POLL_SECONDS)
        scan = _describe_scan(repository, digest)
    if not isinstance(scan, CompletedScan) or not _fresh(scan):
        raise ScanError("No fresh, complete image scan within five minutes")
    if scan.critical:
        raise ScanError(f"{scan.critical} critical finding(s) in the image")
    return scan


def main(repository: str, tag: str, resolve_only: bool = False) -> int:
    try:
        digest = _digest(repository, tag)
        if resolve_only:
            print(digest)
            return 0
        if not digest:
            raise ScanError("ECR did not find the candidate image")
        scan = _passing_scan(repository, digest)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"BDF staging image {repository}:{tag} blocked: {exc}", file=sys.stderr)
        return 1
    print(f"ECR passed {digest}: {scan.critical} critical, {scan.high} high.", file=sys.stderr)
    print(digest)
    return 0


if __name__ == "__main__":
    arguments = sys.argv[1:]
    if len(arguments) == 2:
        raise SystemExit(main(arguments[0], arguments[1]))
    if len(arguments) == 3 and arguments[2] == "--resolve-only":
        raise SystemExit(main(arguments[0], arguments[1], resolve_only=True))
    raise SystemExit("Pass the ECR repository and Git commit tag, optionally followed by --resolve-only.")
