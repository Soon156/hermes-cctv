---
name: hermes-cctv
description: Control the Hermes CCTV daemon and lead its chat setup. Use when the user wants to set up or reconfigure CCTV, see its current config, choose what it detects, records and alerts on, use or save presets, set silent / active / off hours, watch live, mute or resume CCTV alerts, or sends photos of a person for the CCTV to recognise ("add this as Mum to CCTV"), and to list or forget recognised people.
---

# Hermes CCTV Control

## Project location — resolve this first

The project may live in different places. Run this before anything else and use
the result as `<root>` everywhere below:

```bash
for d in "$(cat ~/.hermes/cctv/project_path 2>/dev/null)" ~/hermes-cctv ~/Developer/hermes-cctv; do
  [ -f "$d/hermes_cctv/cctv.py" ] && echo "ROOT: $d" && break
done
```

`~/hermes-cctv/` can exist while holding only `clips/` and `snapshots/`; that is
the recordings folder, not the project. **A missing path does not mean the
daemon is missing.** Runtime state is always in `~/.hermes/cctv/`.

All settings go through one command, called `manage` below:

```bash
cd <root> && venv/bin/python3 -m hermes_cctv.manage <arguments>
```

**Never write or edit `config.yaml` yourself.** `manage` checks values and keeps
the user's comments and other settings.

## Chat-Based Interactive Setup

Triggered by `/cctv setup` or any request to set up or change CCTV. Use the
`clarify` tool, **one question at a time**. Always show the current value and
always offer "Keep current". Do not save anything until Step 7.

If the user only wants one thing changed (for example "mute CCTV at night"), go
straight to that step, then Step 7.

### Step 0 — Show where things stand
```bash
cd <root> && venv/bin/python3 -m hermes_cctv.manage status
cd <root> && venv/bin/python3 -m hermes_cctv.manage preset
cd <root> && venv/bin/python3 -m hermes_cctv.manage schedule
cd <root> && venv/bin/python3 -m hermes_cctv.manage faces list
```
Summarise this in a few plain lines, then ask:
> What would you like to set up? Everything / What to detect and alert on / Silent hours / People to recognise

### Step 1 — Pick a preset
| Preset | Detects | Records | Alerts on | Sends | Download |
|---|---|---|---|---|---|
| basic | any movement | on movement | movement | photo + clip | none |
| balanced | people | all the time | people | photo + clip | 36 MB |
| quiet | people | all the time | strangers only | photo | 36 MB + 39 MB, and someone enrolled |

Offer these, any presets the user saved, "Keep current" and "Customise". For
Customise, ask about one choice at a time: `detect`, `record`, `alert`,
`alert-send`, then `sound` and `watermark`. Afterwards offer to keep the result
with `manage preset save <name>`.

### Step 2 — Downloads, only if the choice needs one
`manage` refuses a choice whose model is missing and says its size and source.
**Never run `manage download` without a clear yes.** After a no, offer `basic`.
`nanodet` (4 MB) is a lighter alternative to `yolox` (36 MB): `manage model nanodet`.

### Step 3 — Camera (only if asked, or if there is no picture)
```bash
cd <root> && venv/bin/python3 scripts/detect-cameras.py
```
Set `camera.device_id`, `camera.width` and `camera.height` (1280x720 recommended).
If movement alerts are too frequent, set `motion.threshold` / `motion.min_area` to
40 / 5000; if too few, 20 / 1000. Medium is 30 / 2500.

### Step 4 — Silent and active hours
Explain the three modes:
- **active** — records and sends alerts
- **silent** — records, alerts muted (an unknown face can still alert, see Step 6)
- **off** — camera released, nothing recorded

Ask when alerts should be muted and accept plain words. Turn the answer into
rules, and read them back in words ("Silent on weekdays, 6pm to 11pm"). Ask if a
time is ambiguous, such as "10 to 7".

- `days`: `daily`, `weekdays`, `weekends`, or a list such as `["mon","wed"]`
- Times are 24-hour `HH:MM`, local to the computer.
- Overnight ranges work (`22:00` to `07:00`) and belong to the day they start.
- The first matching rule wins; `schedule.default` covers all other times.

`schedule.rules` replaces the whole list, so include existing rules to keep.

### Step 5 — People to recognise
Ask: "Is there anyone the CCTV should recognise?" If yes, follow
**Enrolling a Person** for each one. If no, move on.

### Step 6 — Alert rules (optional)
What to alert on was chosen in Step 1. These refine it. Each is `always`, `schedule` (only while active) or `never`:
- `alerts.known` — only recognised people seen (default `never`)
- `alerts.unknown` — someone not recognised (default `always`, **even in silent
  time**; tell the user this)
