"""Covering or moving the camera is noticed; lights and people are not."""
from __future__ import annotations

import cv2
import numpy as np
import pytest

from hermes_cctv.view_guard import ViewGuard

W, H, FPS = 640, 360, 15
RNG = np.random.default_rng(3)


def _room(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    room = np.full((H, W, 3), 150, np.uint8)
    for _ in range(45):
        x, y = int(rng.integers(0, W - 40)), int(rng.integers(0, H - 40))
        size = rng.integers(25, 110, 2)
        cv2.rectangle(room, (x, y), (x + int(size[0]), y + int(size[1])), rng.integers(40, 250, 3).tolist(), -1)
    return cv2.GaussianBlur(room, (5, 5), 0)


ROOM, OTHER = _room(1), _room(2)


GRAIN = [RNG.normal(0, 1, (H, W, 3)).astype(np.float32) for _ in range(7)]


def _noisy(frame: np.ndarray, amount: float = 3) -> np.ndarray:
    grain = GRAIN[int(RNG.integers(len(GRAIN)))]
    return np.clip(frame + amount * grain, 0, 255).astype(np.uint8)


def _covered(share: float, level: int) -> np.ndarray:
    frame = ROOM.copy()
    frame[:, :int(W * share)] = level
    return frame


def _hand(level: int) -> list[np.ndarray]:
    return [_covered(s, level) for s in (0.2, 0.5, 0.8)]


class Film:
    def __init__(self) -> None:
        self.guard, self.now, self.seen = ViewGuard(), 100.0, []

    def play(self, *frames: np.ndarray, seconds: float = 0, noise: float = 3) -> "Film":
        for i in range(max(len(frames), int(seconds * FPS))):
            self.now += 1 / FPS
            event = self.guard.check(self.now, _noisy(frames[i % len(frames)], noise))
            if event:
                self.seen.append(event)
        return self

    @property
    def kinds(self) -> list[str]:
        return [e.kind for e in self.seen]


@pytest.mark.parametrize("level", [3, 120])   # black cloth, a hand or paper against the light
def test_covering_warns_once_and_clears_once(level: int) -> None:
    film = Film().play(ROOM, seconds=8).play(*_hand(level)).play(_covered(1, level), seconds=30)
    assert film.kinds == ["blocked"]
    picture = film.seen[0].picture
    assert np.abs(picture.astype(int) - ROOM).mean() < 5    # from before it was covered
    film.play(*_hand(level)[::-1]).play(ROOM, seconds=15)
    assert film.kinds == ["blocked", "clear"] and 20 < film.seen[1].seconds < 45


@pytest.mark.parametrize("left", [0.0, 0.03, 0.15, 0.4])
def test_lights_off_and_on_is_silent(left: float) -> None:
    dark = (ROOM * left).astype(np.uint8)
    half = (ROOM * (0.5 + left / 2)).astype(np.uint8)
    film = Film().play(ROOM, seconds=8).play(half).play(dark, seconds=30, noise=6).play(ROOM, seconds=20)
    assert film.kinds == []


def test_short_cover_is_silent() -> None:
    film = Film().play(ROOM, seconds=8).play(*_hand(3)).play(_covered(1, 3), seconds=3).play(ROOM, seconds=15)
    assert film.kinds == []


def test_on_and_off_does_not_flood() -> None:
    film = Film().play(ROOM, seconds=8)
    for _ in range(4):
        film.play(*_hand(3)).play(_covered(1, 3), seconds=7).play(ROOM, seconds=6)
    assert film.kinds == ["blocked", "clear"]


def test_moving_the_camera_warns_once_then_learns_the_new_view() -> None:
    film = Film().play(ROOM, seconds=8).play(OTHER, seconds=60)
    assert film.kinds == ["moved"]


def test_someone_close_or_a_small_shake_is_not_a_moved_camera() -> None:
    person = ROOM.copy()
    cv2.ellipse(person, (W // 2, H), (W // 4, int(H * .9)), 0, 0, 360, (60, 80, 120), -1)
    shake = np.roll(ROOM, 5, axis=1)
    film = Film().play(ROOM, seconds=8).play(person, seconds=25).play(shake, seconds=25)
    assert film.kinds == []


def test_different_light_is_not_a_moved_camera() -> None:
    side = np.linspace(0.35, 1.3, W)[None, :, None]
    lit = np.clip(ROOM * side, 0, 255).astype(np.uint8)
    assert Film().play(ROOM, seconds=8).play(lit, seconds=30).play(ROOM, seconds=20).kinds == []
