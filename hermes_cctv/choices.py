"""What to detect, record and alert on: validated switches and presets."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from . import models
from .config_edit import ConfigError, apply_changes, current_settings
from .config_loader import load_config
from .schedule import write_private

BUILT_IN = {
    "basic": {"detect.mode": "motion", "recording.mode": "motion", "alerts.on": "motion",
              "alerts.send": "both"},
    "balanced": {"detect.mode": "person", "recording.mode": "always", "alerts.on": "person",
                 "alerts.send": "both"},
    "quiet": {"detect.mode": "person", "recording.mode": "always", "alerts.on": "stranger",
              "alerts.send": "photo"},
}
# What a saved preset remembers.
SAVED_KEYS = ("detect.mode", "detect.person_model", "recording.mode", "recording.audio_enabled",
              "recording.watermark", "recording.watermark_text", "alerts.on", "alerts.send",
              "alerts.cooldown_seconds", "alerts.clip_seconds")
MAX_PRESETS = 20


class NeedsModel(ConfigError):
    """The choice needs a download the user has not agreed to yet."""

    def __init__(self, group: str) -> None:
        size, purpose = models.GROUPS[group][1:]
        super().__init__(f"This needs a one-time {size} MB download ({purpose}) from {models.SOURCE}. "
                         f"It runs only on your computer. Nothing was changed.\n"
                         f"To agree, send: /cctv download {group}\nThen repeat your command.")
        self.group = group


def _enrolled(settings_path: Path) -> bool:
    folder = Path(load_config(str(settings_path)).faces.dir).expanduser()
    return any(folder.glob("*.json"))


def plan(path: Path, changes: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Complete a change so the result works, or explain what it needs."""
    before = current_settings(path)
    changes = dict(changes)
    after = {**before, **changes}
    notes: list[str] = []

    def also(key: str, value: Any, why: str) -> None:
        if after[key] != value:
            changes[key] = after[key] = value
            notes.append(why)

    people = "person" in (after["recording.mode"], after["alerts.on"])
    if people and after["detect.mode"] == "motion":
        if changes.get("detect.mode") == "motion":
            if after["recording.mode"] == "person":
                also("recording.mode", "motion", "Recording now follows movement too.")
            if after["alerts.on"] == "person":
                also("alerts.on", "motion", "Alerts now follow movement too.")
        else:
            also("detect.mode", "person", "Person detection was switched on for this.")
    if after["detect.mode"] == "person" and not models.installed(after["detect.person_model"]):
        raise NeedsModel(after["detect.person_model"])
    if after["detect.mode"] == "ai" and not (after["ai.base_url"] and after["ai.model"]):
        raise ConfigError("Set the AI server first: /cctv ai url <address>, then /cctv ai model <name>. "
                          "Nothing was changed.")
    if after["alerts.on"] == "stranger":
        if not models.installed("faces"):
            raise NeedsModel("faces")
        if not _enrolled(path):
            raise ConfigError("Everyone would be a stranger, because nobody is enrolled yet. "
                              "Start with /cctv enroll <name>. Nothing was changed.")
        also("faces.enabled", True, "Face recognition was switched on for this.")
    return changes, notes


def choose(path: Path, changes: dict[str, Any]) -> tuple[list, list[str]]:
    complete, notes = plan(path, changes)
    return apply_changes(path, complete), notes


# ── Presets ─────────────────────────────────────────────


class Presets:
    def __init__(self, file: Path) -> None:
        self._file = file

    def saved(self) -> dict[str, dict[str, Any]]:
        try:
            raw = json.loads(self._file.read_text(encoding="utf-8"))
            return {str(k): {n: v for n, v in p.items() if n in SAVED_KEYS} for k, p in raw.items()}
        except (OSError, ValueError, AttributeError):
            return {}

    def get(self, name: str) -> dict[str, Any]:
        name = name.lower()
        found = BUILT_IN.get(name) or self.saved().get(name)
        if not found:
            raise ConfigError(f"There is no preset called {name}. Available: "
                              + ", ".join([*BUILT_IN, *self.saved()]))
        return found

    def save(self, name: str, settings: dict[str, Any]) -> str:
        name = name.lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,23}", name):
            raise ConfigError("A preset name is up to 24 letters, digits, - or _.")
        if name in BUILT_IN or name in ("save", "delete", "list"):
            raise ConfigError(f"'{name}' is taken; choose another name.")
        saved = self.saved()
        if name not in saved and len(saved) >= MAX_PRESETS:
            raise ConfigError(f"You already have {MAX_PRESETS} presets; delete one first.")
        saved[name] = {k: settings[k] for k in SAVED_KEYS}
        write_private(self._file, json.dumps(saved, indent=2))
        return name

    def delete(self, name: str) -> None:
        saved = self.saved()
        if saved.pop(name.lower(), None) is None:
            raise ConfigError(f"There is no saved preset called {name}.")
        write_private(self._file, json.dumps(saved, indent=2))


def describe(values: dict[str, Any]) -> str:
    parts = [f"detect {values['detect.mode']}", f"record {values['recording.mode']}",
             f"alert on {values['alerts.on']}", f"send {values['alerts.send']}"]
    if values.get("recording.audio_enabled"):
        parts.append("with sound")
    return ", ".join(parts)
