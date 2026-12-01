from __future__ import annotations

import time
from unittest.mock import Mock

import pytest

from infra.scripts import check_ecr_image
from infra.scripts.check_ecr_image import CompletedScan, ScanError, UnfinishedScan

_REPOSITORY = "data-chord-staging"
_DIGEST = "sha256:" + "a" * 64


@pytest.mark.parametrize(
    "prior",
    [CompletedScan(1, critical=0, high=0), UnfinishedScan.MISSING],
    ids=["stale", "missing"],
)
def test_stale_or_missing_scan_is_replaced_before_reuse(
    monkeypatch: pytest.MonkeyPatch, prior: CompletedScan | UnfinishedScan
) -> None:
    # Given the commit resolves to an image with a stale scan or no scan at all.
    fresh = CompletedScan(time.time(), critical=0, high=7)
    read_scan = Mock(side_effect=[prior, fresh])
    start_scan = Mock()
    monkeypatch.setattr(check_ecr_image, "_describe_scan", read_scan)
    monkeypatch.setattr(check_ecr_image, "_start_scan", start_scan)
    monkeypatch.setattr(check_ecr_image.time, "sleep", Mock())

    # When the release check prepares the exact existing image for deployment.
    report = check_ecr_image._passing_scan(_REPOSITORY, _DIGEST)

    # Then it starts a scan for that digest and waits for the fresh result even with high findings.
    start_scan.assert_called_once_with(_REPOSITORY, _DIGEST)
    assert read_scan.call_count == 2
    assert report == fresh


def test_a_scan_that_stays_pending_blocks_deployment(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given ECR is already scanning and cannot complete within the wait limit.
    start_scan = Mock()
    monkeypatch.setattr(check_ecr_image, "_describe_scan", Mock(return_value=UnfinishedScan.PENDING))
    monkeypatch.setattr(check_ecr_image, "_start_scan", start_scan)
    monkeypatch.setattr(check_ecr_image, "_WAIT_SECONDS", 0)

    # When the release check cannot obtain a completed report.
    with pytest.raises(ScanError, match="No fresh, complete image scan"):
        check_ecr_image._passing_scan(_REPOSITORY, _DIGEST)

    # Then it refuses the image and does not start a duplicate scan.
    start_scan.assert_not_called()


def test_scan_for_a_different_digest_is_rejected() -> None:
    # Given ECR reports a completed scan for an image other than the deployment candidate.
    response: dict[str, object] = {
        "imageId": {"imageDigest": "sha256:" + "b" * 64},
        "imageScanStatus": {"status": "COMPLETE"},
    }

    # When the release check reads the scan identity.
    with pytest.raises(ScanError) as error:
        check_ecr_image._scan_facts(response, _DIGEST)

    # Then it rejects the report as evidence for this image.
    assert str(error.value) == "ECR did not return a scan for the requested digest"