- `alerts.no_face` — nobody recognised either way (default `schedule`)

`known` and `unknown` only matter once somebody is enrolled.

### Step 7 — Confirm, then save
Write only the changed settings to a temporary JSON file with the write_file tool:
```json
{
  "motion.threshold": 30,
  "schedule.default": "active",
  "schedule.rules": [
    {"days": "weekdays", "from": "18:00", "to": "23:00", "mode": "silent"}
  ]
}
```
Preview it, show the user the list of changes, and ask them to confirm:
```bash
cd <root> && venv/bin/python3 -m hermes_cctv.manage config apply <file> --dry-run
```
Only after a clear yes, run it again without `--dry-run` and delete the file. If a
value is refused, explain the message and ask again; do not work around it.

No restart is needed; the daemon picks changes up within a few seconds.

### Step 8 — Permission, then check it is running
Permission prompts appear **on the computer's own screen**, not in this chat. Before
starting CCTV, or turning sound on, tell the user someone must be there to click
Allow, and wait until they are ready. Then:
```bash
cd <root> && bash ./hermes-cctv install     # starts now and on every login
cd <root> && venv/bin/python3 -m hermes_cctv.manage status
```
- "Camera: waiting for permission": ask them to click Allow, then check again.
- "Camera: not allowed": System Settings > Privacy & Security > Camera (or
  Microphone), turn on the Python entry, then `bash ./hermes-cctv restart`.
- "Camera: on" and "Recording: yes": it works.

Video is recorded even while a microphone request is unanswered.
Ask the user to walk past the camera, and confirm the alert arrived.

Then check that a "CCTV Motion Alerts" cron job exists. If not, create it here so
alerts come to this chat:
```
cronjob(action='create', name='CCTV Motion Alerts', schedule='every 1m', script='cctv-notify.py', no_agent=true, deliver='origin', repeat=0)
```
Finish with a short summary of what is now set.

## Enrolling a Person

Used for `/cctv enroll <name>`, setup Step 5, or photos sent with something like
"add this as Mum to CCTV".

1. **Before asking for photos**, say once: recognition runs on their computer and
   only a numeric face signature is stored, but photos sent here also pass through
   this chat service and possibly the AI provider. To avoid that they can put
   photos in a folder on the computer and tell you its path.
2. Get the name, and confirm the person is happy to be recognised.
3. Ask for 3–5 clear photos of **only that person**: facing the camera, with
   different light or expressions.
4. Find the photo paths in the conversation: `[Image attached at: <path>]` or
   `image_url: <path>`. Use exactly those paths; never guess, and never search
   the image cache, which holds other people's photos. If several people's photos
   are in the chat, ask which belong to whom. Hermes removes cached photos after
   about a day, so enrol them now.
