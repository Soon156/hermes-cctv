"""Optional date, time and name on the picture."""
from __future__ import annotations

import time

import cv2
import numpy as np


def watermark(frame: np.ndarray, text: str = "", moment: float | None = None) -> np.ndarray:
    """A stamped copy; the original stays clean for detection."""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(moment))
    line = f"{text}  {stamp}" if text else stamp
    scale = max(0.4, frame.shape[0] / 900)
    thick = max(1, round(scale * 2))
    out = frame.copy()
    at = (round(12 * scale), frame.shape[0] - round(16 * scale))
    for colour, width in (((0, 0, 0), thick + 2), ((255, 255, 255), thick)):
        cv2.putText(out, line, at, cv2.FONT_HERSHEY_SIMPLEX, scale, colour, width, cv2.LINE_AA)
    return out
