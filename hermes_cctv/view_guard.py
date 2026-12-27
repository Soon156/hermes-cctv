"""Notice when the camera is covered or pointed somewhere else."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import cv2
import numpy as np

SIZE = (160, 90)
GRID = (8, 5)                 # columns, rows
SAMPLE_SECONDS = 0.5
BLOCKED_SECONDS = 5.0
MOVED_SECONDS = 15.0
CLEAR_SECONDS = 4.0
REPEAT_SECONDS = 60.0         # at least this long between two warnings
SWEEP_SECONDS = 3.0
DARK = 40                     # average brightness below this could be a dark room
EDGE = 5.0                    # brightness step that counts as detail
MATCH = 0.8                   # how alike a part of the picture must be
SHAKE = 3                     # how far it may shift, in small-picture pixels
SAME_VIEW = 0.17              # share of the parts that must still be there


@dataclass
class ViewEvent:
    kind: str                           # blocked | clear | moved
    picture: np.ndarray | None = None   # the last clear picture, for "blocked"
    seconds: float = 0.0                # how long it was blocked, for "clear"


class ViewGuard:
    """Feed every frame to check(); it answers when the view is lost, back or different.

    A covered lens and a dark room can both be black. What tells them apart is
    how it went dark: a light changes the whole picture together, while a hand
    or cloth crosses it, leaving one part dark and another still bright.
    """

    def __init__(self) -> None:
        self.blocked = False
        self.blocked_at = 0.0
        self._last_warning: float | None = None
        self.restart()

    def restart(self) -> None:
        """Learn the view again, after the camera was off."""
        self._reference: np.ndarray | None = None
        self._levels: np.ndarray | None = None      # usual brightness of each part
        self._next = 0.0
        self._recent: deque[np.ndarray] = deque(maxlen=6)   # averaging removes night noise
        self._clear: deque[tuple[float, np.ndarray]] = deque(maxlen=4)
        self._swept_at: float | None = None
        self._was_dark = False
        self._covered = False
        self._featureless_since: float | None = None
        self._detailed_since: float | None = None
        self._different_since: float | None = None
        self._previous: np.ndarray | None = None
        self._seen = np.zeros(0, bool)

    def check(self, now: float, frame: np.ndarray, shown: np.ndarray | None = None) -> ViewEvent | None:
        self._watch_sweep(now, frame)
        if now < self._next:
            return None
        self._next = now + SAMPLE_SECONDS
        small = cv2.cvtColor(cv2.resize(frame, SIZE, interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        dark = float(small.mean()) < DARK
        if dark != self._was_dark:
            self._recent.clear()
            self._was_dark = dark
        self._recent.append(small.astype(np.float32))
        average = np.mean(self._recent, axis=0)
        # In good light the newest picture is enough. In the dark, averaging brings
        # out the faint detail that is still there.
        if not self._detailed(average if dark else self._recent[-1]):
            return self._featureless(now, dark)
        return self._visible(now, average, dark, frame if shown is None else shown)

    # ── Measuring ───────────────────────────────────────

    @staticmethod
    def _structure(gray: np.ndarray) -> np.ndarray:
        """Shapes without brightness, blurred enough to forgive a small shake."""
        soft = cv2.GaussianBlur(gray, (0, 0), 1.5)
        return soft - cv2.GaussianBlur(gray, (0, 0), 8)

    @classmethod
    def _detailed(cls, gray: np.ndarray) -> bool:
        return float((np.abs(cls._structure(gray)) > EDGE).mean()) > 0.03

    @staticmethod
    def _matches(a: np.ndarray, b: np.ndarray) -> np.ndarray:
        """For each part of *a* that shows something: is it still there in *b*?"""
        w, h, m = SIZE[0] // GRID[0], SIZE[1] // GRID[1], SHAKE
        found = []
        for y in range(0, h * GRID[1], h):
            for x in range(0, w * GRID[0], w):
                part = a[y:y + h, x:x + w]
                if part.std() < 2:      # a bare wall proves nothing
                    continue
                near = b[max(0, y - m):y + h + m, max(0, x - m):x + w + m]
                found.append(near.std() > 0.5 and
                             cv2.matchTemplate(near, part, cv2.TM_CCOEFF_NORMED).max() > MATCH)
        return np.array(found, bool)

    def _watch_sweep(self, now: float, frame: np.ndarray) -> None:
        if self._levels is None:
            return
        # Every 8th pixel is plenty for average brightness, on every frame.
        parts = cv2.resize(frame[::8, ::8], GRID, interpolation=cv2.INTER_AREA).mean(axis=2)
        usable = self._levels > 25
        if usable.sum() < 8:
            return
        ratio = parts[usable] / self._levels[usable]
        if (ratio < 0.35).mean() > 0.2 and (ratio > 0.75).mean() > 0.2:
            self._swept_at = now

    # ── Deciding ────────────────────────────────────────

    def _may_warn(self, now: float) -> bool:
        return self._last_warning is None or now - self._last_warning >= REPEAT_SECONDS

    def _featureless(self, now: float, dark: bool) -> ViewEvent | None:
        self._detailed_since = self._different_since = None
        if self._featureless_since is None:
            self._featureless_since = now
            self._covered = self._swept_at is not None and now - self._swept_at < SWEEP_SECONDS
        if self.blocked or self._reference is None:
            return None
        if dark and not self._covered:
            return None     # the light went out
        if now - self._featureless_since < BLOCKED_SECONDS or not self._may_warn(now):
            return None
        self.blocked, self.blocked_at, self._last_warning = True, now, now
        before = [p for t, p in self._clear if t <= self._featureless_since - 0.4]
        return ViewEvent("blocked", before[-1] if before else None)

    def _visible(self, now: float, average: np.ndarray, dark: bool, picture: np.ndarray) -> ViewEvent | None:
        self._featureless_since = None
        if self._detailed_since is None:
            self._detailed_since = now
            self._recent.clear()
            return None
        shape, before = self._structure(average), self._previous
        self._previous = shape
        if self.blocked:
            if now - self._detailed_since < CLEAR_SECONDS:
                return None
            self.blocked = False
            return ViewEvent("clear", seconds=now - self.blocked_at)
        if now - self._detailed_since < 3:
            return None
        if self._reference is None:
            self._learn(shape, average, 1.0)
        seen = self._matches(self._reference, shape)
        if len(seen) < 5 or seen.mean() >= SAME_VIEW:
            self._different_since = None
            if not dark:
                self._learn(shape, average, 0.02)
                if not self._clear or now - self._clear[-1][0] >= 1:
                    self._clear.append((now, picture.copy()))
            return None
        # Never judge by poor light, and wait until the picture holds still.
        held = before is not None and self._matches(before, shape)
        if dark or held is False or (len(held) >= 5 and held.mean() < 0.6):
            self._different_since = None
            return None
        if self._different_since is None:
            self._different_since, self._seen = now, seen
        # Someone close to the camera hides one part, then another. Add those up:
        # if the camera itself moved, the old view never shows anywhere.
        self._seen = self._seen | seen
        if self._seen.mean() >= SAME_VIEW:
            self._different_since = None
            return None
        if now - self._different_since < MOVED_SECONDS or not self._may_warn(now):
            return None
        self._last_warning, self._different_since = now, None
        self._learn(shape, average, 1.0)
        return ViewEvent("moved")

    def _learn(self, shape: np.ndarray, average: np.ndarray, share: float) -> None:
        levels = cv2.resize(average, GRID, interpolation=cv2.INTER_AREA)
        if share >= 1 or self._reference is None:
            self._reference, self._levels = shape, levels
        else:
            self._reference = (1 - share) * self._reference + share * shape
            self._levels = 0.9 * self._levels + 0.1 * levels
