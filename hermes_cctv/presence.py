"""Watch for people on a background thread, locally or through an AI server."""
from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass, replace
from typing import Any, Callable

import numpy as np


@dataclass(frozen=True)
class Presence:
    """What is known about people during the current visit."""

    hits: int = 0
    needed: int = 2
    seen_at: float = 0.0               # monotonic time of the last sighting
    frame: np.ndarray | None = None    # clean frame of the last sighting
    description: str = ""

    @property
    def confirmed(self) -> bool:
        return self.hits >= self.needed


class PresenceWorker:
    """Samples frames during a visit; frames are dropped while it is busy.

    If AI fails, the local model takes over. With neither, movement counts as a
    person, because a false alert is better than a missed one.
    """

    LOCAL_SECONDS = 0.4
    SETTLED_SECONDS = 2.0   # once someone is confirmed there is no hurry

    def __init__(self, local: Any | None, ai: Any | None = None, ai_seconds: float = 5.0,
                 on_problem: Callable[[str], None] = lambda message: None) -> None:
        self._local, self._ai, self._ai_seconds = local, ai, ai_seconds
        self._on_problem = on_problem
        self._lock = threading.Lock()
        self._presence = Presence()
        self._visit = 0
        self._next = 0.0
        self._previous: np.ndarray | None = None
        self._ai_broken = False
        self._queue: queue.Queue = queue.Queue(maxsize=1)
        threading.Thread(target=self._work, name="presence", daemon=True).start()

    def begin(self) -> None:
        with self._lock:
            self._visit += 1
            self._presence = Presence(needed=1 if self._ai else 2)
        self._next, self._previous = 0.0, None

    def current(self) -> Presence:
        with self._lock:
            return self._presence

    def submit(self, frame: np.ndarray) -> None:
        now = time.monotonic()
        if now < self._next or self._queue.full():
            return
        settled = self.current().confirmed
        self._next = now + (self._ai_seconds * (4 if settled else 1) if self._ai and not self._ai_broken
                            else self.SETTLED_SECONDS if settled else self.LOCAL_SECONDS)
        frame = frame.copy()
        frames = [frame] if self._previous is None else [self._previous, frame]
        self._previous = frame
        try:
            self._queue.put_nowait((self._visit, frames, now))
        except queue.Full:
            pass

    def _look(self, frames: list[np.ndarray]) -> tuple[bool, str, int]:
        """(person seen, description, sightings needed)"""
        if self._ai:
            try:
                verdict = self._ai.look(frames)
                self._ai_broken = False
                return verdict.person, verdict.description, 1
            except Exception as e:
                if not self._ai_broken:
                    self._ai_broken = True
                    self._on_problem(f"{e} Using " + ("the local person model" if self._local
                                                      else "plain motion") + " until it works again.")
        if self._local:
            return bool(self._local.people(frames[-1])), "", 2
        return True, "", 1

    def _work(self) -> None:
        failed = False
        while True:
            visit, frames, now = self._queue.get()
            try:
                person, description, needed = self._look(frames)
            except Exception as e:  # detection must never take recording down
                if not failed:
                    failed = True
                    self._on_problem(f"Person detection failed ({e}). Using plain motion instead.")
                person, description, needed = True, "", 1
            if not person:
                continue
            with self._lock:
                if visit == self._visit:
                    self._presence = replace(
                        self._presence, hits=self._presence.hits + 1, seen_at=now, frame=frames[-1],
                        needed=min(needed, self._presence.needed) if needed == 1 else needed,
                        description=description or self._presence.description)
