"""Find people in a frame on this computer (YOLOX or NanoDet through OpenCV)."""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from .models import DEFAULT_MODELS_DIR, NANODET_FILE, YOLOX_FILE, ModelError, missing_models

Box = tuple[int, int, int, int]  # x, y, w, h
_PERSON = 0  # COCO class


def _grid(size: int, stride: int) -> np.ndarray:
    steps = np.arange(size // stride)
    x, y = np.meshgrid(steps, steps)
    return np.stack((x, y), 2).reshape(-1, 2).astype(np.float32)


class PersonDetector:
    """Not thread-safe."""

    def __init__(self, model: str = "yolox", confidence: float = 0.4,
                 models_dir: Path = DEFAULT_MODELS_DIR) -> None:
        if missing_models(model, models_dir):
            raise ModelError(f"The {model} person model is not downloaded.")
        self.confidence = confidence
        self._yolox = model == "yolox"
        self._size = 640 if self._yolox else 416
        strides = (8, 16, 32) if self._yolox else (8, 16, 32, 64)
        self._cells = [(s, _grid(self._size, s)) for s in strides]
        try:
            self._net = cv2.dnn.readNet(str(models_dir / (YOLOX_FILE if self._yolox else NANODET_FILE)))
        except cv2.error as e:
            raise ModelError(f"Could not load the {model} person model: {e}") from e

    def people(self, image: np.ndarray) -> list[Box]:
        height, width = image.shape[:2]
        scale = min(self._size / height, self._size / width)
        small = cv2.resize(image, (max(1, int(width * scale)), max(1, int(height * scale))))
        canvas = np.full((self._size, self._size, 3), 114, np.float32)
        canvas[:small.shape[0], :small.shape[1]] = small
        corners, scores = self._run_yolox(canvas) if self._yolox else self._run_nanodet(canvas)

        keep = scores >= self.confidence
        corners, scores = corners[keep] / scale, scores[keep]
        corners[:, 0::2] = corners[:, 0::2].clip(0, width)
        corners[:, 1::2] = corners[:, 1::2].clip(0, height)
        boxes = np.column_stack((corners[:, :2], corners[:, 2:] - corners[:, :2]))
        chosen = cv2.dnn.NMSBoxes(boxes.tolist(), scores.tolist(), self.confidence, 0.5)
        return [tuple(int(v) for v in boxes[i]) for i in np.asarray(chosen, int).reshape(-1)]

    def _run_yolox(self, canvas: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        # The published model takes RGB in the 0-255 range.
        self._net.setInput(cv2.dnn.blobFromImage(canvas, swapRB=True))
        rows = self._net.forward().reshape(-1, 85)
        cells = np.concatenate([g for _, g in self._cells])
        stride = np.concatenate([np.full((len(g), 1), s, np.float32) for s, g in self._cells])
        centre = (rows[:, :2] + cells) * stride
        half = np.exp(rows[:, 2:4]) * stride / 2
        return np.column_stack((centre - half, centre + half)), rows[:, 4] * rows[:, 5 + _PERSON]

    def _run_nanodet(self, canvas: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        mean, std = (103.53, 116.28, 123.675), (57.375, 57.12, 58.395)
        self._net.setInput(cv2.dnn.blobFromImage(((canvas - mean) / std).astype(np.float32)))
        outputs = self._net.forward(self._net.getUnconnectedOutLayersNames())
        # OpenCV 4 and 5 return these in a different order, so go by shape: 80 class
        # scores or 32 box values per cell, and the finest grid has the most cells.
        outputs = sorted(outputs, key=lambda o: -o.shape[-2])
        class_scores = [o for o in outputs if o.shape[-1] == 80]
        spreads = [o for o in outputs if o.shape[-1] == 32]
        corners, scores = [], []
        for (stride, cells), classes, spread in zip(self._cells, class_scores, spreads):
            centre = cells * stride + 0.5 * (stride - 1)
            # Each side is a distribution over 0..7 strides from the centre.
            weights = np.exp(spread.reshape(-1, 8))
            mean_side = (weights * np.arange(8)).sum(1) / weights.sum(1)
            sides = mean_side.reshape(-1, 4) * stride
            corners.append(np.column_stack((centre - sides[:, :2], centre + sides[:, 2:])))
            scores.append(classes.reshape(-1, 80)[:, _PERSON])
        return np.concatenate(corners), np.concatenate(scores)
