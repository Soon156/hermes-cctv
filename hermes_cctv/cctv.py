#!/usr/bin/env python3
"""Hermes CCTV — cross-platform camera daemon.

Recording and alerting are separate. Footage is recorded all the time into
short files; movement starts a visit, and the visit decides whether to alert
and which footage to keep as a clip.
"""
from __future__ import annotations

import json
import os
import signal
import sys
import time
import uuid
from dataclasses import fields
from pathlib import Path

import cv2
import numpy as np
import yaml

from . import delivery, permissions
from .ai import AIDetector, AIError, read_key
from .alerts import ALERT_ON, ALERT_SEND, POLICIES, AlertRules, FaceSummary, VisitTracker
from .camera import Camera, CameraError
from .config_loader import AlertsConfig, Config, load_config
from .control_reader import ControlReader
from .event_writer import EventWriter
from .faces import FaceEngine, FaceError, FaceStore, FaceWorker
from .live import LiveState, LiveView, follow_network, lan_address
from .models import ModelError
from .motion import MotionDetector
from .overlay import watermark
from .persons import PersonDetector
from .presence import Presence, PresenceWorker
from .recorder import (SegmentRecorder, audio_input, prune_saved, prune_segments, saved_name)
from .schedule import Override, Schedule, ScheduleError, current_mode, write_private
from .view_guard import ViewEvent, ViewGuard

MODE_CHECK_SECONDS = 1.0
CAMERA_WARMUP_SECONDS = 2.0   # auto-exposure settling looks like motion
CAMERA_RETRY_SECONDS = 5.0
CAMERA_FROZEN_SECONDS = 60.0
RECORD_FPS = 15
HOUSEKEEPING_SECONDS = 60.0
SPARE_SECONDS = 180           # footage kept behind the scenes when not recording always
SEGMENT_DELAY = 3.0           # time for footage to reach the disk before cutting


def _warn(message: str) -> None:
    print(f"Warning: {message}", file=sys.stderr, flush=True)


def _length(seconds: float) -> str:
    minutes = round(seconds / 60)
    if minutes < 1:
        return "less than a minute"
    hours, minutes = divmod(minutes, 60)
    return " ".join(p for p in (f"{hours} h" if hours else "", f"{minutes} min" if minutes else "") if p)


_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def hashtags(moment: float, *topics: str) -> str:
    """What it is, the day, and one tag shared by every message about this event.

    Letters and digits only, so that every chat app treats each one as a single tag.
    """
    t = time.localtime(moment)
    day = f"{_MONTHS[t.tm_mon - 1]}{t.tm_mday}"
    event = f"{day}at{t.tm_hour:02}{t.tm_min:02}{t.tm_sec:02}"
    words = ["".join(c for c in topic if c.isalnum()) for topic in topics]
    return " ".join(f"#{w}" for w in (*words, day, event) if w and not w.isdigit())


def headline(kind: str, people: list[str], unknown: int) -> str:
    names = ", ".join(people)
    if kind == "stranger":
        who = "Unknown person" if unknown <= 1 else f"{unknown} unknown people"
        return f"⚠️ {who}" + (f" with {names}" if names else "")
    if kind == "known":
        return f"🙂 {names}"
    return "🚶 Person" if kind == "person" else "📹 Movement"


