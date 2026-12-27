"""Validated edits to config.yaml that keep comments and unrelated settings."""
from __future__ import annotations

import io
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedSeq
from ruamel.yaml.error import YAMLError
from ruamel.yaml.scalarstring import DoubleQuotedScalarString

from .ai import check_url
from .alerts import ALERT_ON, ALERT_SEND, POLICIES
from .config_loader import load_config
from .models import PERSON_MODELS
from .schedule import Schedule, ScheduleError, parse_mode


class ConfigError(ValueError):
    """A setting or value was refused; the message is user-facing."""


def _integer(low: int, high: int) -> Callable[[Any], int]:
    def check(value: Any) -> int:
        try:
            number = int(str(value).strip())
        except ValueError:
            raise ConfigError(f"must be a whole number (got {value!r})") from None
        if isinstance(value, bool) or not low <= number <= high:
            raise ConfigError(f"must be between {low} and {high} (got {value!r})")
        return number
    return check


def _number(low: float, high: float) -> Callable[[Any], float]:
    def check(value: Any) -> float:
        try:
            number = float(str(value).strip())
        except ValueError:
            raise ConfigError(f"must be a number (got {value!r})") from None
        if not low <= number <= high:  # also refuses NaN
            raise ConfigError(f"must be between {low} and {high} (got {value!r})")
        return number
    return check


