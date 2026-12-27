"""The person detector must work with every supported OpenCV version."""
from __future__ import annotations

import numpy as np
import pytest

from hermes_cctv.persons import PersonDetector, _grid


class FakeNet:
    """One person in the middle of the coarsest grid."""

    def __init__(self, grouped: bool) -> None:
        classes = [np.zeros((1, n, 80), np.float32) for n in (2704, 676, 169)]
        spreads = [np.zeros((1, n, 32), np.float32) for n in (2704, 676, 169)]
        classes[2][0, 84, 0] = 0.9
        pairs = [o for pair in zip(classes, spreads) for o in pair]
        self._outputs = classes + spreads if grouped else pairs

    def setInput(self, blob: np.ndarray) -> None: ...
    def getUnconnectedOutLayersNames(self) -> list[str]: return []
    def forward(self, names: list[str]) -> list[np.ndarray]: return self._outputs


@pytest.mark.parametrize("grouped", [False, True])   # OpenCV 4, OpenCV 5
def test_nanodet_output_order_does_not_matter(grouped: bool) -> None:
    detector = PersonDetector.__new__(PersonDetector)
    detector.confidence, detector._yolox, detector._size = 0.4, False, 416
    detector._cells = [(s, _grid(416, s)) for s in (8, 16, 32, 64)]
    detector._net = FakeNet(grouped)
    (x, y, w, h), = detector.people(np.zeros((416, 416, 3), np.uint8))
    assert abs(x + w / 2 - 208) < 2 and abs(y + h / 2 - 208) < 2 and w == h
