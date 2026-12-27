#!/usr/bin/env python3
"""CCTV notification script — backup delivery for alerts.

Run by a Hermes cron job (every 1m, no_agent=true). The daemon sends alerts
itself within seconds; an event only has "notify": true when that failed, and
is printed here so Hermes delivers it. Older daemons rely on this for all clips.
"""
import json
from pathlib import Path

EVENTS_FILE = Path.home() / ".hermes" / "cctv" / "events.jsonl"
STATE_FILE = Path.home() / ".hermes" / "cctv" / ".processed_count"


def headline(event: dict, ts: str, filename: str) -> str:
    """One line saying who was seen, then when."""
    people = ", ".join(event.get("people") or [])
    unknown = event.get("unknown") or 0
    if unknown:
        who = "Unknown person" if unknown == 1 else f"{unknown} unknown people"
        if people:
            who += f" with {people}"
        return f"⚠️ {who} — {ts} — {filename}"
    if people:
        return f"🙂 {people} — {ts} — {filename}"
    return f"📹 {ts} — {filename}"


def main() -> None:
    if not EVENTS_FILE.exists():
        return

    lines = EVENTS_FILE.read_text(encoding="utf-8").strip().split("\n")
    if not lines or lines == [""]:
        return

    processed = 0
    if STATE_FILE.exists():
        try:
            processed = int(STATE_FILE.read_text().strip())
        except ValueError:
            processed = 0

    new_events = lines[processed:]
    if not new_events:
        return

    for line in new_events:
        try:
            event = json.loads(line)
            etype = event.get("type", "")

            if etype == "motion_clip":
                # Silenced clips are logged but not sent. Older events have
                # no "notify" field and are always sent.
                if not event.get("notify", True):
                    continue
                clip = event.get("clip", "")
                ts = event.get("timestamp", "")
                if clip:
                    filename = Path(clip).name
                    print(headline(event, ts, filename))
                    print(f"MEDIA:{clip}")

            elif etype in ("alert", "health") and event.get("notify"):
                print(event.get("text", "CCTV alert"))
                media = event.get("photo") or event.get("clip")
                if media and Path(media).is_file():
                    print(f"MEDIA:{media}")

        except json.JSONDecodeError:
            pass

    STATE_FILE.write_text(str(len(lines)))


if __name__ == "__main__":
    main()
