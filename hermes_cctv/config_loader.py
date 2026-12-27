"""Load and validate CCTV configuration from YAML."""
from __future__ import annotations

import os
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

import yaml


@dataclass
class CameraConfig:
    device_id: int = 0
    width: int = 640
    height: int = 480
    fps: int = 15


@dataclass
class MotionConfig:
    enabled: bool = True
    threshold: int = 30
    min_area: int = 2500
    blur_kernel: int = 21
    dilate_iterations: int = 2
    confirm_frames: int = 3
    notify_cooldown_seconds: int = 30  # min gap between trigger notifications


@dataclass
class RecordingConfig:
    output_dir: str = "~/hermes-cctv/clips"
    snapshot_dir: str = "~/hermes-cctv/snapshots"
    pre_motion_buffer: int = 2
    post_motion_padding: int = 15  # seconds of no-motion before finalizing clip
    codec: str = "h264"            # h264 (H.264/AVC), hevc (H.265/HEVC), vp9, av1
    max_clip_seconds: int = 300
    max_storage_mb: int = 2000     # saved clips and photos
    audio_enabled: bool = False
    audio_device: str = ":1"       # AVFoundation index (":mic_idx") or name
    mode: str = "motion"           # always | motion | person
    history_dir: str = "~/hermes-cctv/history"
    history_gb: float = 20.0       # continuous footage; oldest is overwritten
    keep_days: int = 30            # saved clips and photos
    min_free_gb: float = 5.0       # history shrinks before the disk gets this full
    bitrate_kbps: int = 1000
    watermark: bool = False        # date and time on the picture
    watermark_text: str = ""       # optional words before the time


@dataclass
class DetectConfig:
    mode: str = "motion"           # motion | person | ai
    person_model: str = "yolox"    # yolox | nanodet
    confidence: float = 0.4


@dataclass
class AIConfig:
    """An OpenAI-compatible server. Its key is kept outside this file."""

    base_url: str = ""
    model: str = ""
    interval_seconds: float = 5.0
    max_per_hour: int = 120


@dataclass
class LiveConfig:
    port: int = 8787


@dataclass
class HermesConfig:
    control_file: str = "~/.hermes/cctv/control"
    events_file: str = "~/.hermes/cctv/events.jsonl"


@dataclass
class ScheduleConfig:
    default: Any = "active"        # active | silent | off (validated by Schedule)
    rules: list = field(default_factory=list)


@dataclass
class FacesConfig:
    enabled: bool = True           # does nothing until someone is enrolled
    match_threshold: float = 0.40  # cosine similarity; higher = stricter
    sample_fps: float = 2.0        # frames checked per second while recording
    min_face_size: int = 60        # px; smaller faces are ignored
    dir: str = "~/.hermes/cctv/faces"


@dataclass
class AlertsConfig:
    """Each is always | schedule | never."""

    known: str = "never"
    unknown: str = "always"
    no_face: str = "schedule"
    enabled: bool = True
    on: str = "motion"             # motion | person | stranger | none
    send: str = "both"             # photo | clip | both
    cooldown_seconds: int = 300
    clip_seconds: int = 15
    blocked: bool = True           # the camera was covered or moved
    send_to: str = "auto"          # a Hermes target such as telegram or discord:#home


@dataclass
class Config:
    camera: CameraConfig = field(default_factory=CameraConfig)
    motion: MotionConfig = field(default_factory=MotionConfig)
    recording: RecordingConfig = field(default_factory=RecordingConfig)
    hermes: HermesConfig = field(default_factory=HermesConfig)
    schedule: ScheduleConfig = field(default_factory=ScheduleConfig)
    faces: FacesConfig = field(default_factory=FacesConfig)
    alerts: AlertsConfig = field(default_factory=AlertsConfig)
    detect: DetectConfig = field(default_factory=DetectConfig)
    ai: AIConfig = field(default_factory=AIConfig)
    live: LiveConfig = field(default_factory=LiveConfig)


def _expand_path(path: str) -> str:
    """Expand ~ to user home directory."""
    return str(Path(path).expanduser())


_PATHS = {"output_dir", "snapshot_dir", "history_dir", "control_file", "events_file", "dir"}


def load_config(path: str = "config.yaml") -> Config:
    """Load configuration from a YAML file, applying defaults for missing keys."""
    config = Config()
    raw: dict[Any, Any] = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
    for section in fields(config):
        target = getattr(config, section.name)
        # YAML 1.1 reads a bare `on` as True, so `alerts: {on: person}` needs this.
        given = {"on" if key is True else key: value
                 for key, value in (raw.get(section.name) or {}).items()}
        for item in fields(target):
            if item.name in given:
                setattr(target, item.name, given[item.name])
            if item.name in _PATHS:
                setattr(target, item.name, _expand_path(getattr(target, item.name)))
    if config.schedule.rules is None:
        config.schedule.rules = []
    return config
