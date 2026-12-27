"""Tests for the gateway plugin's command routing."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

SOURCE = Path(__file__).resolve().parent.parent / "plugins" / "hermes-cctv" / "__init__.py"


@pytest.fixture
def plugin():
    spec = importlib.util.spec_from_file_location("cctv_plugin", SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_setup_and_enroll_go_to_the_agent(plugin) -> None:
    def rewrite(text: str):
        return plugin._hand_to_agent(event=SimpleNamespace(text=text), gateway=None)

    assert "Interactive Setup" in rewrite("/cctv setup")["text"]
    assert "Mei Ling" in rewrite("/cctv@my_bot Enroll Mei Ling")["text"]
    assert "Ask me" in rewrite("/cctv enroll")["text"]
    for text in ("/cctv status", "/cctv setups", "please /cctv setup", "", None):
        assert rewrite(text) is None


def test_routing_keeps_name_case(plugin, monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(plugin, "_manage", lambda *a: calls.append(a) or "ok")
    for text in ("silent 2h", "OFF until 07:00", "auto", "forget Mei Ling", "faces", "config",
                 "alert_send photo", "schedule add daily 22:00-07:00 silent", "watermark Front Door",
                 "live on 1h", "blocked off", "notify-off"):
        plugin._handle_cctv(text)
    assert calls == [("mode", "silent", "2h"), ("mode", "off", "until", "07:00"), ("mode", "auto"),
                     ("faces", "forget", "--", "Mei Ling"), ("faces", "list"), ("config", "show"),
                     ("alert-send", "photo"), ("schedule", "add", "daily", "22:00-07:00", "silent"),
                     ("watermark", "--", "Front Door"), ("live", "on", "1h"), ("blocked", "off"),
                     ("notify", "off")]
    assert "Unknown" in plugin._handle_cctv("dance")


def test_project_is_found_past_a_recordings_only_folder(plugin, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(plugin.Path, "home", lambda: tmp_path)
    monkeypatch.delenv("HERMES_CCTV_HOME", raising=False)
    (tmp_path / "hermes-cctv" / "clips").mkdir(parents=True)
    real = tmp_path / "Developer" / "hermes-cctv"
    (real / "hermes_cctv").mkdir(parents=True)
    (real / "hermes_cctv" / "cctv.py").touch()
    assert plugin._project_dir() == real


@pytest.mark.parametrize("output, expected", [
    ("✓ Running", "RUNNING"),
    ("⚠ Installed but not running", "STOPPED"),
    ("⚠ Not installed", "STOPPED"),
])
def test_status(plugin, monkeypatch, tmp_path, output: str, expected: str) -> None:
    import subprocess
    (tmp_path / "hermes-cctv").touch()
    monkeypatch.setattr(plugin, "_project_dir", lambda: tmp_path)
    monkeypatch.setattr(plugin, "_manage", lambda *a: "ACTIVE")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=output, stderr=""))
    assert expected in plugin._cctv_status()