def _boolean(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("true", "yes", "on"):
        return True
    if text in ("false", "no", "off"):
        return False
    raise ConfigError(f"must be true or false (got {value!r})")


def _choice(options: tuple[str, ...]) -> Callable[[Any], str]:
    def check(value: Any) -> str:
        text = str(value).strip().lower()
        if text not in options:
            raise ConfigError(f"must be one of {', '.join(options)} (got {value!r})")
        return text
    return check


def _folder(value: Any) -> str:
    text = str(value).strip()
    if "\n" in text or not (text.startswith("~/") or Path(text).is_absolute()):
        raise ConfigError(f"must be an absolute path or start with ~/ (got {value!r})")
    return text


def _odd(value: Any) -> int:
    number = _integer(1, 99)(value)
    if number % 2 == 0:
        raise ConfigError(f"must be an odd number (got {value!r})")
    return number


def _text(value: Any) -> str:
    text = str(value)
    if "\n" in text or len(text) > 200:
        raise ConfigError("must be a single short line")
    return text


def _url(value: Any) -> str:
    if not str(value).strip():
        return ""
    try:
        return check_url(value)
    except ValueError as e:
        raise ConfigError(str(e)) from None


def _label(value: Any) -> str:
    text = " ".join(str(value).split())
    # The picture font only has basic letters.
    if len(text) > 40 or not (text.isascii() and text.isprintable()):
        raise ConfigError("must be up to 40 plain English letters, digits or symbols")
    return text


def _target(value: Any) -> str:
    text = str(value).strip()
    if text.startswith("-") or not text or len(text) > 100 or any(c.isspace() for c in text):
        raise ConfigError("must be auto, or a Hermes target such as telegram or discord:#home")
    return text


def _rules(value: Any) -> list[dict[str, Any]]:
    return [rule.to_dict() for rule in Schedule(rules=value).rules]


SETTINGS: dict[str, Callable[[Any], Any]] = {
    "camera.device_id": _integer(0, 63),
    "camera.width": _integer(160, 7680),
    "camera.height": _integer(120, 4320),
    "camera.fps": _integer(1, 120),
    "motion.threshold": _integer(1, 255),
    "motion.min_area": _integer(1, 10_000_000),
    "motion.blur_kernel": _odd,
    "motion.dilate_iterations": _integer(0, 20),
    "motion.confirm_frames": _integer(1, 120),
    "recording.output_dir": _folder,
    "recording.snapshot_dir": _folder,
    "recording.pre_motion_buffer": _integer(0, 30),
    "recording.post_motion_padding": _integer(0, 600),
    "recording.max_clip_seconds": _integer(0, 86400),
    "recording.max_storage_mb": _integer(0, 100_000_000),
    "recording.audio_enabled": _boolean,
    "recording.audio_device": _text,
    "recording.mode": _choice(("always", "motion", "person")),
    "recording.history_dir": _folder,
    "recording.history_gb": _number(0.5, 100_000),
    "recording.keep_days": _integer(0, 3650),
    "recording.min_free_gb": _number(1, 10_000),
    "recording.bitrate_kbps": _integer(200, 20_000),
    "recording.watermark": _boolean,
    "recording.watermark_text": _label,
    "detect.mode": _choice(("motion", "person", "ai")),
    "detect.person_model": _choice(PERSON_MODELS),
    "detect.confidence": _number(0.1, 0.95),
    "ai.base_url": _url,
    "ai.model": _text,
    "ai.interval_seconds": _number(1, 300),
    "ai.max_per_hour": _integer(1, 3600),
    "live.port": _integer(1024, 65535),
    "schedule.default": parse_mode,
    "schedule.rules": _rules,
    "faces.enabled": _boolean,
    "faces.match_threshold": _number(0.2, 0.9),
    "faces.sample_fps": _number(0.2, 10),
    "faces.min_face_size": _integer(20, 1000),
    "alerts.known": _choice(POLICIES),
    "alerts.unknown": _choice(POLICIES),
    "alerts.no_face": _choice(POLICIES),
    "alerts.enabled": _boolean,
    "alerts.blocked": _boolean,
    "alerts.on": _choice(ALERT_ON),
    "alerts.send": _choice(ALERT_SEND),
    "alerts.cooldown_seconds": _integer(0, 86400),
    "alerts.clip_seconds": _integer(5, 60),
    "alerts.send_to": _target,
}


@dataclass
class Change:
    key: str
    old: Any
    new: Any


def current_settings(path: str | Path) -> dict[str, Any]:
    """Every editable setting with the value the daemon would use."""
    config = load_config(str(path))
    values = {}
    for key, check in SETTINGS.items():
        section, name = key.split(".")
        value = getattr(getattr(config, section), name)
        try:
            values[key] = check(value)
        except ValueError:
            values[key] = value  # show a hand-edited bad value as it is
    return values


def validate(changes: dict[str, Any]) -> dict[str, Any]:
    """Check every change, reporting all problems together."""
    if not isinstance(changes, dict) or not changes:
        raise ConfigError("No settings were given.")
    clean, problems = {}, []
    for key, value in changes.items():
        if key not in SETTINGS:
            problems.append(f"{key}: unknown setting")
            continue
        try:
            clean[key] = SETTINGS[key](value)
        except (ConfigError, ScheduleError) as e:
            problems.append(f"{key}: {e}")
    if problems:
        raise ConfigError("; ".join(problems))
    return clean


def _yaml_value(key: str, value: Any) -> Any:
    # Quote what YAML 1.1 readers would otherwise turn into False or a number.
    if key == "schedule.default":
        return DoubleQuotedScalarString(value)
    if key == "schedule.rules":
        # One-line style, or the comments that follow the list are lost.
        rules = CommentedSeq()
        rules.fa.set_flow_style()
        for rule in value:
            rules.append({**rule, "mode": DoubleQuotedScalarString(rule["mode"]),
                          "from": DoubleQuotedScalarString(rule["from"]),
                          "to": DoubleQuotedScalarString(rule["to"])})
        return rules
    # A model called "123" or text like "off" must stay text.
    return DoubleQuotedScalarString(value) if isinstance(value, str) else value


def apply_changes(path: str | Path, changes: dict[str, Any], dry_run: bool = False) -> list[Change]:
    """Validate, then write atomically. Returns only what actually changed."""
    path = Path(path)
    clean = validate(changes)
    before = current_settings(path)
    diff = [Change(k, before[k], v) for k, v in clean.items() if before[k] != v]
    if dry_run or not diff:
        return diff

    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.width = 4096
    try:
        document = yaml.load(path.read_text(encoding="utf-8")) if path.exists() else None
    except YAMLError as e:
        raise ConfigError(f"config.yaml is not valid YAML: {e}") from e
    if document is None:
        document = yaml.load("{}")
        document.fa.set_block_style()
    for change in diff:
        section, name = change.key.split(".")
        if document.get(section) is None:
            document[section] = {}
        block = document[section]
        # A hand-written bare `on:` key is the boolean True to some YAML readers.
        block[True if name not in block and True in block and name == "on" else name] = _yaml_value(
            change.key, change.new)

    buffer = io.StringIO()
    yaml.dump(document, buffer)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".config.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(buffer.getvalue())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return diff
