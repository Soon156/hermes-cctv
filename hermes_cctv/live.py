"""Private live view for the local network (MJPEG: browsers, phones and VLC)."""
from __future__ import annotations

import hmac
import ipaddress
import json
import math
import secrets
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import cv2
import numpy as np

from .schedule import write_private

MAX_VIEWERS = 4
VIEW_FPS = 10
_PAGE = (b"<!doctype html><meta name=viewport content='width=device-width'><title>CCTV</title>"
         b"<style>body{margin:0;background:#000;display:grid;place-items:center;min-height:100vh}"
         b"img{max-width:100%;max-height:100vh}</style><img src=stream.mjpg alt='Live camera'>")


def lan_address() -> str | None:
    """This computer's private network address. Nothing is sent to find it."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
            address = s.getsockname()[0]
        except OSError:
            return None
    ip = ipaddress.ip_address(address)
    return address if ip.is_private and not ip.is_loopback else None


def link(state: dict) -> str:
    return f"http://{state['host']}:{state['port']}/{state['token']}/"


def follow_network(state: dict | None, address: str | None) -> dict | None:
    """Keep up when the router hands out a new address, but only on the same network.

    On a different network the view stays closed until the user starts it there.
    """
    if state is None or state["host"] == address or ipaddress.ip_address(state["host"]).is_loopback:
        return state
    if address is None or ipaddress.ip_address(address) not in ipaddress.ip_network(
            f"{state['host']}/24", strict=False):
        return None
    return {**state, "host": address}


class LiveState:
    """The on/off switch, shared by the command and the daemon."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def get(self) -> dict | None:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            until = math.inf if raw["until"] is None else float(raw["until"])
            state = {"token": str(raw["token"]), "until": until,
                     "host": str(raw["host"]), "port": int(raw["port"])}
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return state if state["until"] > time.time() and len(state["token"]) >= 16 else None

    def start(self, seconds: float | None, host: str, port: int) -> str:
        """A new link each time, so old ones stop working. None means until stopped."""
        state = {"token": secrets.token_urlsafe(18), "host": host, "port": port,
                 "until": None if seconds is None else time.time() + seconds}
        write_private(self._path, json.dumps(state))
        return link(state)

    def stop(self) -> None:
        self._path.unlink(missing_ok=True)


class LiveView:
    def __init__(self) -> None:
        self._server: ThreadingHTTPServer | None = None
        self._state: dict | None = None
        self._frame: np.ndarray | None = None
        self._number = 0
        self._new = threading.Condition()
        self._viewers = threading.Semaphore(MAX_VIEWERS)
        self._watching = 0
        self._retry_at = 0.0

    def sync(self, state: dict | None) -> None:
        """Start, stop or replace the server to match the switch."""
        if state == self._state and (state is None or self._server or time.monotonic() < self._retry_at):
            return
        self.close()
        self._state = state
        if state is None:
            return
        try:
            self._server = ThreadingHTTPServer((state["host"], state["port"]), self._handler(state["token"]))
        except OSError as e:
            self._retry_at = time.monotonic() + 30
            print(f"Warning: live view could not start: {e}", file=sys.stderr, flush=True)
            return
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, name="live", daemon=True).start()

    @property
    def running(self) -> bool:
        return self._server is not None

    def show(self, frame: np.ndarray) -> None:
        if self._watching:
            with self._new:
                self._frame, self._number = frame, self._number + 1
                self._new.notify_all()

    def close(self) -> None:
        server, self._server, self._state = self._server, None, None
        if server:
            server.shutdown()
            server.server_close()
        with self._new:
            self._frame = None
            self._new.notify_all()

    def _handler(self, token: str) -> type[BaseHTTPRequestHandler]:
        view = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 10
            server_version, sys_version = "cctv", ""

            def do_GET(self) -> None:
                given, _, name = self.path.lstrip("/").partition("/")
                if not hmac.compare_digest(given.encode(), token.encode()) or name not in ("", "stream.mjpg"):
                    self.send_error(404)
                elif name == "":
                    self._head("text/html; charset=utf-8")
                    self.wfile.write(_PAGE)
                elif not view._viewers.acquire(blocking=False):
                    self.send_error(503, "Too many viewers")
                else:
                    with view._new:
                        view._watching += 1
                    try:
                        self._head("multipart/x-mixed-replace; boundary=frame")
                        self._stream(self.server)
                    except OSError:
                        pass  # the viewer left
                    finally:
                        with view._new:
                            view._watching -= 1
                        view._viewers.release()

            def _head(self, kind: str) -> None:
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()

            def _stream(self, server: object) -> None:
                last = view._number
                while view._server is server:
                    with view._new:
                        view._new.wait_for(lambda: view._number != last or view._server is not server, 5)
                        frame, last = view._frame, view._number
                    if frame is None:
                        continue
                    data = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 75])[1].tobytes()
                    self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                     + str(len(data)).encode() + b"\r\n\r\n" + data + b"\r\n")
                    time.sleep(1 / VIEW_FPS)

            def log_message(self, *args: object) -> None:
                pass  # the path holds the secret

        return Handler
