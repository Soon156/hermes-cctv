"""Send alerts straight away through `hermes send`, and run timed background jobs."""
from __future__ import annotations

import heapq
import itertools
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

_SEARCH = ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin")


def find_hermes() -> str | None:
    return shutil.which("hermes") or shutil.which(
        "hermes", path=os.pathsep.join(str(Path(p).expanduser()) for p in _SEARCH))


def resolve_target(send_to: str) -> str:
    """'auto' means the chat that owns the CCTV cron job, else Telegram's home chat."""
    if send_to != "auto":
        return send_to
    try:
        raw = json.loads((Path.home() / ".hermes" / "cron" / "jobs.json").read_text(encoding="utf-8"))
        for job in raw["jobs"] if isinstance(raw, dict) else raw:
            origin = job.get("origin")
            if job.get("name") == "CCTV Motion Alerts" and isinstance(origin, dict):
                parts = [origin.get("platform"), origin.get("chat_id"), origin.get("thread_id")]
                if parts[0] and parts[1]:
                    return ":".join(str(p) for p in parts if p)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return "telegram"


def send(text: str, media: str | Path | None, target: str, timeout: float = 90) -> bool:
    """True once Hermes confirms delivery."""
    hermes = find_hermes()
    if hermes is None:
        return False
    message = f"{text}\nMEDIA:{media}" if media else text
    try:
        result = subprocess.run(
            [hermes, "send", "--quiet", "--to", target, message], stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=timeout,
            env={**os.environ, "PATH": os.pathsep.join([str(Path(hermes).parent), "/opt/homebrew/bin",
                                                        "/usr/local/bin", os.environ.get("PATH", "")])})
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"Warning: sending failed: {type(e).__name__}", file=sys.stderr, flush=True)
        return False
    if result.returncode:
        print(f"Warning: sending failed: {result.stderr.strip()[-300:]}", file=sys.stderr, flush=True)
    return result.returncode == 0


class Jobs:
    """Runs functions at set times on a few threads, so one slow upload can't hold up an alert."""

    def __init__(self, workers: int = 3) -> None:
        self._heap: list[tuple[float, int, Callable[[], None]]] = []
        self._order = itertools.count()
        self._ready = threading.Condition()
        self._closing = False
        self._threads = [threading.Thread(target=self._work, name="jobs", daemon=True)
                         for _ in range(workers)]
        for thread in self._threads:
            thread.start()

    def add(self, job: Callable[[], None], delay: float = 0.0) -> None:
        with self._ready:
            heapq.heappush(self._heap, (time.monotonic() + delay, next(self._order), job))
            self._ready.notify()

    def _next(self) -> Callable[[], None] | None:
        with self._ready:
            while True:
                if self._heap:
                    wait = 0.0 if self._closing else self._heap[0][0] - time.monotonic()
                    if wait <= 0:
                        return heapq.heappop(self._heap)[2]
                    self._ready.wait(wait)
                elif self._closing:
                    return None
                else:
                    self._ready.wait()

    def _work(self) -> None:
        while (job := self._next()) is not None:
            try:
                job()
            except Exception as e:  # one bad job must not stop the rest
                print(f"Warning: background job failed: {e}", file=sys.stderr, flush=True)

    def close(self, timeout: float = 10.0) -> None:
        """Run what is waiting now, without its delay, then stop."""
        deadline = time.monotonic() + timeout
        with self._ready:
            self._closing = True
            self._ready.notify_all()
        for thread in self._threads:
            thread.join(max(0.0, deadline - time.monotonic()))
