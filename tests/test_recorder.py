"""Tests for the segment recorder: real ffmpeg, synthetic frames, no camera or mic."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest

from hermes_cctv import recorder
from hermes_cctv.recorder import (SegmentRecorder, find_ffmpeg, list_segments, prune_saved,
                                  prune_segments)

FFMPEG = find_ffmpeg()
needs_ffmpeg = pytest.mark.skipif(not FFMPEG, reason="ffmpeg not installed")
W, H = 320, 240


def _feed(rec: SegmentRecorder, seconds: float) -> float:
    """Feed at 30 fps and return the longest single feed() call."""
    worst, end, n = 0.0, time.monotonic() + seconds, 0
    while time.monotonic() < end:
        frame = np.full((H, W, 3), n % 255, np.uint8)
        began = time.monotonic()
        rec.feed(frame)
        worst = max(worst, time.monotonic() - began)
        n += 1
        time.sleep(1 / 30)
    return worst


def _duration(path: Path) -> float:
    err = subprocess.run([FFMPEG, "-i", str(path), "-f", "null", "-"], capture_output=True, text=True).stderr
    h, m, s = err.rsplit("time=", 1)[1].split()[0].split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


@needs_ffmpeg
def test_video_lasts_as_long_as_real_time(tmp_path: Path) -> None:
    rec = SegmentRecorder(tmp_path / "seg", W, H)
    began = time.time()
    _feed(rec, 6)
    clip = rec.cut(began + 1, began + 4, tmp_path / "live.mp4")  # while still recording
    rec.stop()
    assert clip, rec.last_error
    assert 3 <= _duration(clip) <= 7
    assert sum(_duration(s.path) for s in rec.segments()) == pytest.approx(6, abs=1.2)
    assert rec.dropped == 0


@needs_ffmpeg
@pytest.mark.skipif(sys.platform == "win32", reason="uses a named pipe")
def test_a_silent_microphone_never_stops_video(tmp_path: Path) -> None:
    """A pipe nobody writes to acts like a microphone waiting for permission."""
    fifo = tmp_path / "mic"
    os.mkfifo(fifo)
    keep_open = os.open(fifo, os.O_RDWR)
    problems: list[str] = []
    rec = SegmentRecorder(tmp_path / "seg", W, H, on_problem=problems.append,
                          audio=["-f", "s16le", "-ar", "44100", "-ac", "1", "-i", str(fifo)])
    rec.STALL_SECONDS = 1.0
    worst = _feed(rec, 7)
    began = time.monotonic()
    rec.stop()
    os.close(keep_open)
    assert worst < 1.0 and time.monotonic() - began < 4
    assert len(problems) == 1, rec.last_error
    assert rec.audio is None and "microphone" in problems[0]
    assert sum(_duration(s.path) for s in rec.segments() if s.path.stat().st_size) > 3


@needs_ffmpeg
def test_recovers_when_ffmpeg_dies(tmp_path: Path) -> None:
    rec = SegmentRecorder(tmp_path / "seg", W, H)
    _feed(rec, 1)
    assert rec.running, rec.last_error
    rec._process.kill()
    _feed(rec, 1.5)
    assert rec.running, rec.last_error
    rec.stop()


@pytest.mark.parametrize("line, expected", [
    ("ffmpeg version 8.1.2 Copyright", True), ("ffmpeg version n7.1 Copyright", True),
    ("ffmpeg version 6.1.1-3ubuntu5 Copyright", True), ("ffmpeg version 9.1 Copyright", False),
    ("ffmpeg version N-119584-g06cee0c681 Copyright", False), ("", False)])
def test_input_queue_option_follows_the_ffmpeg_version(monkeypatch, line: str, expected: bool) -> None:
    done = subprocess.CompletedProcess([], 0, line, "")
    monkeypatch.setattr(recorder.subprocess, "run", lambda *a, **k: done)
    assert recorder.takes_input_queue("ffmpeg") is expected


def test_reports_repeated_failure_once(tmp_path: Path) -> None:
    broken = shutil.which("false")
    if not broken:
        pytest.skip("no 'false' command")
    problems: list[str] = []
    rec = SegmentRecorder(tmp_path, W, H, on_problem=problems.append, ffmpeg=broken)
    rec.RETRY_SECONDS = 0.1
    _feed(rec, 1.5)
    rec.stop()
    assert len(problems) == 1


def _segment(folder: Path, age: float, size: int = 1000) -> Path:
    path = folder / time.strftime("%Y%m%d-%H%M%S.ts", time.gmtime(time.time() - age))
    path.write_bytes(b"x" * size)
    return path


def test_old_footage_goes_first_and_needed_footage_stays(tmp_path: Path) -> None:
    ages = [500, 400, 300, 200, 100, 5]
    paths = [_segment(tmp_path, a) for a in ages]
    (tmp_path / "holiday.ts").write_text("not ours")
    prune_segments(tmp_path, None, 4000)
    assert [p.exists() for p in paths] == [False, False, True, True, True, True]
    prune_segments(tmp_path, 50, 10**9, protect_from=time.time() - 190)
    assert [p.exists() for p in paths] == [False, False, False, True, True, True]
    assert (tmp_path / "holiday.ts").exists() and len(list_segments(tmp_path)) == 3


def test_low_disk_space_wins_over_the_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = [_segment(tmp_path, a) for a in (300, 200, 100)]
    monkeypatch.setattr(recorder.shutil, "disk_usage", lambda _: type("U", (), {"free": 500}))
    prune_segments(tmp_path, None, 10**9, min_free_bytes=2000)
    assert [p.exists() for p in paths] == [False, False, True]


def test_saved_clips_expire_but_other_files_stay(tmp_path: Path) -> None:
    def make(name: str, days: float) -> Path:
        path = tmp_path / name
        path.write_bytes(b"x" * 100)
        os.utime(path, (time.time() - days * 86400,) * 2)
        return path
    old, mid, new = make("motion_a.mp4", 40), make("alert_b.jpg", 3), make("alert_c.mp4", 1)
    mine = make("wedding.mp4", 900)
    prune_saved([tmp_path], 30, 10_000)
    assert [p.exists() for p in (old, mid, new, mine)] == [False, True, True, True]
    prune_saved([tmp_path], 30, 150)
    assert [p.exists() for p in (mid, new, mine)] == [False, True, True]
