# Hermes CCTV

Cross-platform CCTV daemon with [Hermes Agent](https://github.com/NousResearch/hermes-agent) gateway integration. Turns a webcam into a security camera you run from Telegram, Discord or any Hermes platform: continuous recording, person detection, instant photo alerts, silent hours, live view and on-device face recognition.

Everything runs on your computer. Alerts go through your chat service, and pictures go to an AI server only if you choose `detect ai`.

| System | State |
|---|---|
| macOS | Used daily and tested with a real camera |
| Linux | Supported, but not yet tried with a real camera |
| Windows | Experimental; needs Git Bash, and the `/cctv` service commands may not work |

You need [Hermes Agent](https://github.com/NousResearch/hermes-agent) for alerts and chat
commands. Without it, CCTV still records. This is a community project, not made by Nous Research.

> **Before you point a camera at people:** tell those who live or work there. Recording,
> sound and face recognition are restricted in many places. This is a hobby project, not a
> certified alarm: don't rely on it as your only protection.

## How it works

```
Camera ─► records all the time ─► history (oldest overwritten)
   └────► movement ─► person? who? ─► photo to your chat in seconds
                                  └─► then a short clip
```

You choose each part, and can change it from chat at any time:

| Preset | Detects | Records | Alerts on | Sends | Download |
|---|---|---|---|---|---|
| `basic` | movement | on movement | movement | photo + clip | none |
| `balanced` | people | all the time | people | photo + clip | 36 MB |
| `quiet` | people | all the time | strangers | photo | 75 MB, and someone enrolled |

Make your own with `/cctv preset save <name>`.

## Quick Start

### One-command setup

**Prerequisites:** Python 3.10+, [ffmpeg](https://ffmpeg.org) (for H.264 encoding + audio capture).

```bash
# macOS
brew install ffmpeg

# Linux (Debian/Ubuntu)
sudo apt install ffmpeg

# Linux (Fedora)
sudo dnf install ffmpeg-free
```

Then run the wizard:

```bash
git clone https://github.com/Soon156/hermes-cctv.git
cd hermes-cctv
bash setup.sh
```

The wizard walks you through:
- Python environment (venv + dependencies)
- Camera detection and resolution
- Motion sensitivity (low / medium / high / custom)
- Recording directory and clip settings
- Hermes Gateway integration (skill + plugin + cron job for alerts)
- What to detect, record and alert on, with optional model downloads
- Camera permission, and the microphone only if you want sound
- Auto-start on boot (macOS LaunchAgent / Linux systemd / Windows Startup)

Re-running `setup.sh` reads your existing `config.yaml`, shows it, pre-fills each
prompt with the current value (with a suggested range as a hint), and — if a
background service is already registered — asks whether to re-register it.

If you said no to auto-start, start it yourself:
```bash
./hermes-cctv start
```

### Manual install (skip wizard)

```bash
git clone https://github.com/Soon156/hermes-cctv.git
cd hermes-cctv
python3 -m venv venv
source venv/bin/activate      # Windows: venv\Scripts\activate
pip install -e ".[dev]"
cp config.example.yaml config.yaml
```

### Hermes Gateway (remote control)

Already set up by the wizard. To re-run just the Hermes integration:
```bash
bash setup.sh --hermes-only
```

This installs the gateway plugin + skill (the `/cctv` commands below), the notification script, and the cron job.

### Daemon lifecycle (`hermes-cctv` CLI)

One cross-platform command manages the background service (launchd / systemd / Windows Startup):

| Command | What it does |
|---------|--------------|
| `./hermes-cctv install` | Install / re-register the background service (auto-start on login). Idempotent. |
| `./hermes-cctv start` | Start the daemon now. If no service is registered, runs **for this boot only**. |
| `./hermes-cctv pause` | Stop the daemon now, but keep auto-start → **resumes on next boot**. |
| `./hermes-cctv stop` | Stop the daemon now **and** remove auto-start → won't resume on boot. |
| `./hermes-cctv restart` | Bounce the daemon (keeps auto-start). |
| `./hermes-cctv status` | Report whether it's running / installed / stopped. |

`remove`, `revoke`, and `uninstall` are aliases for `stop`.

### Gateway commands (`/cctv`)

From Telegram / Discord / any Hermes platform — these mirror the CLI:

| Command | What it does |
|---------|--------------|
| `/cctv install` | Install / re-register the background service |
| `/cctv start` | Start the daemon |
| `/cctv pause` | Stop now; resumes on next boot |
| `/cctv stop` | Stop now and remove auto-start |
| `/cctv restart` | Bounce the daemon |
| `/cctv status` | Running / stopped |
| `/cctv snap` | Capture and send a still image |
| `/cctv config` | Show every setting |
| `/cctv setup` | Guided setup by chat |
| `/cctv preset [name]` · `preset save <name>` | Use or save a set of choices |
| `/cctv detect motion` · `person` · `ai` | How to detect |
| `/cctv model yolox` · `nanodet` | Person model: more accurate, or lighter |
| `/cctv record always` · `motion` · `person` | What to record |
| `/cctv alert motion` · `person` · `stranger` · `none` | What to alert on |
| `/cctv alert-send photo` · `clip` · `both` | What an alert contains |
| `/cctv blocked on` · `off` | Alert when the camera is covered or moved (on by default) |
| `/cctv sound on` · `off` | Record sound (off by default) |
| `/cctv watermark on` · `off` · `<text>` | Date, time and optional words on the picture |
| `/cctv live on [2h]` · `live off` | Private live view on your home network; stays on until `live off`, or add a time such as `2h` or `30m` |
| `/cctv schedule` · `schedule add weekdays 6pm-11pm silent` · `schedule remove <n>` | Weekly hours: days, time, then what to do (any order) |
| `/cctv silent [2h]` · `active` · `off` · `auto` | Override the schedule · follow it again |
| `/cctv enroll <name>` · `faces` · `forget <name>` | People to recognise |
| `/cctv ai` · `ai url <address>` · `ai model <name>` · `ai test` | Your AI server |
| `/cctv download [name]` | List or download models |
| `/cctv update` | Pull latest and restart |
| `/cctv notify-on` · `notify-off` · `notify-status` | Switch all alerts |

## Configuration Reference

Your settings are in `config.yaml`, which git ignores, so updates never touch it.
Any key left out falls back to the default below; `config.example.yaml` is the starting point.

| Key | Default | Description |
|-----|---------|-------------|
| `camera.device_id` | `0` | Camera index |
| `camera.width` | `640` | Frame width |
| `camera.height` | `480` | Frame height |
| `camera.fps` | `15` | Frames per second |
| `motion.threshold` | `30` | Pixel diff threshold (0-255, lower = more sensitive) |
| `motion.min_area` | `2500` | Min contour area in px to count as motion |
| `motion.blur_kernel` | `21` | Gaussian blur size (odd) |
| `motion.dilate_iterations` | `2` | Dilate the diff mask to merge fragmented blobs (0 = off) |
| `motion.confirm_frames` | `3` | Consecutive motion frames required before triggering |
| `detect.mode` | `motion` | `motion`, `person` or `ai` |
| `detect.person_model` | `yolox` | `yolox` or `nanodet` |
| `detect.confidence` | `0.4` | How sure the person model must be |
| `recording.mode` | `motion` | `always`, `motion` or `person` |
| `recording.history_dir` | `~/hermes-cctv/history` | Continuous footage |
| `recording.history_gb` | `20` | Continuous footage limit; about 11 GB a day |
| `recording.bitrate_kbps` | `1000` | Video quality |
| `recording.output_dir` | `~/hermes-cctv/clips` | Saved clips |
| `recording.keep_days` | `30` | How long clips and photos are kept |
| `recording.max_storage_mb` | `2000` | Limit for clips and photos |
| `recording.min_free_gb` | `5` | History shrinks to leave this much disk free |
| `recording.pre_motion_buffer` | `2` | Seconds to keep before movement |
| `recording.post_motion_padding` | `15` | Quiet seconds before a visit is over |
| `recording.max_clip_seconds` | `300` | Longer visits become several clips |
| `recording.audio_enabled` | `false` | Record sound |
| `recording.audio_device` | `":1"` | AVFoundation audio device (`:N` = mic index); platform-specific |
| `recording.watermark` · `watermark_text` | `false` | Date and time on the picture, with optional words |
| `ai.base_url` · `ai.model` | none | OpenAI-compatible server |
| `ai.interval_seconds` · `max_per_hour` | `5` · `120` | Limits on AI checks |
| `live.port` | `8787` | Live view port |
| `schedule.default` | `active` | Mode when no rule matches |
| `schedule.rules` | none | See [Silent and active hours](#silent-and-active-hours) |
| `faces.enabled` | `true` | Does nothing until someone is enrolled |
| `faces.match_threshold` | `0.4` | How alike faces must be (0.2–0.9, higher = stricter) |
| `faces.sample_fps` | `2` | Frames checked per second while recording |
| `faces.min_face_size` | `60` | Ignore faces smaller than this (px) |
| `alerts.on` | `motion` | `motion`, `person`, `stranger` or `none` |
| `alerts.send` | `both` | `photo`, `clip` or `both` |
| `alerts.cooldown_seconds` | `300` | Quiet time after an alert (strangers: at most 60) |
| `alerts.clip_seconds` | `15` | Length of the clip in an alert |
| `alerts.blocked` | `true` | Alert when the camera is covered or moved |
| `alerts.send_to` | `auto` | Hermes target, such as `telegram` or `discord:#home` |
| `alerts.known` | `never` | Only recognised people seen: `always`, `schedule` or `never` |
| `alerts.unknown` | `always` | Someone not recognised was seen |
| `alerts.no_face` | `schedule` | Nobody recognised either way |

Change settings from the terminal without losing your comments:

```bash
venv/bin/python3 -m hermes_cctv.manage config set motion.threshold=25 alerts.known=schedule
```

### Silent and active hours

| Mode | Records | Alerts |
|---|---|---|
| `active` | yes | yes |
| `silent` | yes | muted, except what `alerts` sets to `always` |
| `off` | no, the camera is released | no |

```yaml
schedule:
  default: active
  rules:                       # first match wins
    - { days: weekdays, from: "18:00", to: "23:00", mode: silent }
    - { days: [sat, sun], from: "22:00", to: "07:00", mode: silent }
```

Overnight ranges belong to the day they start. Changes apply within seconds, and
silenced alerts are not sent later.

### Alerts

You get one alert per visit: a photo within seconds, then the clip.
Each message ends with tags you can tap or search: `#person #dec28 #dec28at011131` is the
kind of event (`#motion`, `#person`, `#known`, `#stranger`, `#camera`), the day, and that one
event. Recognised people get a tag with their name.

If the camera is covered or turned away, you get "Camera blocked" with the last clear picture,
or "Camera moved", also in silent time, and one message when it is clear again. If the lens is
covered while the room is already dark, CCTV can't tell.

After that it stays quiet for 5 minutes, unless an unknown person appears.

### AI detection

`/cctv detect ai` sends a few still pictures to an OpenAI-compatible server while
something moves, and adds its one-line description to the alert. A server on your own
network, such as Ollama or LM Studio, keeps pictures at home. Any other address must use
https and **receives pictures from your camera**. Enter a key on the computer, never in
chat: `venv/bin/python3 -m hermes_cctv.manage ai key`.

### Live view

`/cctv live on` gives a link for a browser or VLC on the same network. It stays on until
`/cctv live off`, also after a restart; add a time, such as `live on 2h` or `30m`, to have it
stop by itself. The link has a secret code but is not encrypted, so use it only on a
network you trust. Send `/cctv live` to see the current link.

### Permission on macOS

macOS asks on the computer's own screen the first time CCTV uses the camera, and the
microphone if sound is on. `/cctv status` says if it is waiting. Video is recorded even
while a microphone request is unanswered.

### Face recognition

Send 3–5 photos to your bot with "add this as Mum to CCTV", or enrol from a folder:

```bash
venv/bin/python3 -m hermes_cctv.manage faces add "Mum" ~/Pictures/mum
```

- Runs on your computer with OpenCV's YuNet and SFace models. Only numeric face
  signatures are stored, in `~/.hermes/cctv/faces/`, readable only by you.
- Photos sent **by chat** also pass through that chat service and possibly your
  Hermes AI provider. Use a folder to keep them on your computer.
- Ask people before enrolling them. Laws on face data vary by place.
- Darkness, distance, masks and side views cause misses, and a printed photo can
  fool it. Use it to cut down alerts, not to control access.

### Tuning motion sensitivity

If you get too many false triggers, the most effective knob is **`confirm_frames`** —
requiring motion across several consecutive frames suppresses single-frame sensor
noise and lighting flicker. Raising `min_area` ignores small movements, and raising
`threshold` ignores subtle pixel changes.

### Snapshots

`/cctv snap` sends the current picture. If CCTV is stopped, it opens the camera briefly and
combines a few frames into a cleaner still.

### Which chat apps

Alerts go to the chat Hermes calls home, or to `alerts.send_to`, such as `discord:#home`.
Hermes delivers photos and clips to Telegram, Discord, WhatsApp, Signal, Matrix, WeChat and
Lark/Feishu. Slack, Teams, LINE, WeCom and email get the text only. Only Telegram has been
tried with this project.

## Uninstall

```bash
./hermes-cctv stop
hermes cron list             # then: hermes cron remove <id of "CCTV Motion Alerts">
rm -r ~/.hermes/plugins/hermes-cctv ~/.hermes/skills/hermes-cctv ~/.hermes/scripts/cctv-notify.py
```

Your footage stays in `~/hermes-cctv`, and settings, events and face data in
`~/.hermes/cctv`. Delete those folders too if you want them gone.

## Development

```bash
# Install dev dependencies
pip install -e ".[dev]"

# Run tests
pytest

# Run tests with coverage
pytest --cov=hermes_cctv --cov-report=term
```

## License

MIT — see [LICENSE](LICENSE).

The optional models are not part of this repository. They are downloaded from
[OpenCV Zoo](https://github.com/opencv/opencv_zoo), each under its own licence there.
