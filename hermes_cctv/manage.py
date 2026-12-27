"""Settings, schedule and face management for the terminal, plugin and skill.

    python -m hermes_cctv.manage status
    python -m hermes_cctv.manage detect motion|person|ai      record always|motion|person
    python -m hermes_cctv.manage alert motion|person|stranger|none    alert-send photo|clip|both
    python -m hermes_cctv.manage sound on|off     watermark on|off|TEXT
    python -m hermes_cctv.manage model yolox|nanodet     download yolox|nanodet|faces
    python -m hermes_cctv.manage preset [NAME | save NAME | delete NAME]
    python -m hermes_cctv.manage schedule [add DAYS FROM-TO MODE | remove N | clear | default MODE]
    python -m hermes_cctv.manage ai [url ADDRESS | model NAME | key | test]
    python -m hermes_cctv.manage live [on [1h] | off]
    python -m hermes_cctv.manage mode [active|silent|off|auto] [2h | until 07:00]
    python -m hermes_cctv.manage faces add NAME PHOTO... | list | forget NAME | check PHOTO
    python -m hermes_cctv.manage config show | set KEY=VALUE... | apply FILE [--dry-run]
    python -m hermes_cctv.manage notify on|off
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from . import choices, models
from .ai import AIError
from .config_edit import SETTINGS, ConfigError, apply_changes, current_settings
from .config_loader import Config, load_config
from .control_reader import ControlReader
from .schedule import (MODES, Override, Rule, Schedule, ScheduleError, current_mode,
                       parse_duration, parse_until)

PROJECT_DIR = Path(__file__).resolve().parent.parent
_MODE_TEXT = {
    "active": "ACTIVE — recording, alerts on",
    "silent": "SILENT — recording, alerts muted",
    "off": "OFF — camera released, nothing recorded",
}


_TAKES_EFFECT = "CCTV picks this up by itself within a few seconds."


def _state_dir(config: Config) -> Path:
    return Path(config.hermes.control_file).expanduser().parent


def _override(config: Config) -> Override:
    return Override(_state_dir(config) / "override.json")


def _when(epoch: float) -> str:
    moment = datetime.fromtimestamp(epoch)
    same_day = moment.date() == datetime.now().date()
    return moment.strftime("%H:%M" if same_day else "%a %d %b %H:%M")


def _show(key: str, value: Any) -> str:
    if key == "schedule.rules":
        return "; ".join(str(Rule.from_dict(r)) for r in value) if value else "none"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def mode_text(config: Config) -> str:
    override = _override(config)
    control = ControlReader(config.hermes.control_file).read()
    schedule = Schedule(config.schedule.default, config.schedule.rules)
    text = _MODE_TEXT[current_mode(schedule, override, control)]
    active = override.get()
    if control == "off":
        return f"{text} (switched off by the control file)"
    if active is None:
        return f"{text} (following the schedule)"
    return f"{text} ({'until ' + _when(active[1]) if active[1] else 'until you change it'})"


def config_text(path: Path) -> str:
    settings = current_settings(path)
    lines = []
    section = ""
    for key, value in settings.items():
        group, name = key.split(".")
        if group != section:
            section = group
            lines.append(f"{group}:")
        lines.append(f"  {name}: {_show(key, value)}")
    return "\n".join(lines)


def cmd_config(args: argparse.Namespace) -> str:
    if args.action == "show":
        if args.json:
            return json.dumps(current_settings(args.config), ensure_ascii=False, indent=2)
        return config_text(args.config)
    if args.action == "set":
        changes = {}
        for item in args.values:
            key, separator, value = item.partition("=")
            if not separator:
                raise ConfigError(f"Use key=value (got {item!r})")
            if key == "schedule.rules":
                raise ConfigError("schedule.rules is a list; use 'config apply' with a JSON file")
            changes[key] = value
    else:
        text = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
        try:
            changes = json.loads(text)
        except ValueError as e:
            raise ConfigError(f"Not valid JSON: {e}") from None
    diff = apply_changes(args.config, changes, args.dry_run)
    if not diff:
        return "No changes — those are already the current settings."
    lines = [f"  {c.key}: {_show(c.key, c.old)} → {_show(c.key, c.new)}" for c in diff]
    if args.dry_run:
        return "\n".join(["Would change (nothing saved yet):", *lines])
    return "\n".join(["Saved:", *lines, _TAKES_EFFECT])


def cmd_mode(args: argparse.Namespace) -> str:
    config = load_config(str(args.config))
    override = _override(config)
    if args.mode:
        duration = list(args.duration)
        if args.mode == "auto":
            if duration:
                raise ScheduleError("'auto' follows the schedule and takes no duration")
            override.clear()
        else:
            until = None
            if duration and duration[0].lower() == "until":
                if len(duration) != 2:
                    raise ScheduleError("use: until HH:MM")
                until = parse_until(duration[1])
            elif duration:
                until = datetime.now().timestamp() + parse_duration("".join(duration))
            override.set(args.mode, until)
        # An old "off" in the control file would beat what was just asked for.
        control = Path(config.hermes.control_file).expanduser()
        if ControlReader(str(control)).read() == "off" and args.mode != "off":
            control.write_text("on\n")
    return mode_text(config)


def cmd_faces(args: argparse.Namespace) -> str:
    # Imported here so config and mode commands stay quick.
    from . import faces

    config = load_config(str(args.config))
    store = faces.FaceStore(config.faces.dir)
    if args.action == "list":
        people = store.people()
        if args.json:
            return json.dumps([{"name": p.name, "photos": len(p.embeddings), "added": p.added}
                               for p in people], ensure_ascii=False)
        if not people:
            return "Nobody is enrolled yet."
        return "\n".join(f"{p.name} — {len(p.embeddings)} photo(s), added {p.added}" for p in people)
    if args.action == "forget":
        name = faces.clean_name(" ".join(args.name))
        if not store.forget(name):
            raise faces.FaceError(f"Nobody called {name} is enrolled.")
        return f"Deleted all face data for {name}."

    engine = faces.FaceEngine()
    threshold = float(config.faces.match_threshold)
    if args.action == "check":
        found = engine.faces(faces.load_photo(args.photo))
        if not found:
            return "No face found."
        lines = []
        for face in found:
            name, score = faces.best_match(face.embedding, store.people())
            who = name if name and score >= threshold else "unknown"
            detail = f", closest {name} at {score:.2f}" if name else ""
            lines.append(f"{who} (needs {threshold:.2f}{detail}; {face.size:.0f}px)")
        return "\n".join(lines)

    result = faces.enroll(engine, store, args.name, faces.expand_photos(args.photos), threshold)
    if args.json:
        return json.dumps(result, ensure_ascii=False)
    lines = [f"{result['name']}: {len(result['accepted'])} photo(s) added, "
             f"{result['total_photos']} in total."]
    lines += [f"  Rejected {Path(r['photo']).name}: {r['reason']}" for r in result["rejected"]]
    if 0 < result["total_photos"] < 3:
        lines.append("  Tip: 3 to 5 photos in different light work best.")
    return "\n".join(lines)


def cmd_models(args: argparse.Namespace) -> str:
    return "\n".join(f"{name}: {'installed' if models.installed(name) else 'not installed'} "
                     f"({size} MB, {purpose})" for name, (_, size, purpose) in models.GROUPS.items())


def cmd_download(args: argparse.Namespace) -> str:
    if not args.group:
        return cmd_models(args) + "\nTo download one: /cctv download <name>"
    fetched = models.download(args.group)
    return f"Downloaded and verified: {args.group}." if fetched else f"{args.group} is already installed."


# ── Choices ─────────────────────────────────────────────

# command: (setting, meaning of each option)
_CHOICES = {
    "detect": ("detect.mode", {
        "motion": "any movement, no download",
        "person": "people, using a model on this computer",
        "ai": "people, by sending pictures to your AI server"}),
    "record": ("recording.mode", {
        "always": "all the time, overwriting the oldest",
        "motion": "when something moves",
        "person": "when a person is seen"}),
    "alert": ("alerts.on", {
        "motion": "any movement",
        "person": "a person",
        "stranger": "only people you haven't enrolled",
        "none": "nothing"}),
    "alert-send": ("alerts.send", {
        "photo": "a photo within seconds",
        "clip": "a short clip once it is recorded",
        "both": "the photo first, then the clip"}),
    "model": ("detect.person_model", {
        "yolox": "more accurate, 36 MB",
        "nanodet": "lighter, 4 MB"}),
}


def _apply(path: Path, changes: dict[str, Any]) -> str:
    diff, notes = choices.choose(path, changes)
    if not diff:
        return "No change; that is already set."
    return "\n".join([*(f"{c.key}: {_show(c.key, c.old)} → {_show(c.key, c.new)}" for c in diff),
                      *notes, _TAKES_EFFECT])


def cmd_choice(args: argparse.Namespace) -> str:
    key, options = _CHOICES[args.command]
    if not args.value:
        now = current_settings(args.config)[key]
        return "\n".join(f"{'●' if name == now else '○'} {name} — {text}" for name, text in options.items())
    if args.command == "model" and not models.installed(args.value):
        raise choices.NeedsModel(args.value)
    text = _apply(args.config, {key: args.value})
    if args.command == "detect" and args.value == "ai":
        from .ai import is_local
        url = load_config(str(args.config)).ai.base_url
        text += (f"\nPictures go to {url} on your own network." if is_local(url) else
                 f"\n⚠️ While something moves, camera pictures are sent over the internet to {url}.")
    return text


def cmd_sound(args: argparse.Namespace) -> str:
    if not args.value:
        return "Sound is " + ("on." if load_config(str(args.config)).recording.audio_enabled else "off.")
    text = _apply(args.config, {"recording.audio_enabled": args.value == "on"})
    if args.value == "on":
        text += ("\nThe Mac may ask for microphone permission: click Allow on its screen. "
                 "Video keeps recording meanwhile. Recording other people's conversations may need "
                 "their consent where you live.")
    return text


def cmd_blocked(args: argparse.Namespace) -> str:
    if args.value:
        return _apply(args.config, {"alerts.blocked": args.value == "on"})
    config = load_config(str(args.config))
    lines = ["Camera-blocked alerts are " + ("on." if config.alerts.blocked else "off."),
             "They tell you when the camera is covered or moved, also in silent time.",
             "To change: /cctv blocked on   or   /cctv blocked off"]
    if (_status(config).read() or {}).get("blocked"):
        lines.insert(0, "⚠️ The camera is blocked right now.")
    return "\n".join(lines)


def cmd_watermark(args: argparse.Namespace) -> str:
    words = " ".join(args.text)
    r = load_config(str(args.config)).recording
    if not words:
        return f"Watermark is {'on' if r.watermark else 'off'}." + (
            f" Text: {r.watermark_text}" if r.watermark_text else "")
    if words.lower() == "off":
        return _apply(args.config, {"recording.watermark": False})
    if words.lower() == "on":
        return _apply(args.config, {"recording.watermark": True})
    return _apply(args.config, {"recording.watermark": True, "recording.watermark_text": words})


def cmd_preset(args: argparse.Namespace) -> str:
    presets = choices.Presets(_state_dir(load_config(str(args.config))) / "presets.json")
    words = args.words
    if not words or words == ["list"]:
        everything = {**choices.BUILT_IN, **presets.saved()}
        return "\n".join([*(f"{name} — {choices.describe(p)}" for name, p in everything.items()),
                          "", "Use one: /cctv preset <name>",
                          "Keep your current choices: /cctv preset save <name>"])
    if words[0] in ("save", "delete"):
        if len(words) != 2:
            raise ConfigError(f"Use: /cctv preset {words[0]} <name>")
        if words[0] == "delete":
            presets.delete(words[1])
            return f"Deleted preset {words[1]}. Your current settings are unchanged."
        settings = current_settings(args.config)
        return f"Saved preset {presets.save(words[1], settings)}: {choices.describe(settings)}."
    if len(words) != 1:
        raise ConfigError("Use: /cctv preset <name>")
    return f"Preset {words[0]}\n" + _apply(args.config, presets.get(words[0]))


_SCHEDULE_HELP = """
To add hours, say which days, what time, and what CCTV should do:
  /cctv schedule add weekdays 6pm-11pm silent
