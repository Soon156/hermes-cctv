"""Continuous recording into short segments that nothing can stall.

One long-running ffmpeg writes a few seconds per file. Clips are cut from those
files, so footage from before an event is always there, and a crash loses only
the last moment. Frames are handed to a writer thread, so neither ffmpeg nor a
microphone waiting for permission can hold up the camera loop.
"""
from __future__ import annotations

import calendar
import collections
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Callable

import numpy as np

SEGMENT_SECONDS = 10
_STAMP = "%Y%m%d-%H%M%S"  # UTC, so clock changes never repeat a name


def find_ffmpeg() -> str | None:
    # launchd starts services without Homebrew on the PATH, so look there too.
    return shutil.which("ffmpeg") or shutil.which(
        "ffmpeg", path=os.pathsep.join(("/opt/homebrew/bin", "/usr/local/bin")))


def hardware_encoder(ffmpeg: str) -> str | None:
    if sys.platform != "darwin":
        return None
    try:
        out = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True,
                             text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    return "h264_videotoolbox" if "h264_videotoolbox" in out else None


def takes_input_queue(ffmpeg: str) -> bool:
    """ffmpeg 9 no longer accepts a queue size for inputs and refuses to start with one."""
    try:
        out = subprocess.run([ffmpeg, "-version"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    version = re.match(r"ffmpeg version n?(\d+)\.", out)
    return bool(version) and int(version[1]) < 9


def audio_input(device: str) -> list[str]:
    """ffmpeg arguments that capture sound on this system."""
    if sys.platform == "darwin":
        return ["-f", "avfoundation", "-i", device]
    if sys.platform == "win32":
        return ["-f", "dshow", "-i", device]
    return ["-f", "alsa", "-i", "default" if device.startswith(":") else device]


@dataclass(frozen=True)
class Segment:
    path: Path
    start: float  # epoch seconds


class SegmentRecorder:
    """Feeds frames to ffmpeg and restarts it whenever it stops accepting them."""

    STALL_SECONDS = 5.0
    RETRY_SECONDS = 10.0

    def __init__(self, folder: str | Path, width: int, height: int, fps: int = 15,
                 bitrate_kbps: int = 1000, audio: list[str] | None = None,
                 on_problem: Callable[[str], None] = lambda message: None,
                 ffmpeg: str | None = None) -> None:
        self.folder = Path(folder).expanduser()
        self.width, self.height, self.fps = width, height, fps
        self.bitrate_kbps = bitrate_kbps
        self.audio = audio
        self._on_problem = on_problem
        self._ffmpeg = ffmpeg or find_ffmpeg()
        self._encoder = hardware_encoder(self._ffmpeg) if self._ffmpeg else None
        self._input_queue = bool(self._ffmpeg) and takes_input_queue(self._ffmpeg)
        self._process: subprocess.Popen | None = None
        self._writer: threading.Thread | None = None
        self._queue: queue.Queue = queue.Queue(maxsize=max(4, fps * 2))
        self._write_began: float | None = None
        self._started_at = 0.0
        self._retry_at = 0.0
        self._next_frame = 0.0
        self._failures = 0
        self.dropped = 0
        self._messages: collections.deque[str] = collections.deque(maxlen=4)

    # ── State ───────────────────────────────────────────

    @property
    def last_error(self) -> str:
        """What ffmpeg last complained about, to find out why it stopped."""
        return " | ".join(self._messages)

    def _listen(self, stream: IO[bytes]) -> None:
        with stream:
            for line in stream:
                if text := line.decode("utf-8", "replace").strip():
                    self._messages.append(text[:300])

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def _queue_size(self, packets: int) -> list[str]:
        return ["-thread_queue_size", str(packets)] if self._input_queue else []

    def _command(self) -> list[str]:
        command = [
            self._ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            # Real arrival times: cameras slow down in the dark, video must not speed up.
            "-use_wallclock_as_timestamps", "1", *self._queue_size(64),
            "-f", "rawvideo", "-pixel_format", "bgr24",
            "-video_size", f"{self.width}x{self.height}", "-framerate", str(self.fps),
            "-i", "pipe:0",
        ]
        if self.audio:
            command += [*self._queue_size(512), *self.audio]
        command += ["-map", "0:v"]
        if self.audio:
            command += ["-map", "1:a", "-c:a", "aac", "-b:a", "64k", "-ar", "44100"]
        rate = f"{self.bitrate_kbps}k"
        command += (["-c:v", self._encoder, "-realtime", "1", "-allow_sw", "1"] if self._encoder
                    else ["-c:v", "libx264", "-preset", "veryfast", "-tune", "zerolatency",
                          "-maxrate", rate, "-bufsize", f"{self.bitrate_kbps * 2}k"])
        return command + [
            "-b:v", rate, "-pix_fmt", "yuv420p", "-r", str(self.fps), "-g", str(self.fps * 2),
            "-force_key_frames", "expr:gte(t,n_forced*2)",
            "-f", "segment", "-segment_time", str(SEGMENT_SECONDS), "-reset_timestamps", "1",
            "-segment_format", "mpegts", "-segment_format_options", "flush_packets=1",
            "-strftime", "1",
            str(self.folder / f"{_STAMP}.ts"),
        ]

    def _start(self, now: float) -> None:
        if not self._ffmpeg:
            self._retry_at = now + 60
            self._on_problem("Not recording: ffmpeg is not installed.")
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        try:
            self._process = subprocess.Popen(
                self._command(), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE, env={**os.environ, "TZ": "UTC"})
        except OSError as e:
            self._retry_at = now + self.RETRY_SECONDS
            self._on_problem(f"Not recording: ffmpeg could not start ({e}).")
            return
        threading.Thread(target=self._listen, args=(self._process.stderr,), name="ffmpeg-log",
                         daemon=True).start()
        self._started_at = now
        self._write_began = None
        self._queue = queue.Queue(maxsize=self._queue.maxsize)
        self._writer = threading.Thread(target=self._write, args=(self._process, self._queue),
                                        name="recorder", daemon=True)
        self._writer.start()

    def _write(self, process: subprocess.Popen, frames: queue.Queue) -> None:
        while (frame := frames.get()) is not None:
            self._write_began = time.monotonic()
            try:
                process.stdin.write(frame)
            except (OSError, ValueError):
                break  # ffmpeg is gone; feed() notices and restarts it
            finally:
                if process is self._process:
                    self._write_began = None
        try:
            process.stdin.close()
        except (OSError, ValueError):
            pass

    # ── Use ─────────────────────────────────────────────

    def feed(self, frame: np.ndarray) -> None:
        """Queue a frame. Never blocks."""
        now = time.monotonic()
        self._supervise(now)
        if self._process is None or now < self._next_frame:
            return
        # Keep to a grid so a 30 fps camera gives an even 15 fps.
        self._next_frame = max(self._next_frame + 1 / self.fps, now - 1 / self.fps)
        try:
            self._queue.put_nowait(frame.tobytes())
        except queue.Full:
            self.dropped += 1

    def _supervise(self, now: float) -> None:
        if self._process is None:
            if now >= self._retry_at:
                self._start(now)
            return
        began = self._write_began
        stalled = began is not None and now - began > self.STALL_SECONDS
        if not stalled and self._process.poll() is None:
            if self._failures and now - self._started_at > 60:
                self._failures = 0
            return
        self._abandon()
        print(f"Warning: ffmpeg {'got stuck' if stalled else 'stopped'}: {self.last_error or 'no message'}",
              file=sys.stderr, flush=True)
        if self.audio:
            # Sound is the usual culprit, and video matters more.
            self.audio = None
            self._retry_at = now
            self._on_problem("The microphone is not working, so CCTV carries on without sound.")
            return
        self._failures += 1
        if self._failures == 1:     # start again at once, so hardly any footage is lost
            self._encoder = None
            self._retry_at = now
            return
        self._retry_at = now + self.RETRY_SECONDS
        if self._failures == 2:
            self._on_problem("Recording keeps stopping. CCTV is still watching and will keep retrying.")

    def _abandon(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        process.kill()  # also frees a writer stuck in write()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        self._drain()

    def _drain(self) -> None:
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass

    def set_audio(self, audio: list[str] | None) -> None:
        """Change the sound input; takes a moment while ffmpeg restarts."""
        if audio != self.audio:
            self.stop()
            self.audio = audio

    def stop(self, timeout: float = 2.0) -> None:
        """Finish the current file. Returns quickly even if ffmpeg is stuck."""
        process, self._process = self._process, None
        self._retry_at = 0.0
        if process is None:
            return
        try:
            self._queue.put(None, timeout=timeout / 2)
            process.wait(timeout=timeout)
        except (queue.Full, subprocess.TimeoutExpired):
            process.kill()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass

    # ── Footage ─────────────────────────────────────────

    def segments(self) -> list[Segment]:
        return list_segments(self.folder)

    def cut(self, start: float, end: float, output: Path) -> Path | None:
        """Copy the footage between two moments into an MP4, or None."""
        chosen = [s for s in self.segments()
                  if start - SEGMENT_SECONDS - 3 < s.start < end and s.path.stat().st_size]
        if not chosen or not self._ffmpeg:
            return None
        # Copying can only begin on a keyframe (every 2 s), and file names are
        # whole seconds, so take a little extra at both ends.
        skip = max(0.0, start - chosen[0].start - 2)
        length = end - chosen[0].start - skip + 1
        output.parent.mkdir(parents=True, exist_ok=True)
        part = output.with_name(f".{output.stem}.part.mp4")
        listing = None
        try:
            with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
                listing = Path(f.name)
                for segment in chosen:
                    f.write("file '" + segment.path.resolve().as_posix().replace("'", "'\\''") + "'\n")
            result = subprocess.run(
                [self._ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                 "-ss", f"{skip:.2f}",
                 "-f", "concat", "-safe", "0", "-i", str(listing), "-t", f"{length:.2f}",
                 "-c", "copy", "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", str(part)],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
            if result.returncode or not part.exists() or part.stat().st_size < 2000:
                return None
            os.replace(part, output)
            return output
        except (OSError, subprocess.TimeoutExpired):
            return None
        finally:
            part.unlink(missing_ok=True)
            if listing:
                listing.unlink(missing_ok=True)


# ── Storage ─────────────────────────────────────────────


def list_segments(folder: Path) -> list[Segment]:
    found = []
    for path in folder.glob("*.ts"):
        try:
            found.append(Segment(path, float(calendar.timegm(time.strptime(path.stem, _STAMP)))))
        except ValueError:
            continue  # not one of ours
    return sorted(found, key=lambda s: s.start)


def _delete(path: Path) -> int:
    try:
        size = path.stat().st_size
        path.unlink()
        return size
    except OSError:
        return 0


def prune_segments(folder: Path, keep_seconds: float | None, max_bytes: int,
                   min_free_bytes: int = 0, protect_from: float | None = None) -> None:
    """Delete the oldest segments by age, by size, and to keep the disk from filling.

    Nothing newer than *protect_from* (footage a clip still needs) is touched.
    """
    segments = list_segments(folder)
    if not segments:
        return
    sizes = {}
    for segment in segments:
        try:
            sizes[segment.path] = segment.path.stat().st_size
        except OSError:
            sizes[segment.path] = 0
    total = sum(sizes.values())
    limit = min(max_bytes, total + shutil.disk_usage(folder).free - min_free_bytes)
    cutoff = time.time() - keep_seconds if keep_seconds is not None else 0.0
    newest_kept = time.time() - 2 * SEGMENT_SECONDS
    if protect_from is not None:
        newest_kept = min(newest_kept, protect_from - 2 * SEGMENT_SECONDS)
    for segment in segments:
        if segment.start >= newest_kept or (total <= limit and segment.start >= cutoff):
            break
        total -= _delete(segment.path) or sizes[segment.path]


# Only files CCTV itself makes; anything else in these folders is left alone.
_OURS = ("motion_*.mp4", "alert_*.mp4", "snap_*.jpg", "alert_*.jpg")


def prune_saved(folders: list[Path], keep_days: float, max_bytes: int) -> None:
    """Delete saved clips and photos past their age, then oldest first past the size."""
    files = []
    for path in {p for folder in folders for pattern in _OURS for p in folder.glob(pattern)}:
        try:
            info = path.stat()
        except OSError:
            continue
        files.append((info.st_mtime, info.st_size, path))
    files.sort(key=lambda f: f[0])
    total = sum(f[1] for f in files)
    cutoff = time.time() - keep_days * 86400 if keep_days > 0 else 0.0
    for modified, size, path in files:
        if modified >= cutoff and (max_bytes <= 0 or total <= max_bytes):
            break
        total -= _delete(path) or 0


def saved_name(kind: str, moment: float, suffix: str) -> str:
    stamp = time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime(moment))
    return f"{kind}_{stamp}_{uuid.uuid4().hex[:8]}{suffix}"
