"""Active / silent / off modes: weekly schedule plus temporary overrides.

Modes
  active — record and send alerts
  silent — record, but only send alerts that are allowed to break silence
  off    — camera released, nothing recorded
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

MODES = ("active", "silent", "off")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_DAY_GROUPS = {
    "daily": DAYS,
    "everyday": DAYS,
    "weekdays": DAYS[:5],
    "weekends": DAYS[5:],
}
_DAY_MINUTES = 24 * 60


class ScheduleError(ValueError):
    """The schedule or override is not valid."""


def parse_mode(value: Any) -> str:
    # YAML 1.1 reads a bare `off` as False.
    if value is False:
        return "off"
    mode = str(value).strip().lower()
    if mode not in MODES:
        raise ScheduleError(f"mode must be one of {', '.join(MODES)} (got {value!r})")
    return mode


def parse_time(value: Any) -> int:
    """Parse HH:MM into minutes after midnight (24:00 is allowed)."""
    # YAML 1.1 reads an unquoted 18:00 as the base-60 integer 1080.
    if isinstance(value, int) and not isinstance(value, bool) and 60 <= value <= _DAY_MINUTES:
        return value
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", str(value).strip())
    if match:
        minutes = int(match[1]) * 60 + int(match[2])
        if int(match[2]) < 60 and minutes <= _DAY_MINUTES:
            return minutes
    raise ScheduleError(f'time must be 24-hour "HH:MM" (got {value!r})')


def format_time(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def parse_days(value: Any) -> tuple[str, ...]:
    if value is None:
        return DAYS
    items = value if isinstance(value, (list, tuple)) else str(value).split(",")
    found: set[str] = set()
    for item in items:
        name = str(item).strip().lower()
        if name in _DAY_GROUPS:
            found.update(_DAY_GROUPS[name])
        elif len(name) >= 3 and name[:3] in DAYS:
            found.add(name[:3])
        else:
            raise ScheduleError(f"unknown day {item!r} (use mon..sun, weekdays, weekends, daily)")
    if not found:
        raise ScheduleError("a rule needs at least one day")
    return tuple(d for d in DAYS if d in found)


@dataclass(frozen=True)
class Rule:
    days: tuple[str, ...]
    start: int
    end: int
    mode: str

    @classmethod
    def from_dict(cls, raw: Any) -> Rule:
        if not isinstance(raw, dict):
            raise ScheduleError(f"a schedule rule must be a mapping (got {raw!r})")
        unknown = set(raw) - {"days", "from", "to", "mode"}
        if unknown:
            raise ScheduleError(f"unknown schedule rule key(s): {', '.join(map(str, unknown))}")
        missing = {"from", "to", "mode"} - set(raw)
        if missing:
            raise ScheduleError(f"schedule rule is missing: {', '.join(sorted(missing))}")
        start = parse_time(raw["from"])
        if start == _DAY_MINUTES:
            raise ScheduleError('"from" cannot be 24:00 (use 00:00)')
        return cls(parse_days(raw.get("days")), start, parse_time(raw["to"]), parse_mode(raw["mode"]))

    def to_dict(self) -> dict[str, Any]:
        return {
            "days": list(self.days),
            "from": format_time(self.start),
            "to": format_time(self.end),
            "mode": self.mode,
        }

    def matches(self, now: datetime) -> bool:
        minute = now.hour * 60 + now.minute
        today = DAYS[now.weekday()]
        if self.start < self.end:
            return today in self.days and self.start <= minute < self.end
        # Overnight (or 24h when equal): days name the day the range starts.
        yesterday = DAYS[(now.weekday() - 1) % 7]
        return (today in self.days and minute >= self.start) or (
            yesterday in self.days and minute < self.end
        )

    def __str__(self) -> str:
        days = next((g for g in ("daily", "weekdays", "weekends") if _DAY_GROUPS[g] == self.days),
                    ",".join(self.days))
        return f"{days} {format_time(self.start)}-{format_time(self.end)} {self.mode}"


class Schedule:
    """Weekly schedule. The first matching rule wins, else the default mode."""

    def __init__(self, default: Any = "active", rules: Any = None) -> None:
        self.default = parse_mode(default)
        if rules is not None and not isinstance(rules, (list, tuple)):
            raise ScheduleError("schedule.rules must be a list")
        self.rules = [r if isinstance(r, Rule) else Rule.from_dict(r) for r in rules or []]

    def mode_at(self, now: datetime) -> str:
        return next((r.mode for r in self.rules if r.matches(now)), self.default)


def parse_duration(text: str) -> int:
    """Parse 30m, 2h, 1h30m or 1d into seconds."""
    match = re.fullmatch(r"(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?", text.strip().lower().replace(" ", ""))
    if match and any(match.groups()):
        days, hours, minutes = (int(g or 0) for g in match.groups())
        seconds = days * 86400 + hours * 3600 + minutes * 60
        if 0 < seconds <= 30 * 86400:
            return seconds
    raise ScheduleError(f"duration must look like 30m, 2h, 1h30m or 1d, up to 30d (got {text!r})")


def parse_until(text: str, now: datetime | None = None) -> float:
    """Epoch time of the next HH:MM."""
    now = now or datetime.now()
    minutes = parse_time(text)
    target = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(minutes=minutes)
    if target <= now:
        target += timedelta(days=1)
    return target.timestamp()


def write_private(path: Path, text: str) -> None:
    """Atomically write a file only the owner can read."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")  # created 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class Override:
    """A mode set from chat that beats the schedule until it expires."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)

    def get(self, now: float | None = None) -> tuple[str, float | None] | None:
        """Return (mode, expiry epoch or None), or None if nothing is in force."""
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            mode = parse_mode(raw["mode"])
            until = None if raw.get("until") is None else float(raw["until"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None
        if until is not None and (time.time() if now is None else now) >= until:
            return None
        return mode, until

    def set(self, mode: str, until: float | None = None) -> None:
        write_private(self._path, json.dumps({"mode": parse_mode(mode), "until": until}))

    def clear(self) -> None:
        self._path.unlink(missing_ok=True)


def current_mode(schedule: Schedule, override: Override, control_state: str = "on",
                 now: datetime | None = None) -> str:
    """Resolve the mode in force: control file off > override > schedule."""
    if control_state == "off":
        return "off"
    now = now or datetime.now()
    active = override.get(now.timestamp())
    return active[0] if active else schedule.mode_at(now)
