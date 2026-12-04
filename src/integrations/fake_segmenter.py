"""Deterministic segmenter for demo, end-to-end, and portable runs."""

from __future__ import annotations

import re
from typing import Final

from src.domain.segmentation import SegmentationResult, SegmentationSpec, SegmentLetter

# Parentheses split "IIIA (AJCC 8)" into "IIIA" and "AJCC 8".
_SEPARATORS: Final = re.compile(r"\s*[,;/|()]\s*")


class FakeSegmenter:
    """Split values without a model so the workflow can run offline.

    A value equal to a curator example takes that example's parts. Any other
    value splits on common separators, and the pieces fill the parts in order.
    Parts without a piece are missing. Pieces past the last part are dropped.
    """

    async def segment(self, spec: SegmentationSpec, distinct_values: tuple[str, ...]) -> SegmentationResult:
        examples = {example.source_value: example.parts for example in spec.examples}
        return SegmentationResult({
            value: examples[value] if value in examples else _split(value, spec)
            for value in distinct_values
        })


def _split(value: str, spec: SegmentationSpec) -> dict[SegmentLetter, str]:
    pieces = [piece for piece in _SEPARATORS.split(value) if piece]
    return {part.letter: piece for part, piece in zip(spec.parts, pieces, strict=False)}


__all__ = ["FakeSegmenter"]
