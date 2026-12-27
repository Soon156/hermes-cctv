"""Tests for the private live view, on this computer only."""
from __future__ import annotations

import sys
import time
import threading
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import pytest

from hermes_cctv.live import LiveState, LiveView, follow_network

FRAME = np.zeros((48, 64, 3), np.uint8)


def _free_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_only_the_secret_link_works_and_stopping_ends_it(tmp_path: Path) -> None:
    state, view = LiveState(tmp_path / "live.json"), LiveView()
    link = state.start(60, "127.0.0.1", _free_port())
    if sys.platform != "win32":     # there, the user folder itself is private
        assert (tmp_path / "live.json").stat().st_mode & 0o077 == 0
    view.sync(state.get())
    assert b"stream.mjpg" in urllib.request.urlopen(link, timeout=3).read()
    root = link.rsplit("/", 2)[0]
    for bad in ("/", "/wrong/", "/wrong/stream.mjpg"):
        with pytest.raises(urllib.error.HTTPError, match="404"):
            urllib.request.urlopen(root + bad, timeout=3)

    done = threading.Event()

    def show() -> None:
        while not done.wait(0.03):
            view.show(FRAME)
    threading.Thread(target=show, daemon=True).start()
    with urllib.request.urlopen(link + "stream.mjpg", timeout=3) as r:
        assert b"\xff\xd8" in r.read(400)
        state.stop()
        view.sync(state.get())
        began = time.monotonic()
        try:
            while r.read(4096):
                pass
        except OSError:
            pass
        assert time.monotonic() - began < 3
    done.set()
    assert not view.running
    with pytest.raises(OSError):
        urllib.request.urlopen(link, timeout=1)


def test_expires_and_changes_link(tmp_path: Path) -> None:
    state = LiveState(tmp_path / "live.json")
    assert state.start(60, "h", 1) != state.start(60, "h", 1)
    assert state.get()
    state.start(-1, "h", 1)
    assert state.get() is None


def test_stays_on_and_follows_only_the_home_network(tmp_path: Path) -> None:
    state = LiveState(tmp_path / "live.json")
    state.start(None, "192.168.1.5", 8787)
    now = state.get()
    assert now["until"] == float("inf")
    assert follow_network(now, "192.168.1.5") == now
    moved = follow_network(now, "192.168.1.77")
    assert moved["host"] == "192.168.1.77" and moved["token"] == now["token"]
    assert follow_network(now, "10.0.0.8") is None and follow_network(now, None) is None
