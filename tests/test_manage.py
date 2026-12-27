"""Tests for config edits and the management command."""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from hermes_cctv.config_edit import ConfigError, apply_changes, current_settings
from hermes_cctv.config_loader import load_config
from hermes_cctv.manage import _read_rule, main
from hermes_cctv.schedule import Schedule

CONFIG = """\
camera:
  fps: 30   # keep me
motion:
  threshold: 30
custom: {left: alone}
hermes:
  control_file: %s/control
faces:
  dir: %s/faces
"""


@pytest.fixture
def config(tmp_path: Path) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(CONFIG % (tmp_path.as_posix(), tmp_path.as_posix()))
    return path


def test_edit_keeps_comments_and_other_settings(config: Path) -> None:
    changes = apply_changes(config, {"motion.threshold": "25", "alerts.known": "always"})
    assert [(c.key, c.old, c.new) for c in changes] == [
        ("motion.threshold", 30, 25), ("alerts.known", "never", "always")]
    text = config.read_text()
    assert "# keep me" in text and "custom: {left: alone}" in text
    assert load_config(str(config)).motion.threshold == 25


def test_schedule_survives_the_daemons_yaml_reader(config: Path) -> None:
    rules = [{"days": "daily", "from": "18:00", "to": "07:00", "mode": "off"}]
    apply_changes(config, {"schedule.default": "off", "schedule.rules": rules})
    loaded = load_config(str(config)).schedule
    schedule = Schedule(loaded.default, loaded.rules)
    assert schedule.default == "off"
    assert str(schedule.rules[0]) == "daily 18:00-07:00 off"
    assert apply_changes(config, {"schedule.rules": rules}) == []


@pytest.mark.parametrize("changes", [
    {},
    {"nope.key": 1},
    {"motion.threshold": 0},
    {"motion.blur_kernel": 20},
    {"camera.fps": "fast"},
    {"faces.match_threshold": "nan"},
    {"recording.output_dir": "./clips"},
    {"alerts.known": "maybe"},
    {"schedule.rules": [{"from": "1", "to": "2", "mode": "off"}]},
])
def test_bad_values_change_nothing(config: Path, changes: dict) -> None:
    before = config.read_text()
    with pytest.raises(ConfigError):
        apply_changes(config, {**changes, "motion.min_area": 9} if changes else changes)
    assert config.read_text() == before


def test_dry_run_and_new_file(tmp_path: Path) -> None:
    path = tmp_path / "new.yaml"
    assert apply_changes(path, {"camera.fps": 20}, dry_run=True)
    assert not path.exists()
    apply_changes(path, {"camera.fps": 20})
    assert current_settings(path)["camera.fps"] == 20