class CCTVDaemon:
    """Ties camera, detection, recording, alerts and live view together."""

    def __init__(self, config_path: str = "config.yaml") -> None:
        self._config_path = Path(config_path)
        self._config_mtime = self._read_config_mtime()
        self.config = load_config(config_path)
        self.running = True
        self.restart = False   # start afresh with new settings after stopping
        self.mode = "active"
        self._next_mode_check = 0.0
        self._warmup_until = 0.0
        self._frame_at: float | None = None
        self._problems: dict[str, float] = {}

        hermes, r = self.config.hermes, self.config.recording
        self.state_dir = Path(hermes.control_file).expanduser().parent
        self.control = ControlReader(hermes.control_file)
        self.events = EventWriter(hermes.events_file)
        self.override = Override(self.state_dir / "override.json")
        self.status = permissions.Status(self.state_dir / "status.json")
        self.live_state = LiveState(self.state_dir / "live.json")
        self.live = LiveView()
        self.jobs = delivery.Jobs(workers=3)
        self.clips = Path(r.output_dir).expanduser()
        self.photos = Path(r.snapshot_dir).expanduser()

        self.schedule = Schedule()
        self.alerts = AlertsConfig()
        self.rules = AlertRules()
        self._apply_policies(self.config)

        self.detector = self._build_detector()
        self.recorder: SegmentRecorder | None = None   # needs the real frame size
        self.microphone: permissions.MicrophoneCheck | None = None
        self.faces = self._build_faces()
        self.presence = self._build_presence()
        self.visits = VisitTracker(float(r.post_motion_padding), float(self.alerts.cooldown_seconds))
        self._restore_quiet_time()
        self.guard = ViewGuard()
        self._restore_blocked()
        self._visit_epoch = 0.0     # wall-clock start of the visit
        self._part_epoch = 0.0      # and of the clip being collected
        self._keep_from: dict[str, float] = {}  # footage that waiting jobs still need

        signal.signal(signal.SIGINT, self._handle_signal)
        signal.signal(signal.SIGTERM, self._handle_signal)

    def _restore_quiet_time(self) -> None:
        """A restart must not repeat an alert that was just sent."""
        try:
            raw = json.loads((self.state_dir / "last_alert.json").read_text(encoding="utf-8"))
            away = time.time() - float(raw.pop("saved"))
            if away >= 0:
                self.visits.restore(time.monotonic(), {k: float(v) + away for k, v in raw.items()})
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass

    def _save_quiet_time(self) -> None:
        try:
            write_private(self.state_dir / "last_alert.json", json.dumps(
                {**self.visits.quiet_state(time.monotonic()), "saved": time.time()}))
        except OSError:
            pass

    def _restore_blocked(self) -> None:
        """After a restart, don't repeat the warning, but do say when it clears."""
        try:
            since = float(json.loads((self.state_dir / "blocked.json").read_text(encoding="utf-8"))["since"])
            self.guard.blocked = True
            self.guard.blocked_at = time.monotonic() - max(0.0, time.time() - since)
        except (OSError, ValueError, KeyError, TypeError):
            pass

    # ── Construction ────────────────────────────────────

    def _build_detector(self) -> MotionDetector:
        m = self.config.motion
        return MotionDetector(threshold=m.threshold, min_area=m.min_area, blur_kernel=m.blur_kernel,
                              dilate_iterations=m.dilate_iterations, confirm_frames=m.confirm_frames)

    def _build_faces(self) -> FaceWorker | None:
        f = self.config.faces
        if not f.enabled:
            return None
        try:
            return FaceWorker(FaceEngine(), FaceStore(f.dir), float(f.match_threshold),
                              int(f.min_face_size), max(0.1, float(f.sample_fps)))
        except (FaceError, TypeError, ValueError) as e:
            _warn(f"face recognition is off: {e}")
            return None

    def _build_presence(self) -> PresenceWorker | None:
        d, a = self.config.detect, self.config.ai
        if d.mode == "motion":
            return None
        local = ai = None
        try:
            local = PersonDetector(d.person_model, float(d.confidence))
        except (ModelError, KeyError) as e:
            if d.mode == "person":
                self.problem(f"{e} CCTV is using plain motion until it is.")
                return None
        if d.mode == "ai":
            try:
                ai = AIDetector(a.base_url, a.model, read_key(self.state_dir), int(a.max_per_hour))
            except (AIError, ValueError) as e:
                self.problem(f"AI detection is off: {e}")
                if local is None:
                    return None
        return PresenceWorker(local, ai, max(1.0, float(a.interval_seconds)), self.problem)

    def _build_recorder(self, frame: np.ndarray) -> SegmentRecorder:
        r = self.config.recording
        if r.audio_enabled:
            self.microphone = permissions.MicrophoneCheck(str(r.audio_device))
        return SegmentRecorder(r.history_dir, frame.shape[1], frame.shape[0],
                               min(RECORD_FPS, int(self.config.camera.fps)), int(r.bitrate_kbps),
                               on_problem=self.problem)

    # ── Settings that can change while running ──────────

    def _read_config_mtime(self) -> int:
        try:
            return self._config_path.stat().st_mtime_ns
        except OSError:
            return 0

    def _apply_policies(self, config: Config) -> None:
        """Adopt schedule and alert rules, keeping the old ones if invalid."""
        try:
            self.schedule = Schedule(config.schedule.default, config.schedule.rules)
        except ScheduleError as e:
            _warn(f"schedule ignored: {e}")
        a = config.alerts
        if (all(p in POLICIES for p in (a.known, a.unknown, a.no_face))
                and a.on in ALERT_ON and a.send in ALERT_SEND):
            self.alerts = a
            self.rules = AlertRules(a.on, a.known, a.unknown, a.no_face, bool(a.enabled))
            if hasattr(self, "visits"):
                self.visits.cooldown_seconds = float(a.cooldown_seconds)
        else:
            _warn("alert rules ignored: one of them is not a valid choice")

    def _reload_policies(self) -> None:
        mtime = self._read_config_mtime()
        if mtime == self._config_mtime:
            return
        self._config_mtime = mtime
        try:
            fresh = load_config(str(self._config_path))
            self._apply_policies(fresh)
            print("Reloaded schedule and alert rules", flush=True)
            unaffected = {"schedule", "alerts", "live"}
            if fresh.detect.mode != "ai" and self.config.detect.mode != "ai":
                unaffected.add("ai")
            if any(getattr(fresh, s.name) != getattr(self.config, s.name) for s in fields(Config)
                   if s.name not in unaffected):
                print("Other settings changed; restarting", flush=True)
                self.restart, self.running = True, False
        except (OSError, yaml.YAMLError, AttributeError, TypeError, ValueError) as e:
            _warn(f"config change ignored: {e}")

    def refresh_mode(self, force: bool = False) -> None:
        """Re-read the switches about once a second."""
        now = time.monotonic()
        if not force and now < self._next_mode_check:
            return
        self._next_mode_check = now + MODE_CHECK_SECONDS
        self._reload_policies()
        mode = current_mode(self.schedule, self.override, self.control.read())
        wanted = self.live_state.get() if mode != "off" else None
        self.live.sync(follow_network(wanted, lan_address()) if wanted else None)
        if mode != self.mode:
            if mode == "off":
                self._end_visit()
            print(f"Mode: {self.mode} → {mode}", flush=True)
            self.mode = mode
        self._check_sound()
        self._answer_snap()
        self.status.update(mode=mode, camera="off" if mode == "off" else self._camera_state,
                           recording=bool(self.recorder and self.recorder.running), sound=self._sound,
                           blocked=self.guard.blocked)

    _camera_state = "starting"
    _sound = "off"
    _shown: np.ndarray | None = None

    def _answer_snap(self) -> None:
        """Save the current picture when `manage snap` asks for it."""
        request = self.state_dir / "snap.request"
        if self._shown is None or not request.exists():
            return
        try:
            name = Path(request.read_text(encoding="utf-8")).name
            request.unlink()
            self.photos.mkdir(parents=True, exist_ok=True)
            part = self.photos / f".{name}"
            if cv2.imwrite(str(part), self._shown, [cv2.IMWRITE_JPEG_QUALITY, 90]):
                os.replace(part, self.photos / name)
        except (OSError, cv2.error) as e:
            _warn(f"picture not saved: {e}")

    def _check_sound(self) -> None:
        if self.microphone is None or self.recorder is None:
            return
        self._sound = self.microphone.state
        if self.microphone.state == permissions.ALLOWED:
            self.recorder.set_audio(audio_input(str(self.config.recording.audio_device)))
            self._sound, self.microphone = "on", None
        elif self.microphone.state == permissions.DENIED:
            self.microphone = None
            self.problem("Recording without sound. " + permissions.advice("microphone"))

    # ── Telling the user ────────────────────────────────

    def problem(self, message: str) -> None:
        """Report trouble once an hour at most."""
        _warn(message)
        now = time.monotonic()
        if now - self._problems.get(message, -1e9) < 3600:
            return
        self._problems[message] = now
        if "microphone" in message.lower():
            self._sound = "not working"
        self.jobs.add(lambda: self._send(f"🔧 CCTV: {message}", None, "health", message=message))

    def _send(self, text: str, media: Path | None, kind: str, **details: object) -> None:
        if not self.rules.enabled:
            self.events.write(kind, False, **details)
            return
        sent = delivery.send(text, media, delivery.resolve_target(str(self.alerts.send_to)))
        # If sending failed the cron script picks the event up within a minute.
        self.events.write(kind, not sent, text=text, sent=sent, **details)

    # ── Frames ──────────────────────────────────────────

    def _handle_signal(self, signum: int, frame: object) -> None:
        print(f"\nReceived signal {signum}, shutting down...", flush=True)
        self.running = False

    def process(self, frame: np.ndarray) -> None:
        """Run one frame through recording, detection and alerts."""
        r = self.config.recording
        shown = watermark(frame, str(r.watermark_text)) if r.watermark else frame
        if self.recorder is None:
            self.recorder = self._build_recorder(frame)
        self.recorder.feed(shown)
        self._shown = shown
        self.live.show(shown)

        now = time.monotonic()
        if now < self._warmup_until:
            return
        self._check_view(now, frame, shown)
        motion = self.detector.detect(frame)
        if self.visits.visit is None:
            if not motion:
                return
            self.visits.begin(now)
            self._visit_epoch = self._part_epoch = time.time()
            for worker in (self.faces, self.presence):
                if worker:
                    worker.begin()
        if self.faces:
            self.faces.submit(frame)
        if self.presence:
            self.presence.submit(frame)

        presence = self.presence.current() if self.presence else Presence()
        faces = self.faces.current() if self.faces else FaceSummary()
        # Without a working detector, movement is all there is to go on.
        person = presence.confirmed or (self.presence is None and self.config.detect.mode != "motion")
        still_there = presence.confirmed and now - presence.seen_at < 5
        going = self.visits.observe(now, motion or still_there, person, faces)
        kind = self.visits.alert(now, self.mode, self.rules, bool(self.faces and self.faces.ready))
        if kind:
            self._alert(kind, frame, presence)
        longest = float(r.max_clip_seconds) or 3600.0
        if not going:
            self._end_visit()
        elif time.time() - self._part_epoch >= longest:
            self._save_part(person)
            if self.faces:
                self.faces.begin()

    def _check_view(self, now: float, frame: np.ndarray, shown: np.ndarray) -> None:
        if not self.alerts.blocked:
            if self.guard.blocked:      # switched off meanwhile: forget it quietly
                self.guard = ViewGuard()
                (self.state_dir / "blocked.json").unlink(missing_ok=True)
            return
        event = self.guard.check(now, frame, shown)
        if event:
            self._report_view(event, shown)

    def _report_view(self, event: ViewEvent, shown: np.ndarray) -> None:
        moment, clock = time.time(), time.strftime("%H:%M:%S")
        print(f"Camera view: {event.kind}", flush=True)
        file = self.state_dir / "blocked.json"
        picture, began = shown, moment
        if event.kind == "blocked":
            text, picture = f"⚠️ Camera blocked · {clock}", event.picture
            if picture is not None:
                text += "\nThis is the last clear picture before it was covered."
            text += "\nYou'll get one message when it is clear again."
        elif event.kind == "clear":
            text = f"✅ Camera clear again · {clock} · blocked for {_length(event.seconds)}"
            try:    # the same tag as the warning it answers
                began = float(json.loads(file.read_text(encoding="utf-8"))["since"])
            except (OSError, ValueError, KeyError, TypeError):
                pass
        else:
            text = (f"⚠️ Camera moved · {clock}\nIt now sees this. If that was you, there is nothing to do.")
        text += "\n" + hashtags(began, "camera", "moved" if event.kind == "moved" else "blocked")
        try:
            if event.kind == "blocked":
                write_private(file, json.dumps({"since": moment}))
            elif event.kind == "clear":
                file.unlink(missing_ok=True)
        except OSError:
            pass
        photo = self.photos / saved_name("view", moment, ".jpg")

        def send() -> None:
            saved = False
            if picture is not None:
                photo.parent.mkdir(parents=True, exist_ok=True)
                saved = cv2.imwrite(str(photo), picture, [cv2.IMWRITE_JPEG_QUALITY, 88])
            self._send(text, photo if saved else None, "alert", seen=event.kind,
                       photo=str(photo) if saved else "")
        self.jobs.add(send)

    # ── Alerts and clips ────────────────────────────────

    def _alert(self, kind: str, frame: np.ndarray, presence: Presence) -> None:
        visit, a, r = self.visits.visit, self.alerts, self.config.recording
        self._save_quiet_time()
        people = sorted(visit.people)
        moment = time.time()
        what, clock = headline(kind, people, visit.unknown), time.strftime("%H:%M:%S", time.localtime(moment))
        tags = hashtags(moment, kind, *people)
        text = f"{what} · {clock}"
        if presence.description:
            text += f"\n{presence.description}"
        text += f"\n{tags}"
        print(f"Alert: {kind} {tags}", flush=True)
        details = {"tags": tags, "seen": kind, "people": people, "description": presence.description}

        if a.send in ("photo", "both"):
            best = presence.frame if presence.frame is not None else frame
            picture = watermark(best, str(r.watermark_text)) if r.watermark else best
            photo = self.photos / saved_name("alert", moment, ".jpg")

            def send_photo() -> None:
                photo.parent.mkdir(parents=True, exist_ok=True)
                saved = cv2.imwrite(str(photo), picture, [cv2.IMWRITE_JPEG_QUALITY, 88])
                self._send(text, photo if saved else None, "alert", photo=str(photo), **details)
            self.jobs.add(send_photo)

        if a.send in ("clip", "both"):
            # Begin with the moment the visit started if that is recent enough.
            start = max(self._visit_epoch, moment - 5) - float(r.pre_motion_buffer)
            end = start + float(a.clip_seconds)
            clip = self.clips / saved_name("alert", moment, ".mp4")
            key = uuid.uuid4().hex
            self._keep_from[key] = start

            def send_clip() -> None:
                try:
                    made = self.recorder.cut(start, end, clip)
                finally:
                    self._keep_from.pop(key, None)
                if made:
                    caption = f"🎬 Clip · {what.split(' ', 1)[1]} · {clock}\n{tags}" if a.send == "both" else text
                    self._send(caption, made, "alert", clip=str(made), **details)
                elif a.send == "clip":
                    self._send(f"{text}\n(The clip could not be saved.)", None, "alert", **details)
            self.jobs.add(send_clip, max(0.0, end - moment) + SEGMENT_DELAY)

    def _save_part(self, person: bool) -> None:
        """Keep the visit so far as a clip, when the recording choice asks for one."""
        start, self._part_epoch = self._part_epoch, time.time()
        end, r, visit = self._part_epoch, self.config.recording, self.visits.visit
        wanted = r.mode == "motion" or (r.mode == "person" and (person or visit.person_at is not None))
        if not wanted or self.recorder is None:
            return
        begin = start - float(r.pre_motion_buffer)
        clip = self.clips / saved_name("motion", start, ".mp4")
        key, mode = uuid.uuid4().hex, self.mode
        people, unknown = sorted(visit.people), visit.unknown
        self._keep_from[key] = begin

        def save() -> None:
            try:
                made = self.recorder.cut(begin, end, clip)
            finally:
                self._keep_from.pop(key, None)
            if made:
                self.events.write_motion_clip(str(made), mode=mode, people=people, unknown=unknown,
                                              notify=False)
            else:
                _warn(f"no footage could be saved for {clip.name}")
        self.jobs.add(save, SEGMENT_DELAY)

    def _end_visit(self) -> None:
        if self.visits.visit:
            self._save_part(False)
            self.visits.end()
        self.detector.reset()

    # ── Housekeeping ────────────────────────────────────

    def _housekeeping(self) -> None:
        if not self.running:
            return
        self.jobs.add(self._housekeeping, HOUSEKEEPING_SECONDS)
        r = self.config.recording
        needed = [*self._keep_from.values()]
        if self.visits.visit and r.mode != "always":
            needed.append(self._part_epoch - float(r.pre_motion_buffer))
        prune_segments(Path(r.history_dir).expanduser(), None if r.mode == "always" else SPARE_SECONDS,
                       int(float(r.history_gb) * 1e9), int(float(r.min_free_gb) * 1e9),
                       min(needed, default=None))
        prune_saved([self.clips, self.photos], float(r.keep_days), int(r.max_storage_mb) * 1024 * 1024)

    def _watchdog(self) -> None:
        """A camera driver can hang inside a read, where nothing else can notice."""
        if not self.running:
            return
        self.jobs.add(self._watchdog, 10)
        if self._frame_at is None or time.monotonic() - self._frame_at < CAMERA_FROZEN_SECONDS:
            return
        _warn("the camera froze; exiting so the service can restart it")
        self._send("🔧 CCTV: The camera froze, so CCTV is restarting.", None, "health",
                   message="camera froze")
        os._exit(75)

    # ── Main loop ───────────────────────────────────────

    def _watch(self, camera: Camera) -> bool:
        """Process frames until stopped or switched off. False if the camera died."""
        permission = permissions.macos_permission("camera")
        if permission and permission != permissions.ALLOWED:
            self._camera_state = permission
            self.status.update(camera=permission)
        camera.open()  # on macOS this is what asks for permission
        self.detector.reset()
        self.guard.restart()
        self._warmup_until = time.monotonic() + CAMERA_WARMUP_SECONDS
        print("Camera opened. Watching...", flush=True)
        try:
            for frame in camera.frames():
                self._frame_at = time.monotonic()
                self._camera_state = "on"
                self.refresh_mode()
                if not self.running or self.mode == "off":
                    return True
                self.process(frame)
        finally:
            self._frame_at = self._shown = None
            self._end_visit()
            camera.close()
            if self.recorder:
                self.recorder.stop()
        return False

    def run(self) -> None:
        """Main daemon loop."""
        c, r, d = self.config.camera, self.config.recording, self.config.detect
        camera = Camera(device_id=c.device_id, width=c.width, height=c.height, fps=c.fps)
        print("Hermes CCTV starting...")
        print(f"  Camera: device {c.device_id}, {c.width}x{c.height} @ {c.fps}fps")
        print(f"  Detect: {d.mode}; record: {r.mode}; alert on: {self.alerts.on}; send: {self.alerts.send}")
        print(f"  Clips: {self.clips}   History: {r.history_dir}")
        print(f"  Face recognition: {'ready' if self.faces else 'off'}", flush=True)
        self.jobs.add(self._housekeeping)
        self.jobs.add(self._watchdog, 10)

        failures = 0
        try:
            self.refresh_mode(force=True)
            while self.running:
                if self.mode == "off":
                    time.sleep(0.5)
                    self.refresh_mode()
                    continue
                try:
                    healthy = self._watch(camera)
                except CameraError as e:
                    camera.close()
                    _warn(str(e))
                    healthy = False
                if healthy:
                    failures = 0
                    continue
                failures += 1
                self._camera_state = permissions.macos_permission("camera") or "not working"
                if self._camera_state == permissions.ALLOWED:
                    self._camera_state = "not working"
                if failures == 3:
                    self.problem("The camera isn't available. " + permissions.advice("camera"))
                self._pause(CAMERA_RETRY_SECONDS)
        finally:
            self.running = False
            self.live.close()
            if self.recorder:
                self.recorder.stop()
            self.jobs.close()
            if self.faces:
                self.faces.close()
            self.status.clear()
            print("CCTV daemon stopped.", flush=True)

    def _pause(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while self.running and self.mode != "off" and time.monotonic() < end:
            time.sleep(0.25)
            self.refresh_mode()


def main() -> None:
    daemon = CCTVDaemon()
    daemon.run()
    if daemon.restart:
        # Same process, so permission and the service manager are unaffected.
        os.execv(sys.executable, [sys.executable, "-m", "hermes_cctv.cctv"])


if __name__ == "__main__":
    main()