5. If it reports missing models, ask before downloading them (39 MB, from
   OpenCV's GitHub): `manage download faces`.
6. Enrol, with the name and every path in single quotes:
   ```bash
   cd <root> && venv/bin/python3 -m hermes_cctv.manage faces add 'Mum' '<path1>' '<path2>'
   ```
   A folder path works too.
7. Tell the user how many were accepted, and the reason for each rejected photo.
   Ask for more if fewer than 3 are stored. Sending more later adds to that person.
8. No restart is needed; new people count from the next clip. If the daemon log
   said "face recognition is off", restart it once.

Never judge identity yourself from a photo. Only `manage` decides who matches.

To see how a photo would be judged: `manage faces check '<path>'`.

### Forgetting someone
Confirm the name, then `manage faces forget 'Mum'`. This permanently deletes
their face data; clips already recorded stay.

## Changing the mode for now

| User says | Run |
|---|---|
| "mute CCTV for 2 hours" | `manage mode silent 2h` |
| "silent until 7am" | `manage mode silent until 07:00` |
| "alerts back on" (ignore schedule) | `manage mode active` |
| "turn the camera off until 6pm" | `manage mode off until 18:00` |
| "follow the schedule again" | `manage mode auto` |

Without a time it stays until changed; say so.

## Gateway Commands (plugin-backed)

The plugin answers these directly, without the agent. Without a value, the choice
commands show the options and the current one. `manage` takes the same words.

| Command | What it does |
|---|---|
| `/cctv` or `/cctv status` | Running or stopped, camera, recording, choices, mode |
| `/cctv snap` · `config` · `help` | A still picture · every setting · command list |
| `/cctv live on [2h]` · `live off` | Private live link for the home network; stays on until `live off`, or add a time such as `2h` or `30m` |
| `/cctv preset [name]` · `preset save <name>` · `preset delete <name>` | Use, keep or remove a set of choices |
| `/cctv detect motion` · `person` · `ai` | How to detect |
| `/cctv model yolox` · `nanodet` | Which person model |
| `/cctv record always` · `motion` · `person` | What to record |
| `/cctv alert motion` · `person` · `stranger` · `none` | What to alert on |
| `/cctv alert-send photo` · `clip` · `both` | What an alert contains |
| `/cctv blocked on` · `off` | Alert when the camera is covered or moved (on by default) |
| `/cctv sound on` · `off` | Record sound |
| `/cctv watermark on` · `off` · `<text>` | Date, time and optional words on the picture |
| `/cctv schedule` · `schedule add weekdays 6pm-11pm silent` · `remove <n>` · `clear` · `default <mode>` | Weekly hours: days, time, then what to do (any order) |
| `/cctv active`, `silent`, `off` `[2h` or `until 07:00]` · `auto` | Override the schedule · follow it again |
| `/cctv faces` · `forget <name>` | Who is recognised · delete a person's face data |
| `/cctv ai` · `ai url <address>` · `ai model <name>` · `ai test` | AI server for `detect ai` |
| `/cctv download [name]` | List or download models |
| `/cctv install`, `start`, `pause`, `stop`, `restart`, `update` | Daemon lifecycle |
| `/cctv notify-on`, `notify-off`, `notify-status` | Switch **all** alerts, including strangers |

`/cctv setup` and `/cctv enroll <name>` are passed to you as normal messages.

## Starting the daemon — `install` before `start`

`install` registers the service (starts on login, restarts on crash). `start` on
an unregistered service runs it for this boot only. Confirm with a process check:

```bash
pgrep -fl "hermes_cctv.cctv"
```

macOS has no `timeout` binary — don't wrap these calls in `timeout 20 <cmd>`.

`pause` stops it until the next login. `stop` also removes auto-start.

## AI detection

`detect ai` sends a few still pictures to an OpenAI-compatible server while something
moves. It is not a video stream. Before switching it on, tell the user where the
pictures go: a server on their own network (Ollama, LM Studio) keeps them at home,
any other sends them over the internet. The model must accept images.
**Never ask for, accept or repeat an API key in chat.** The user types it on the
computer: `cd <root> && venv/bin/python3 -m hermes_cctv.manage ai key`. If the server
fails, CCTV falls back to the local model, or to plain movement, and says so once.

## Live view

The link works only on the home network, is not encrypted, and lets anyone there who
has it watch. It stays on until `live off` unless a time is
given (`2h`, `30m`). `live on` again replaces the old link. Never post it in a group chat.

## Notification Behavior

- The photo is sent within seconds, then the clip as a second message with the same
  tags. `#person #dec28 #dec28at011131` = kind, day, that one event; tap or search them. Hermes can't edit a sent message.
  - `📹 Movement` · `🚶 Person` · `⚠️ Unknown person`
- One alert per visit. A visit lasts until `post_motion_padding` (15s) without activity.
- Then quiet for `alerts.cooldown_seconds` (300). Only a stranger can break this or add
  a second alert to a visit, and strangers at most once a minute.
- With people enrolled, CCTV waits up to 4 seconds to recognise a face first. Someone
  known who arrives with their back to the camera can still cause a "Person" alert.
- `🔧 CCTV:` messages report camera, microphone, AI or recording trouble.
- Alerts are sent by the daemon. If that fails, the cron job retries within a minute.
- Times are the computer's local time.

## Where footage is

- `~/hermes-cctv/history/` — continuous 10-second files, oldest overwritten at
  `recording.history_gb` (20). With `record motion` or `person` only the last few
  minutes are held, to cut clips from.
- `~/hermes-cctv/clips/` and `snapshots/` — saved clips and alert photos, kept for
  `recording.keep_days` (30) within `recording.max_storage_mb`.

## Limits to be honest about

Darkness, distance, masks and side views cause misses, and a printed photo can
fool recognition. It reduces alerts; it must not be used to unlock anything.
Lookalikes, such as siblings, can be confused: raise `faces.match_threshold` (for
example to 0.45). If a known person is often called unknown, add more photos
taken by the CCTV camera itself.

## Troubleshooting & Pitfalls

See `references/pitfalls.md` for implementation issues and fixes, and
`references/recording-and-notification-flow.md` for how the daemon works.

- **"No such file or directory"**: wrong root. See "Project location".
- **No alerts at all**: check `manage status` (running? alerts on? silent?), then the
  latest lines of `events.jsonl`: `"sent": false` means Hermes refused it. Set
  `alerts.send_to` if they should go to another chat.
- **"face recognition is off"** in the log: run `manage models`.
- **Design principle**: every setting has a default, so commented-out keys must
  work. When they don't, fix the code, not the config.