def test_commands(config: Path, tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    def run(*args: str) -> tuple[int, str]:
        code = main(["--config", str(config), *args])
        captured = capsys.readouterr()
        return code, captured.out + captured.err

    assert "following the schedule" in run("mode")[1]
    assert "SILENT" in run("mode", "silent", "2h")[1]
    assert "until" in run("mode", "off", "until", "07:00")[1]
    (tmp_path / "control").write_text("off")
    assert "ACTIVE" in run("mode", "auto")[1]
    assert run("mode", "silent", "soon")[0] == 1

    changes = tmp_path / "c.json"
    changes.write_text(json.dumps({"schedule.default": "silent"}))
    assert "nothing saved" in run("config", "apply", str(changes), "--dry-run")[1]
    assert "by itself" in run("config", "apply", str(changes))[1]
    assert "by itself" in run("config", "set", "camera.fps=10")[1]
    assert run("config", "set", "camera.fps")[0] == 1
    assert "default: silent" in run("config", "show")[1]

    assert "Nobody" in run("faces", "list")[1]
    assert run("faces", "forget", "Mum") == (1, "Nobody called Mum is enrolled.\n")


def test_choices_presets_and_schedule(config: Path, tmp_path: Path, capsys, monkeypatch) -> None:
    from hermes_cctv import models
    from hermes_cctv.config_edit import current_settings
    text = config.read_text()
    if "hermes:" not in text:
        config.write_text(text + f"\nhermes: {{control_file: {tmp_path}/st/control}}\n"
                          f"faces: {{dir: {tmp_path}/nobody}}\n")

    def run(*args: str) -> tuple[int, str]:
        code = main(["--config", str(config), *args])
        out = capsys.readouterr()
        return code, out.out + out.err

    have = {"yolox": False, "nanodet": True, "faces": True}
    monkeypatch.setattr(models, "installed", lambda g, *_: have[g])
    before = config.read_text()
    code, said = run("detect", "person")
    assert code == 1 and "36 MB" in said and "/cctv download yolox" in said
    assert run("alert", "stranger")[0] == run("detect", "ai")[0] == run("live", "on")[0] == 1
    assert config.read_text() == before           # refusals change nothing

    assert run("model", "nanodet")[0] == run("alert", "person")[0] == 0
    now = current_settings(config)
    assert (now["detect.mode"], now["alerts.on"]) == ("person", "person")
    run("preset", "save", "Night")
    run("preset", "basic")
    assert current_settings(config)["detect.mode"] == "motion"
    run("preset", "night")
    assert current_settings(config)["alerts.on"] == "person"
    assert run("preset", "save", "basic")[0] == run("preset", "nope")[0] == 1

    run("schedule", "add", "weekdays", "18:00-23:00", "silent")
    code, said = run("schedule", "add", "daily", "23:00-07:00", "off")
    assert "1. weekdays 18:00-23:00 silent" in said and "2. daily" in said
    run("schedule", "remove", "1")
    assert [r["mode"] for r in current_settings(config)["schedule.rules"]] == ["off"]


def test_comments_after_the_schedule_survive(tmp_path: Path) -> None:
    config = tmp_path / "c.yaml"
    config.write_text("schedule:\n  rules: []\n  # keep me\n\n# and me\nfaces:\n  enabled: true\n")
    apply_changes(config, {"schedule.rules": [{"from": "22:00", "to": "07:00", "mode": "off"}]})
    text = config.read_text()
    assert "# keep me" in text and "# and me" in text


@pytest.mark.parametrize("words", [
    "weekdays 18:00-23:00 silent", "silent weekdays 6pm-11pm", "6pm to 11pm weekdays silent",
    "mon, tue,wed,thu,fri 6pm - 11:00pm Silent",
])
def test_schedule_words_in_any_order(words: str) -> None:
    assert _read_rule(words.split()) == {
        "days": ["mon", "tue", "wed", "thu", "fri"], "from": "18:00", "to": "23:00", "mode": "silent"}


def test_schedule_midnight_and_unclear_words() -> None:
    assert _read_rule("off 12am-12pm".split())["from"] == "00:00"
    for bad in ("weekdays silent", "weekdays 6pm silent", "weekdays 6pm-11pm", "someday 6pm-7pm off"):
        with pytest.raises(ValueError):
            _read_rule(bad.split())


@pytest.mark.parametrize("words, seconds", [
    ([], None), (["on"], None), (["on", "2h"], 7200), (["30m"], 1800), (["on", "1h", "30m"], 5400)])
def test_live_lengths(config: Path, tmp_path: Path, capsys, monkeypatch, words, seconds) -> None:
    from hermes_cctv import live
    from hermes_cctv.permissions import Status
    config.write_text(f"hermes: {{control_file: {tmp_path}/st/control}}\n")
    Status(tmp_path / "st" / "status.json").update(camera="on")
    monkeypatch.setattr(live, "lan_address", lambda: "192.168.1.5")
    assert main(["--config", str(config), "live", *(words or ["on"])]) == 0
    left = live.LiveState(tmp_path / "st" / "live.json").get()["until"]
    assert left == float("inf") if seconds is None else abs(left - time.time() - seconds) < 5
    capsys.readouterr()
    main(["--config", str(config), "live"])
    assert "http://192.168.1.5:8787/" in capsys.readouterr().out
