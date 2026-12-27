"""Camera and microphone permission, asked for by the service itself.

macOS gives permission to the program that asks, so asking from a terminal
would not cover the background service. The daemon asks, and writes what
happened to a status file that setup reads.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .recorder import audio_input, find_ffmpeg
from .schedule import write_private

ALLOWED, WAITING, DENIED = "allowed", "waiting", "denied"
_KINDS = {"camera": b"vide", "microphone": b"soun"}


def macos_permission(kind: str) -> str | None:
    """What macOS has recorded for this program, without asking. None elsewhere."""
    if sys.platform != "darwin":
        return None
    try:
        objc = ctypes.CDLL(ctypes.util.find_library("objc"))
        ctypes.CDLL("/System/Library/Frameworks/AVFoundation.framework/AVFoundation")
        objc.objc_getClass.restype = objc.sel_registerName.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = objc.sel_registerName.argtypes = [ctypes.c_char_p]
        address = ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value
        text = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p)(address)
        status = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(address)
        name = text(objc.objc_getClass(b"NSString"), objc.sel_registerName(b"stringWithUTF8String:"),
                    _KINDS[kind])
        value = status(objc.objc_getClass(b"AVCaptureDevice"),
                       objc.sel_registerName(b"authorizationStatusForMediaType:"), name)
    except (OSError, AttributeError, TypeError):
        return None
    return {0: WAITING, 3: ALLOWED}.get(value, DENIED)


def advice(kind: str) -> str:
    if macos_permission(kind) == WAITING:
        return f"Click Allow in the {kind} message on the Mac's screen."
    if macos_permission(kind) == DENIED:
        return f"Turn CCTV's python on under System Settings > Privacy & Security > {kind.capitalize()}."
    return f"Check that the {kind} is connected and not used by another program."


class MicrophoneCheck:
    """Tries the microphone apart from recording, so waiting for an answer costs nothing."""

    def __init__(self, device: str, seconds: float = 300, command: list[str] | None = None) -> None:
        self.state = WAITING
        self._seconds = seconds
        self._command = command or [find_ffmpeg() or "ffmpeg", "-hide_banner", "-loglevel", "error",
                                    *audio_input(device), "-t", "1", "-f", "null", "-"]
        threading.Thread(target=self._run, name="microphone", daemon=True).start()

    def _run(self) -> None:
        try:
            done = subprocess.run(self._command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=self._seconds)
            self.state = ALLOWED if done.returncode == 0 else DENIED
        except (OSError, subprocess.TimeoutExpired):
            self.state = DENIED


class Status:
    """A small file telling setup and `/cctv status` how the daemon is doing."""

    FRESH_SECONDS = 30

    def __init__(self, path: Path) -> None:
        self._path = path
        self._values: dict[str, Any] = {}
        self._written = 0.0

    def update(self, **values: Any) -> None:
        merged = {**self._values, **values}
        now = time.time()
        if merged == self._values and now - self._written < self.FRESH_SECONDS / 3:
            return
        self._values, self._written = merged, now
        try:
            write_private(self._path, json.dumps({**merged, "updated": now}))
        except OSError:
            pass

    def read(self) -> dict[str, Any] | None:
        """None when the daemon is not running."""
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            return raw if time.time() - float(raw["updated"]) < self.FRESH_SECONDS else None
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def clear(self) -> None:
        self._path.unlink(missing_ok=True)
