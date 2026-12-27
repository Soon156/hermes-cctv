"""Tests for modes, weekly rules and temporary overrides."""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

import pytest

from hermes_cctv.schedule import (Override, Schedule, ScheduleError, current_mode, parse_days,
                                  parse_duration, parse_mode, parse_time, parse_until)


def _at(day: int, clock: str) -> datetime:
    """2026-06-01 is a Monday, so day 1..7 is Mon..Sun."""
    return datetime.strptime(f"2026-06-{day:02d} {clock}", "%Y-%m-%d %H:%M")


def test_same_day_rule_includes_start_and_excludes_end() -> None:
    s = Schedule("active", [{"days": "weekdays", "from": "18:00", "to": "23:00", "mode": "silent"}])
    assert s.mode_at(_at(1, "17:59")) == "active"
    assert s.mode_at(_at(1, "18:00")) == "silent"
    assert s.mode_at(_at(1, "22:59")) == "silent"
    assert s.mode_at(_at(1, "23:00")) == "active"
    assert s.mode_at(_at(6, "19:00")) == "active"


def test_overnight_rule_belongs_to_the_day_it_starts() -> None:
    s = Schedule("active", [{"days": ["sun"], "from": "22:00", "to": "07:00", "mode": "off"}])
    assert s.mode_at(_at(7, "23:00")) == "off"
    assert s.mode_at(_at(8, "06:59")) == "off"      # Monday morning, across the week end
    assert s.mode_at(_at(8, "07:00")) == "active"
    assert s.mode_at(_at(7, "06:00")) == "active"   # Sunday morning belongs to Saturday


def test_whole_day_and_first_match_wins() -> None:
    s = Schedule("active", [
        {"days": "sat", "from": "10:00", "to": "11:00", "mode": "off"},
        {"days": "sat", "from": "00:00", "to": "24:00", "mode": "silent"},
    ])
    assert s.mode_at(_at(6, "10:30")) == "off"
    assert s.mode_at(_at(6, "23:59")) == "silent"
    assert s.mode_at(_at(7, "00:00")) == "active"


def test_yaml_1_1_surprises() -> None:
    assert parse_mode(False) == "off"   # bare `off`
    assert parse_time(1080) == 1080     # bare 18:00
    assert parse_days("weekends") == ("sat", "sun")


@pytest.mark.parametrize("rule", [
    "nope",
    {"from": "18:00", "to": "19:00"},
    {"from": "25:00", "to": "26:00", "mode": "silent"},
    {"from": "18:60", "to": "19:00", "mode": "silent"},
    {"from": 7, "to": "19:00", "mode": "silent"},
    {"from": "18:00", "to": "19:00", "mode": "quiet"},
    {"days": ["someday"], "from": "18:00", "to": "19:00", "mode": "silent"},
    {"days": [], "from": "18:00", "to": "19:00", "mode": "silent"},
    {"day": "mon", "from": "18:00", "to": "19:00", "mode": "silent"},
])
def test_bad_rules_are_refused(rule: object) -> None:
    with pytest.raises(ScheduleError):
        Schedule("active", [rule])


def test_durations() -> None:
    assert parse_duration("30m") == 1800
    assert parse_duration("1h 30m") == 5400
    for bad in ("", "0m", "soon", "31d", "2"):
        with pytest.raises(ScheduleError):
            parse_duration(bad)


def test_until_rolls_to_tomorrow() -> None:
    now = _at(1, "22:00")
    assert parse_until("07:00", now) == _at(2, "07:00").timestamp()
    assert parse_until("23:00", now) == _at(1, "23:00").timestamp()


def test_override_beats_schedule_until_it_expires(tmp_path: Path) -> None:
    override = Override(tmp_path / "override.json")
    now = _at(1, "12:00")
    schedule = Schedule("active")
    override.set("silent", now.timestamp() + 60)
    assert current_mode(schedule, override, now=now) == "silent"
    assert current_mode(schedule, override, now=_at(1, "12:01")) == "active"
    override.set("off")
    assert current_mode(schedule, override, now=_at(5, "12:00")) == "off"
    override.clear()
    assert current_mode(schedule, override, now=now) == "active"
    assert current_mode(schedule, override, "off", now) == "off"


def test_damaged_override_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "override.json"
    for text in ("", "[]", "null", '{"mode": "loud"}', '{"mode": "off", "until": "x"}'):
        path.write_text(text)
        assert Override(path).get() is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_override_is_private(tmp_path: Path) -> None:
    Override(tmp_path / "o.json").set("silent")
    assert (tmp_path / "o.json").stat().st_mode & 0o077 == 0