Days: daily, weekdays, weekends, or mon,wed,fri
Time: 6pm-11pm or 18:00-23:00 (past midnight is fine: 10pm-7am)
Do: silent (record, no alerts), off (camera off), active (record and alert)
To remove one: /cctv schedule remove 1     Remove all: /cctv schedule clear"""

_LIVE_HELP = """To watch: /cctv live on        stays on until you turn it off
For a while: /cctv live on 2h  or 30m, 1h30m, 1d
To stop: /cctv live off"""


def _clock(text: str) -> str:
    """6pm, 6:30pm or 18:00 as HH:MM; anything else is left for parse_time to refuse."""
    match = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?(am|pm)", text.lower())
    if not match or not 1 <= int(match[1]) <= 12:
        return text
    return f"{int(match[1]) % 12 + (12 if match[3] == 'pm' else 0):02d}:{match[2] or '00'}"


def _read_rule(words: list[str]) -> dict[str, Any]:
    """Days, time and mode in any order, such as: silent weekdays 6pm-11pm."""
    # "6pm - 11pm", "6pm to 11pm" and "mon, wed" are all one item each.
    text = re.sub(r"\s*,\s*", ",", " ".join(words).lower())
    text = re.sub(r"(?<=[\dm])\s*(?:-|–|\bto\b)\s*(?=\d)", "-", text)
    modes, times, days = [], [], []
    for word in text.split():
        (modes if word in MODES else times if word[0].isdigit() else days).append(word)
    if len(modes) != 1 or len(times) != 1 or times[0].count("-") != 1:
        raise ConfigError("I need the days, one time range, and one of silent, off or active."
                          + _SCHEDULE_HELP)
    start, end = times[0].split("-")
    return Rule.from_dict({"days": ",".join(days) or "daily", "from": _clock(start), "to": _clock(end),
                           "mode": modes[0]}).to_dict()


def cmd_schedule(args: argparse.Namespace) -> str:
    config = load_config(str(args.config))
    rules = [Rule.from_dict(r).to_dict() for r in config.schedule.rules]
    words = args.words
    if words:
        action, rest = words[0].lower(), words[1:]
        if action == "add":
            changes: dict[str, Any] = {"schedule.rules": [*rules, _read_rule(rest)]}
        elif action == "remove":
            if len(rest) != 1 or not rest[0].isdigit() or not 1 <= int(rest[0]) <= len(rules):
                raise ConfigError("Use: /cctv schedule remove <number from the list>")
            del rules[int(rest[0]) - 1]
            changes = {"schedule.rules": rules}
        elif action == "clear" and not rest:
            changes = {"schedule.rules": []}
        elif action == "default" and len(rest) == 1:
            changes = {"schedule.default": rest[0]}
        else:
            raise ConfigError("I didn't understand that." + _SCHEDULE_HELP)
        apply_changes(args.config, changes)
        config = load_config(str(args.config))
    lines = [f"{n}. {Rule.from_dict(r)}" for n, r in enumerate(config.schedule.rules, 1)]
    return "\n".join([*lines, f"{'All other times' if lines else 'Always'}: {config.schedule.default}",
                      f"Now: {mode_text(config)}", *([] if words else [_SCHEDULE_HELP])])


def cmd_ai(args: argparse.Namespace) -> str:
    from . import ai

    config = load_config(str(args.config))
    folder = _state_dir(config)
    action, rest = (args.words[0].lower(), args.words[1:]) if args.words else ("", [])
    if action == "url" and len(rest) == 1:
        return _apply(args.config, {"ai.base_url": rest[0]})
    if action == "model" and len(rest) == 1:
        return _apply(args.config, {"ai.model": rest[0]})
    if action == "key" and not rest:
        if not sys.stdin.isatty():
            raise ConfigError("For safety, type the key on the computer, never in chat:\n"
                              f"cd {PROJECT_DIR} && venv/bin/python3 -m hermes_cctv.manage ai key")
        import getpass
        from .schedule import write_private
        write_private(folder / "ai_key", getpass.getpass("AI key (hidden, empty to remove): ").strip())
        return "Saved, readable only by you. Restart CCTV to use it: ./hermes-cctv restart"
    if action == "key":
        raise ConfigError("Nothing was saved. If that was a real key, treat it as exposed and replace it, "
                          "because it is now in this chat. Type keys on the computer instead:\n"
                          f"cd {PROJECT_DIR} && venv/bin/python3 -m hermes_cctv.manage ai key")
    if action == "test" and not rest:
        import numpy as np
        detector = ai.AIDetector(config.ai.base_url, config.ai.model, ai.read_key(folder))
        verdict = detector.look([np.full((240, 320, 3), 128, np.uint8)])
        return ("The AI server works. It was sent a plain grey test picture, not your camera. "
                f"Person: {'yes, which is wrong; try another model' if verdict.person else 'no, correct'}.")
    if action:
        raise ConfigError("Use: /cctv ai [url <address> | model <name> | test]")
    return (f"Server: {config.ai.base_url or 'not set'}\nModel: {config.ai.model or 'not set'}\n"
            f"Key: {'set' if ai.read_key(folder) else 'not set'}\n"
            f"In use: {'yes' if config.detect.mode == 'ai' else 'no'}\n"
            f"Limit: one check every {config.ai.interval_seconds:g}s, {config.ai.max_per_hour} an hour")


def cmd_live(args: argparse.Namespace) -> str:
    from .live import LiveState, follow_network, lan_address, link

    config = load_config(str(args.config))
    state = LiveState(_state_dir(config) / "live.json")
    words = [w.lower() for w in args.words]
    if words == ["off"]:
        state.stop()
        return "Live view is off, and the old link no longer works."
    if not words:
        now = state.get()
        if now is None:
            return "Live view is off.\n\n" + _LIVE_HELP
        until = "until you turn it off" if now["until"] == float("inf") else f"until {_when(now['until'])}"
        here = follow_network(now, lan_address())
        if here is None:
            return "Live view is paused, because this computer is on a different network.\n\n" + _LIVE_HELP
        return f"Live view is on {until}:\n{link(here)}\n\n{_LIVE_HELP}"
    length = "".join(words[1:] if words[0] == "on" else words)
    try:
        seconds = parse_duration(length) if length else None
    except ScheduleError:
        raise ConfigError(_LIVE_HELP) from None
    if _status(config).read() is None:
        raise ConfigError("CCTV is not running, so there is nothing to watch. Start it first.")
    address = lan_address()
    if address is None:
        raise ConfigError("This computer isn't on a private network, so live view stays off.")
    url = state.start(seconds, address, int(config.live.port))
    until = f"until {_when(time.time() + seconds)}" if seconds else "until you turn it off"
    return (f"{url}\nOn {until}. It works on your home network, in a browser or VLC. Anyone on the "
            "network with this link can watch, and it isn't encrypted. Stop: /cctv live off")


def _status(config: Config) -> Any:
    from .permissions import Status
    return Status(_state_dir(config) / "status.json")


def cmd_status(args: argparse.Namespace) -> str:
    config = load_config(str(args.config))
    now = _status(config).read()
    if args.json:
        return json.dumps(now or {"running": False})
    settings = current_settings(args.config)
    lines = [mode_text(config), choices.describe(settings)]
    if not config.alerts.enabled:
        lines.append("Alerts are switched off (/cctv notify-on)")
    if now is None:
        return "\n".join(["Not running", *lines])
    camera = now.get("camera")
    if camera == "waiting":
        lines.append("Camera: waiting for permission. Click Allow on the Mac's screen.")
    elif camera == "denied":
        lines.append("Camera: not allowed. Turn it on in System Settings > Privacy & Security > Camera.")
    else:
        lines.append(f"Camera: {camera}" + (" (⚠️ blocked)" if now.get("blocked") else ""))
    lines.append(f"Recording: {'yes' if now.get('recording') else 'no'}; sound: {now.get('sound')}")
    return "\n".join(lines)


def cmd_snap(args: argparse.Namespace) -> str:
    """Ask the running daemon for the current picture."""
    from .recorder import saved_name
    from .schedule import write_private

    config = load_config(str(args.config))
    now = _status(config).read()
    if now is None:
        raise ConfigError("CCTV is not running.")
    if now.get("camera") != "on":
        raise ConfigError(f"No picture: the camera is {now.get('camera')}. See /cctv status.")
    name = saved_name("snap", time.time(), ".jpg")
    request = _state_dir(config) / "snap.request"
    write_private(request, name)
    photo = Path(config.recording.snapshot_dir).expanduser() / name
    for _ in range(80):
        if photo.is_file():
            return str(photo)
        time.sleep(0.1)
    request.unlink(missing_ok=True)
    raise ConfigError("CCTV didn't answer in time. Check /cctv status.")


def cmd_notify(args: argparse.Namespace) -> str:
    apply_changes(args.config, {"alerts.enabled": args.value == "on"})
    return "Alerts are on." if args.value == "on" else "Alerts are off. Recording continues."


class _Parser(argparse.ArgumentParser):
    """Explains mistakes in words that make sense in a chat."""

    def error(self, message: str) -> None:
        wrong = re.search(r"invalid choice: '(.*?)' \(choose from (.*)\)", message)
        if wrong:
            options = wrong[2].replace("'", "")
            message = f"'{wrong[1]}' isn't an option here. Choose: {options}"
        self.exit(2, message + "\n")


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="python -m hermes_cctv.manage",
                                     description="Manage Hermes CCTV settings, schedule and faces.")
    parser.add_argument("--config", type=Path, default=PROJECT_DIR / "config.yaml")
    commands = parser.add_subparsers(dest="command", required=True)

    config = commands.add_parser("config", help="show or change settings").add_subparsers(
        dest="action", required=True)
    show = config.add_parser("show")
    show.add_argument("--json", action="store_true")
    setter = config.add_parser("set", epilog="Settings: " + ", ".join(SETTINGS))
    setter.add_argument("values", nargs="+", metavar="key=value")
    setter.add_argument("--dry-run", action="store_true")
    apply = config.add_parser("apply", help="apply a JSON object of settings")
    apply.add_argument("file", help="JSON file, or - for stdin")
    apply.add_argument("--dry-run", action="store_true")

    mode = commands.add_parser("mode", help="show or override the current mode")
    mode.add_argument("mode", nargs="?", choices=(*MODES, "auto"))
    mode.add_argument("duration", nargs="*", help="30m, 2h, 1h30m, or: until 07:00")

    faces = commands.add_parser("faces", help="manage recognised people").add_subparsers(
        dest="action", required=True)
    listing = faces.add_parser("list")
    listing.add_argument("--json", action="store_true")
    add = faces.add_parser("add")
    add.add_argument("name")
    add.add_argument("photos", nargs="+", help="photo files or folders")
    add.add_argument("--json", action="store_true")
    forget = faces.add_parser("forget")
    forget.add_argument("name", nargs="+")
    faces.add_parser("check", help="see who a photo matches").add_argument("photo")

    commands.add_parser("models", help="which models are installed")
    download = commands.add_parser("download", help="download a model")
    download.add_argument("group", nargs="?", choices=tuple(models.GROUPS))
    for name, (_, options) in _CHOICES.items():
        commands.add_parser(name, help=" | ".join(options)).add_argument(
            "value", nargs="?", choices=tuple(options))
    commands.add_parser("sound").add_argument("value", nargs="?", choices=("on", "off"))
    commands.add_parser("notify").add_argument("value", choices=("on", "off"))
    commands.add_parser("blocked", help="alert when the camera is covered or moved").add_argument(
        "value", nargs="?", choices=("on", "off"))
    commands.add_parser("watermark", help="on, off or your own text").add_argument("text", nargs="*")
    for name in ("preset", "schedule", "ai", "live"):
        commands.add_parser(name).add_argument("words", nargs="*")
    commands.add_parser("snap", help="save the current picture")
    commands.add_parser("status").add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    handler = {"config": cmd_config, "mode": cmd_mode, "faces": cmd_faces, "models": cmd_models,
               "download": cmd_download, "sound": cmd_sound, "blocked": cmd_blocked,
               "watermark": cmd_watermark,
               "preset": cmd_preset, "schedule": cmd_schedule, "ai": cmd_ai, "live": cmd_live,
               "status": cmd_status, "snap": cmd_snap, "notify": cmd_notify, **dict.fromkeys(_CHOICES, cmd_choice)}
    try:
        print(handler[args.command](args))
        return 0
    except yaml.YAMLError as e:
        print(f"config.yaml is not valid YAML: {e}", file=sys.stderr)
    except (ConfigError, ScheduleError, models.ModelError, AIError, OSError) as e:
        print(e, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
