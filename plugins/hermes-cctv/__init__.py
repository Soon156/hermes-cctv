"""Hermes CCTV Plugin — gateway slash commands for /cctv."""

import os
import re
from pathlib import Path

_USAGE = (
    "Send /cctv and one of these words. Most explain themselves when sent alone.\n"
    "Look: status | snap | live | config | faces\n"
    "Choose: preset | detect | record | alert | alert-send | blocked | sound | watermark | model | ai\n"
    "When: schedule | active | silent | off | auto (add a time: silent 2h)\n"
    "People: enroll <name> | forget <name>\n"
    "Service: setup | install | start | pause | stop | restart | update | download\n"
    "Alerts: notify-on | notify-off | notify-status"
)

# Passed straight to the project's management command.
_MANAGED = ("preset", "detect", "record", "alert", "alert-send", "blocked", "sound", "model", "schedule",
            "ai", "live", "download")


def _project_dir() -> Path:
    """Find the checkout: explicit setting first, then the usual places."""
    candidates = []
    if os.environ.get("HERMES_CCTV_HOME"):
        candidates.append(Path(os.environ["HERMES_CCTV_HOME"]).expanduser())
    try:
        # Written by setup.sh.
        recorded = (Path.home() / ".hermes" / "cctv" / "project_path").read_text().strip()
        if recorded:
            candidates.append(Path(recorded))
    except OSError:
        pass
    candidates += [Path.home() / "hermes-cctv", Path.home() / "Developer" / "hermes-cctv"]
    for path in candidates:
        if (path / "hermes_cctv" / "cctv.py").is_file():
            return path
    return candidates[0]


def register(ctx):
    """Register /cctv slash commands with the gateway."""
    ctx.register_command(
        name="cctv",
        handler=lambda raw_args: _handle_cctv(raw_args, ctx),
        description="CCTV motion detection control",
        args_hint="status|snap|live|preset|detect|record|alert|alert-send|blocked|sound|watermark|model|ai|"
                  "schedule|active|silent|off|auto|setup|enroll|forget|faces|config|"
                  "install|start|pause|stop|restart|update|download|notify-on|notify-off|notify-status",
    )
    ctx.register_hook("pre_gateway_dispatch", _hand_to_agent)


# ── Conversations the agent has to lead ─────────────────


def _setup_prompt() -> str:
    return (
        "Set up my CCTV. Load the hermes-cctv skill and follow its "
        '"Chat-Based Interactive Setup" section from Step 0.'
    )


def _enroll_prompt(name: str) -> str:
    who = f"The person's name is: {name}" if name else "Ask me for the person's name."
    return (
        "Teach my CCTV to recognise a person. Load the hermes-cctv skill and follow its "
        f'"Enrolling a Person" section, using any photos attached to this message. {who}'
    )


def _hand_to_agent(event=None, **_kwargs):
    """Turn `/cctv setup` and `/cctv enroll` into normal messages.

    A slash command's reply goes straight to the chat and is never seen by the
    agent, so it could not continue the conversation or receive photos. This
    runs before the sender is authorised, so it must only rewrite text.
    """
    text = getattr(event, "text", None) or ""
    match = re.match(r"\s*/cctv(?:@\w+)?\s+(setup|enroll|enrol)\b[ \t]*([^\r\n]*)", text, re.IGNORECASE)
    if not match:
        return None
    if match[1].lower() == "setup":
        return {"action": "rewrite", "text": _setup_prompt()}
    return {"action": "rewrite", "text": _enroll_prompt(match[2].strip()[:40])}


def _start_conversation(ctx, prompt: str) -> str:
    """Terminal sessions have no gateway hook, so queue the prompt instead."""
    if ctx is not None and ctx.inject_message(prompt):
        return "Starting..."
    return f"Send this as a normal message to continue:\n{prompt}"


# ── Commands ────────────────────────────────────────────


def _handle_cctv(raw_args: str, ctx=None) -> str | None:
    """Dispatch /cctv subcommands."""
    sub, _, rest = raw_args.strip().partition(" ")
    sub, rest = sub.lower().replace("_", "-"), rest.strip()

    if sub in ("", "status"):
        return _cctv_status()
    if sub in ("install", "start", "pause", "stop"):
        return _cctv_daemon(sub)
    if sub == "snap":
        return _cctv_snap()
    if sub == "restart":
        return _cctv_restart()
    if sub == "update":
        return _cctv_update()
    if sub == "setup":
        return _start_conversation(ctx, _setup_prompt())
    if sub in ("enroll", "enrol"):
        return _start_conversation(ctx, _enroll_prompt(rest[:40]))
    if sub == "config":
        return f"```\n{_manage('config', 'show')}\n```"
    if sub == "mode":
        return _manage("mode")
    if sub in ("active", "silent", "off"):
        return _manage("mode", sub, *rest.split())
    if sub in ("auto", "on"):
        return _manage("mode", "auto")
    if sub in _MANAGED:
        return _manage(sub, *rest.split())
    if sub == "watermark":
        return _manage(sub, "--", rest) if rest else _manage(sub)
    if sub == "help":
        return _USAGE
    if sub == "faces":
        return _manage("faces", "list")
    if sub == "forget":
        return _manage("faces", "forget", "--", rest) if rest else "Who? Use: /cctv forget <name>"
    if sub in ("notify-on", "notify-off", "notify-status"):
        return _cctv_notify(sub.removeprefix("notify-"))
    return f"Unknown /cctv subcommand: {sub}\n{_USAGE}"


