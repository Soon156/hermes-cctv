# Recording & Notification Flow

```
Camera ─► watermark (optional) ─► SegmentRecorder ─► history/*.ts (10 s each)
   │                         └──► LiveView (only while someone watches)      │
   └─► MotionDetector ─► Visit ─► PresenceWorker (person / AI), FaceWorker   │
                           │                                                 │
                           ├─ alert ─► photo ─► hermes send                  │
                           ├─ alert ─► clip cut from history ◄───────────────┤
                           └─ end ───► clips/motion_*.mp4 (record: motion/person)
```

## Recording never waits

`recorder.py` keeps one ffmpeg running and writes 10-second MPEG-TS files named by UTC
start time. A TS file stays playable after a crash and can be read while being written.

- `feed()` puts frames in a queue; a separate thread writes to ffmpeg. Full queue: the
  frame is dropped, the camera loop goes on.
- A write stuck for 5 seconds means ffmpeg is stuck. It is killed and restarted, first
  without sound (the usual cause), then with the software encoder.
- Frames carry real arrival times, so a camera that slows down in the dark does not
  produce sped-up video.
- History: an earlier version joined the microphone in the same ffmpeg from the start.
  An unanswered macOS permission prompt then froze video, detection and shutdown.

## Permission

macOS gives permission to the program that asks, so the daemon asks, not setup.
`permissions.py` reads the recorded answer without prompting. The microphone is tried by
a separate short ffmpeg; sound joins the recording only once that succeeds. The result is
in `~/.hermes/cctv/status.json`, refreshed about every 10 seconds and removed on exit.
A camera that can't be opened is retried every 5 seconds rather than crashing.

## Visits and alerts

A visit starts with movement and ends after `post_motion_padding` seconds with neither
movement nor a person. Rules (`alerts.py`):

| Seen | Label | Allowed by |
|---|---|---|
| movement only | motion | `alerts.on: motion`, then `alerts.no_face` |
| a person | person | `on: motion/person`, then `alerts.no_face` |
| only enrolled people | known | `on: motion/person`, then `alerts.known` |
| an unknown face for 2 s | stranger | `on: motion/person/stranger`, then `alerts.unknown` |

One alert per visit; only a stranger adds a second. Afterwards `cooldown_seconds` of
quiet (strangers: at most 60 s). People and strangers seen are remembered for the whole
visit, so a label never flips back.

Person detection needs 2 sightings. If it fails, movement counts as a person: a false
alert is better than a missed one.

## Events

`~/.hermes/cctv/events.jsonl`, one JSON object per line:

| Type | Meaning |
|---|---|
| `alert` | `text`, `photo` or `clip`, `id`, `seen`, `sent` |
| `health` | something is wrong; `message` |
| `motion_clip` | a clip was saved (never sent by itself) |

The daemon sends with `hermes send`. Only if that fails is `notify` true, and
`cctv-notify.py` (cron, every minute) delivers it. `alerts.send_to: auto` uses the chat
that created the cron job, or else Telegram's home chat.

## Settings

Any edit to `config.yaml` is noticed within a second. `schedule` and `alerts` apply at
once; anything else makes the daemon stop cleanly and start again in the same process
(a few seconds without recording). Invalid edits are ignored with a warning.

## Storage

Every minute: history is trimmed to `history_gb`, or further to leave `min_free_gb` free;
clips and photos by `keep_days`, then `max_storage_mb`. Footage a waiting clip still needs
is never removed, and only files CCTV named itself are touched.
