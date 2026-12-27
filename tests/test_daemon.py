"""Tests for how the daemon combines modes, recording, detection and alerts."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest

from hermes_cctv import cctv, delivery, permissions
from hermes_cctv.alerts import FaceSummary
from hermes_cctv.camera import CameraError
from hermes_cctv.cctv import CCTVDaemon
from hermes_cctv.presence import Presence

ROOT = Path(__file__).resolve().parent.parent
FRAME = np.zeros((480, 640, 3), np.uint8)


class FakeRecorder:
    running = True

    def __init__(self) -> None:
        self.cuts: list[tuple[float, float, str]] = []
        self.stops = 0
        self.audio = None

    def feed(self, frame: np.ndarray) -> None: ...

    def cut(self, start: float, end: float, output: Path) -> Path:
        self.cuts.append((start, end, output.name))
        return output

    def stop(self) -> None:
        self.stops += 1

    def set_audio(self, audio: list[str]) -> None:
        self.audio = audio


class FakeWorker:
    """Stands in for both the face and the person worker."""

    ready = True

    def __init__(self, result: object) -> None:
        self.result, self.begun = result, 0

    def begin(self) -> None:
        self.begun += 1

    def submit(self, frame: np.ndarray) -> None: ...
    def current(self) -> object: return self.result
    def close(self) -> None: ...


class FakeDetector:
    motion = False

    def detect(self, frame: np.ndarray) -> bool:
        return self.motion

    def reset(self) -> None: ...


@pytest.fixture
def make(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    old = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
    monkeypatch.setattr(cctv, "SEGMENT_DELAY", 0.0)
    monkeypatch.setattr(permissions, "macos_permission", lambda kind: None)
    made = []

    def build(extra: str = "", recording: str = "") -> CCTVDaemon:
        base = tmp_path.as_posix()
        (tmp_path / "config.yaml").write_text(
            f"recording: {{output_dir: {base}/clips, snapshot_dir: {base}/snaps, "
            f"history_dir: {base}/history, {recording}}}\n"
            f"hermes: {{control_file: {base}/control, events_file: {base}/events.jsonl}}\n"
            "faces: {enabled: false}\n" + extra)
        sent: list = []
        monkeypatch.setattr(delivery, "send", lambda text, media, target: sent.append((text, media)) or True)
        d = CCTVDaemon(str(tmp_path / "config.yaml"))
        d.recorder, d.detector, d.sent = FakeRecorder(), FakeDetector(), sent
        made.append(d)
        return d

    yield build
    for d in made:
        d.running = False
        d.jobs.close(2)
    for s, handler in old.items():
        signal.signal(s, handler)


@pytest.fixture
def no_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """Person detection without the optional download."""
    monkeypatch.setattr(cctv, "PersonDetector", lambda *a: None)


def _events(tmp_path: Path) -> list[dict]:
    path = tmp_path / "events.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _move(d: CCTVDaemon) -> None:
    d.detector.motion = True
    d.process(FRAME)
    d.detector.motion = False


def _finish(d: CCTVDaemon) -> None:
    d.running = False
    d._end_visit()
    d.jobs.close(5)


def test_photo_first_then_clip_with_the_same_number(make, tmp_path: Path) -> None:
    d = make()
    _move(d)
    time.sleep(0.3)
    assert len(d.sent) == 1 and Path(d.sent[0][1]).suffix == ".jpg"   # before the clip exists
    _finish(d)
    (photo, _), (clip, media) = d.sent
    assert photo.startswith("📹 Movement · ") and "\n#motion #" in photo
    assert clip == "🎬 Clip · " + photo.split(" ", 1)[1]    # same time, same tags
    assert media.suffix == ".mp4"
    saved = [e for e in _events(tmp_path) if e["type"] == "motion_clip"]
    assert len(saved) == 1 and saved[0]["notify"] is False


@pytest.mark.parametrize("send, suffixes", [("photo", [".jpg"]), ("clip", [".mp4"])])
def test_alert_send_choice(make, send: str, suffixes: list[str]) -> None:
    d = make(f"alerts: {{send: {send}}}\n")
    _move(d)
    _finish(d)
    assert [Path(m).suffix for _, m in d.sent] == suffixes


def test_person_choice_ignores_other_movement(make, no_model, tmp_path: Path) -> None:
    d = make("alerts: {on: person}\ndetect: {mode: person}\n", "mode: person")
    d.presence = FakeWorker(Presence())
    _move(d)
    assert d.visits.visit
    _finish(d)
    assert d.sent == [] and d.recorder.cuts == []


def test_person_alert_uses_the_right_picture_and_description(make, no_model) -> None:
    d = make("alerts: {on: person, send: photo}\ndetect: {mode: person}\n", "mode: person")
    d.presence = FakeWorker(Presence(2, 2, time.monotonic(), FRAME, "A courier"))
    _move(d)
    _finish(d)
    assert "🚶 Person" in d.sent[0][0] and "A courier" in d.sent[0][0]
    assert [c[2].split("_")[0] for c in d.recorder.cuts] == ["motion"]


def test_missing_model_falls_back_to_movement(make, monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(*_: object) -> None:
        raise cctv.ModelError("The yolox person model is not downloaded.")
    monkeypatch.setattr(cctv, "PersonDetector", missing)
    d = make("alerts: {on: person, send: photo}\ndetect: {mode: person}\n")
    _move(d)
    _finish(d)
    assert any("not downloaded" in text for text, _ in d.sent)
    assert any("Person" in text for text, _ in d.sent)


def test_always_keeps_history_instead_of_clips(make) -> None:
    d = make("alerts: {on: none}\n", "mode: always")
    _move(d)
    _finish(d)
    assert d.recorder.cuts == [] and d.sent == []


def test_known_person_is_quiet_and_stranger_breaks_silence(make) -> None:
    d = make("alerts: {send: photo}\n")
    d.override.set("silent")
    d.refresh_mode(force=True)
    d.faces = FakeWorker(FaceSummary(["Mum"]))
    d.visits.STRANGER_SECONDS = 0
    _move(d)
    time.sleep(0.1)
    assert d.sent == []
    d.faces.result = FaceSummary(["Mum"], 1)
    _move(d)
    _finish(d)
    assert [t.split(" ·")[0] for t, _ in d.sent] == ["⚠️ Unknown person with Mum"]


def test_failed_sending_is_left_for_the_cron_script(make, monkeypatch, tmp_path: Path) -> None:
    d = make("alerts: {send: photo}\n")
    monkeypatch.setattr(delivery, "send", lambda *a: False)
    _move(d)
    _finish(d)
    alert = next(e for e in _events(tmp_path) if e["type"] == "alert")
    assert alert["notify"] is True and Path(alert["photo"]).is_file()


def test_alerts_switched_off_send_nothing(make) -> None:
    d = make("alerts: {enabled: false}\n")
    _move(d)
    d.problem("something")
    _finish(d)
    assert d.sent == []


def test_long_visits_are_split(make) -> None:
    d = make("", "max_clip_seconds: 30")
    _move(d)
    d._part_epoch -= 31
    _move(d)
    _finish(d)
    assert len([c for c in d.recorder.cuts if c[2].startswith("motion")]) == 2
    assert len([m for _, m in d.sent if m.suffix == ".jpg"]) == 1   # still one alert


def test_microphone_never_holds_up_recording(make) -> None:
    d = make()
    quiet = permissions.MicrophoneCheck("x", command=[sys.executable, "-c", "import time; time.sleep(30)"],
                                        seconds=0.5)
    d.microphone = quiet
    d.refresh_mode(force=True)
    assert (d._sound, d.recorder.audio) == ("waiting", None)
    time.sleep(0.8)
    d.refresh_mode(force=True)
    assert d.recorder.audio is None and d.microphone is None
    good = permissions.MicrophoneCheck("x", command=[sys.executable, "-c", ""])
    time.sleep(0.5)
    d.microphone = good
    d.refresh_mode(force=True)
    assert d._sound == "on" and d.recorder.audio


class FakeCamera:
    """Yields frames; what happens after them is up to the test."""

    log: list[str] = []
    after = staticmethod(lambda opened: None)
    fail = 0

    def __init__(self, **_: object) -> None: ...

    def open(self) -> None:
        if FakeCamera.fail:
            FakeCamera.fail -= 1
            raise CameraError("Cannot open camera")
        self.log.append("open")

    def close(self) -> None:
        self.log.append("close")

    def frames(self):
        for _ in range(3):
            yield FRAME
        FakeCamera.after(self.log.count("open"))
        yield FRAME


def test_off_releases_the_camera_and_comes_back(make, monkeypatch: pytest.MonkeyPatch) -> None:
    d = make()
    FakeCamera.log = []

    def after(opened: int) -> None:
        d._next_mode_check = 0
        if opened == 1:
            d.override.set("off")
        else:
            d.running = False

    def wake(_: float) -> None:
        assert FakeCamera.log[-1] == "close"
        d.override.clear()
        d._next_mode_check = 0
    FakeCamera.after = staticmethod(after)
    monkeypatch.setattr(cctv, "Camera", FakeCamera)
    monkeypatch.setattr(cctv.time, "sleep", wake)
    d.run()
    assert FakeCamera.log == ["open", "close", "open", "close"]
    assert d.recorder.stops >= 2 and d.status.read() is None


def test_waits_for_camera_permission_instead_of_crashing(make, monkeypatch) -> None:
    d = make()
    FakeCamera.log, FakeCamera.fail = [], 3
    FakeCamera.after = staticmethod(lambda opened: setattr(d, "running", False))
    monkeypatch.setattr(cctv, "Camera", FakeCamera)
    monkeypatch.setattr(cctv, "CAMERA_RETRY_SECONDS", 0.05)
    d.run()
    assert "open" in FakeCamera.log
    assert len([t for t, _ in d.sent if "camera" in t.lower()]) == 1


def test_snap_comes_from_the_running_daemon(make, tmp_path: Path, capsys) -> None:
    import threading
    from hermes_cctv.manage import main
    d = make()
    assert main(["--config", str(tmp_path / "config.yaml"), "snap"]) == 1
    d.process(FRAME)
    d._camera_state = "on"
    d.refresh_mode(force=True)
    threading.Timer(0.4, lambda: d.refresh_mode(force=True)).start()
    capsys.readouterr()
    assert main(["--config", str(tmp_path / "config.yaml"), "snap"]) == 0
    assert Path(capsys.readouterr().out.strip()).is_file()


def test_live_reload_bad_edits_and_restart(make, tmp_path: Path) -> None:
    d = make()
    config = tmp_path / "config.yaml"
    good = config.read_text()

    def edit(extra: str, stamp: int) -> None:
        config.write_text(good + extra)
        os.utime(config, (stamp, stamp))
        d.refresh_mode(force=True)

    edit("schedule: {default: silent}\nalerts: {on: none}\n", 1000)
    assert d.mode == "silent" and d.rules.on == "none" and d.running
    edit("schedule: {default: loud}\n", 2000)
    edit("schedule: [broken\n", 3000)
    assert d.mode == "silent" and d.running
    edit("ai: {model: unused}\nlive: {port: 9000}\n", 3500)
    assert d.running   # neither is in use, so no interruption
    edit("detect: {person_model: nanodet}\n", 4000)
    assert d.restart and not d.running


def test_notify_script(tmp_path: Path) -> None:
    folder = tmp_path / ".hermes" / "cctv"
    folder.mkdir(parents=True)
    base = {"type": "motion_clip", "timestamp": "T"}
    events = [
        {**base, "clip": "/c/old.mp4"},
        {**base, "clip": "/c/muted.mp4", "notify": False},
        {**base, "clip": "/c/mum.mp4", "notify": True, "people": ["Mum"]},
        {**base, "clip": "/c/who.mp4", "notify": True, "people": ["Mum"], "unknown": 1},
        {"type": "alert", "text": "already sent", "notify": False},
        {"type": "alert", "text": "retry me", "notify": True, "photo": "/gone.jpg"},
    ]
    (folder / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    env = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path), "PYTHONIOENCODING": "utf-8"}

    def run() -> str:
        return subprocess.run([sys.executable, str(ROOT / "scripts" / "cctv-notify.py")], env=env,
                              capture_output=True, encoding="utf-8", check=True).stdout

    out = run()
    assert "muted" not in out and "already sent" not in out
    assert "retry me" in out and "gone.jpg" not in out
    assert "📹 T — old.mp4" in out and "🙂 Mum — T" in out and "⚠️ Unknown person with Mum — T" in out
    assert run() == ""


def test_hashtags_are_searchable_words() -> None:
    moment = time.mktime((2026, 12, 8, 1, 2, 3, 0, 0, -1))
    assert cctv.hashtags(moment, "known", "Mei Ling", "美玲", "42") == \
        "#known #MeiLing #美玲 #dec8 #dec8at010203"


def test_blocked_camera_message_survives_a_restart(make, tmp_path: Path) -> None:
    from hermes_cctv.view_guard import ViewEvent
    d = make("alerts: {on: none}\n")
    d._report_view(ViewEvent("blocked", FRAME), FRAME)
    d.jobs.close(3)
    assert d.sent[0][0].startswith("⚠️ Camera blocked") and d.sent[0][1].is_file()
    again = make("alerts: {on: none}\n")
    assert again.guard.blocked
    again._report_view(ViewEvent("clear", seconds=200), FRAME)
    again.jobs.close(3)
    assert "blocked for 3 min" in again.sent[0][0]
    assert again.sent[0][0].splitlines()[-1] == d.sent[0][0].splitlines()[-1]
    assert not make().guard.blocked


def test_blocked_alerts_can_be_switched_off(make) -> None:
    d = make("alerts: {blocked: false}\n")
    d.guard.blocked = True
    d.process(FRAME)
    assert not d.guard.blocked and d.sent == []