def _manage(*args: str) -> str:
    """Run the project's management command and return what it says."""
    import subprocess

    project = _project_dir()
    venv = project / "venv"
    python = next((p for p in (venv / "bin" / "python3", venv / "Scripts" / "python.exe")
                   if p.exists()), None)
    if python is None:
        return f"CCTV is not set up: no Python environment in {project}"
    try:
        result = subprocess.run(
            [str(python), "-m", "hermes_cctv.manage", *args],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, cwd=str(project),
            timeout=170 if args[0] in ("download", "ai") else 20,
        )
    except subprocess.TimeoutExpired:
        return "CCTV command timed out."
    except OSError as e:
        return f"CCTV command failed: {e}"
    return (result.stdout if result.returncode == 0 else result.stderr).strip()[-3000:] or "Done."


def _tidy(output: str) -> str:
    """Only the result lines of the lifecycle CLI, without colours or its banner."""
    plain = re.sub(r"\x1b\[[0-9;]*m", "", output)
    lines = [line.strip() for line in plain.splitlines()]
    return "\n".join(l for l in lines if l[:1] in ("✓", "⚠", "✗") and l != "✓ Done.") or plain.strip()[-500:]


def _cctv_status() -> str:
    """Report the daemon lifecycle state via the hermes-cctv CLI."""
    import subprocess

    ctl = _project_dir() / "hermes-cctv"
    if not ctl.exists():
        return f"Status failed: hermes-cctv CLI not found at {ctl}"

    try:
        result = subprocess.run(
            ["bash", str(ctl), "status"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except Exception as e:
        return f"Status error: {e}"

    out = _tidy(result.stdout + result.stderr)
    low = out.lower()
    # Check the negatives first: "not running" also contains "running".
    if "not running" in low or "not installed" in low or "not enabled" in low:
        return f"CCTV is **STOPPED**.\n{out[-400:]}"
    if "running" in low:
        return f"CCTV is **RUNNING**.\n{_manage('status')}"
    return f"CCTV status:\n```\n{out[-400:]}\n```"


def _cctv_snap() -> str:
    import subprocess

    # A running daemon already has the camera, and permission to use it.
    answer = _manage("snap")
    if answer != "CCTV is not running.":
        return f"MEDIA:{answer}" if Path(answer).is_file() else answer

    snap_script = _project_dir() / "scripts" / "snap.py"
    venv_python = _project_dir() / "venv" / "bin" / "python3"

    if not snap_script.exists():
        return "Snapshot failed: snap.py not found."
    if not venv_python.exists():
        return "Snapshot failed: venv python not found."

    try:
        result = subprocess.run(
            [str(venv_python), str(snap_script)],
            capture_output=True,
            text=True,
            timeout=15,
            cwd=str(_project_dir()),
        )
        if result.returncode == 0 and result.stdout.strip():
            path = result.stdout.strip()
            if Path(path).exists():
                return f"MEDIA:{path}"
            return f"Snapshot saved but file not found: {path}"
        return f"Snapshot failed: {result.stderr or 'unknown error'}"
    except subprocess.TimeoutExpired:
        return "Snapshot timed out."
    except Exception as e:
        return f"Snapshot error: {e}"


def _cctv_restart() -> str:
    import subprocess

    ctl_script = _project_dir() / "scripts" / "daemon-ctl.sh"
    if not ctl_script.exists():
        return "Restart failed: daemon-ctl.sh not found."

    try:
        result = subprocess.run(
            ["bash", str(ctl_script), "restart"],
            capture_output=True,
            text=True,
            timeout=45,
        )
        if result.returncode == 0:
            return _tidy(result.stdout)
        return f"Restart failed: {result.stderr or 'unknown error'}"
    except Exception as e:
        return f"Restart error: {e}"


def _cctv_update() -> str:
    import subprocess

    ctl_script = _project_dir() / "scripts" / "daemon-ctl.sh"
    if not ctl_script.exists():
        return "Update failed: daemon-ctl.sh not found."

    try:
        result = subprocess.run(
            ["bash", str(ctl_script), "update"],
            capture_output=True,
            text=True,
            timeout=300,   # may install new dependencies
        )
        if result.returncode == 0:
            return f"CCTV updated and restarted.\n```\n{result.stdout.strip()[-500:]}\n```"
        return f"Update failed: {result.stderr or 'unknown error'}"
    except Exception as e:
        return f"Update error: {e}"


def _cctv_notify(action: str) -> str:
    """Switch alerts on or off. The daemon and its backup cron job both obey this."""
    if action == "status":
        return _manage("status")
    return _manage("notify", action)


def _cctv_daemon(action: str) -> str:
    """Start or stop the CCTV daemon via the hermes-cctv CLI."""
    import subprocess

    ctl = _project_dir() / "hermes-cctv"
    if not ctl.exists():
        return f"Daemon {action} failed: hermes-cctv CLI not found at {ctl}"

    try:
        result = subprocess.run(
            ["bash", str(ctl), action],
            capture_output=True,
            text=True,
            timeout=45,
        )
        if result.returncode == 0:
            note = ("\nIf this Mac asks for camera permission, click Allow on its screen, then send "
                    "/cctv status." if action in ("install", "start") else "")
            return f"{_tidy(result.stdout)}{note}"
        return f"Daemon {action} failed: {result.stderr or result.stdout or 'unknown error'}"
    except subprocess.TimeoutExpired:
        return f"Daemon {action} timed out."
    except Exception as e:
        return f"Daemon {action} error: {e}"
