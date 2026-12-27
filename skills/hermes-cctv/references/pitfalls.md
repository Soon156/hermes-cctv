# CCTV Implementation Pitfalls

> Notes on recording, notifications, clip merging and audio fallback below describe the
> first version. See `recording-and-notification-flow.md` for how it works now.

## YAML config: `None` when all keys commented out

**Symptom:** `AttributeError: 'NoneType' object has no attribute 'get'` when a config section
exists but every key inside it is commented out.

**Root cause:** `yaml.safe_load()` returns `None` (not `{}`) for sections like:
```yaml
hermes:
  # control_file: ~/.hermes/cctv/control
  # events_file: ~/.hermes/cctv/events.jsonl
```

**Fix in `config_loader.py`:**
```python
# Before — crashes on None
r = raw["recording"]
h = raw["hermes"]

# After — safely falls through to defaults
r = raw["recording"] or {}
h = raw["hermes"] or {}
```

The `or {}` turns `None` into an empty dict, so every `.get()` call falls through
to its default. The dataclass defaults and the `.get()` defaults form a double
safety net — the code is resilient whether the section is missing entirely, empty,
or partially populated.

## Motion detector: asymmetric debounce causes clip fragmentation

**Symptom:** Back-to-back 4–5 second clips instead of one continuous clip per motion
event. The person never left the frame, but the clip split anyway.

**Root cause:** `MotionDetector.detect()` used asymmetric debounce:
- Rising edge: needs `confirm_frames` (default 3) consecutive active frames to start
- Falling edge: **0 frames** — a single inactive frame resets `_active_streak` to 0

Any single-frame flicker (lighting change, brief occlusion, sensor noise) instantly
drops motion to False. The `post_motion_padding` countdown finishes, the clip
finalizes mid-event, and a new clip starts on the next active frame.

**Fix in `motion.py`:**
```python
# Before — instant drop on any inactive frame
if frame_active:
    self._active_streak += 1
else:
    self._active_streak = 0

# After — symmetric debounce
if frame_active:
    self._active_streak += 1
    self._inactive_streak = 0
else:
    self._inactive_streak += 1
    if self._inactive_streak >= self.confirm_frames:
        self._active_streak = 0
```

Motion now requires `confirm_frames` inactive frames to **stop** reporting motion,
matching the rising-edge threshold. Brief dropouts no longer kill the clip.

## Notification design: video-only, local time

The daemon no longer writes `motion_triggered` events — only `motion_clip` events
(when a clip finishes recording). The `cctv-notify.py` cron script delivers a
single human-readable message per clip:

```
📹 2026-06-23 08:55:25 PM — motion_2026-06-23_20-55-20_1eea40b7.mp4
MEDIA:/path/to/clip.mp4
```

Snapshots are still saved to `~/hermes-cctv/snapshots/` at motion start for
reference, but no notification is sent for them. The `notify_cooldown_seconds`
config field exists but is currently unused (kept for future re-enable of
motion-start notifications).

Timestamps use `datetime.now().astimezone()` — the machine's local timezone,
formatted as `%Y-%m-%d %I:%M:%S %p`.

## Clip merging via post_motion_padding

`post_motion_padding` (default 15s) acts as a merge window. If motion returns
during the padding countdown, `_last_motion_time` is refreshed and the same
clip continues — no split, no new notification. Only when motion is absent for
the full padding duration does the clip finalize. Increase this value for fewer,
longer clips; decrease for faster clip turnaround after genuine motion ends.

## iPhone/iOS cannot play MPEG-4 Part 2 (mp4v) video

**Symptom:** Clips play fine on Android, desktop browsers, and VLC, but iPhone
Safari / native Photos player shows a black screen, spinner, or "unsupported format."

**Root cause:** The old recorder used `cv2.VideoWriter` with the `mp4v` FourCC,
which produces **MPEG-4 Part 2 (Simple Profile)** video in an MP4 container.
Apple's VideoToolbox hardware decoder on iOS **only** supports H.264 (`avc1`)
and HEVC (`hvc1`) in MP4/MOV containers.  MPEG-4 Part 2 in `.mp4` is rejected
outright — no fallback, no software decode path.

Android uses software FFmpeg decoders with broad codec support, so it plays
everything.  This asymmetry is why "Android works, iPhone doesn't."

**Fix — switch to ffmpeg pipe with H.264:**
The recorder now spawns an `ffmpeg` subprocess instead of using
`cv2.VideoWriter`.  Raw BGR frames are piped to ffmpeg stdin, and ffmpeg
handles H.264 encoding via `libx264`:

```python
# recorder.py — _build_ffmpeg_cmd()
cmd = [
    "ffmpeg", "-y",
    "-f", "rawvideo",
    "-pixel_format", "bgr24",
    "-video_size", f"{width}x{height}",
    "-framerate", str(fps),
    "-i", "pipe:0",          # video frames via stdin
    "-f", "avfoundation",
    "-i", audio_device,      # mic input (AVFoundation)
    "-c:v", "libx264",
    "-preset", "ultrafast",
    "-crf", "23",
    "-pix_fmt", "yuv420p",
    "-c:a", "aac", "-b:a", "128k",
    "-movflags", "+faststart",
    "-shortest",             # stop when stdin closes
    output_path,
]
```

Key decisions:
- `libx264` + `ultrafast` preset: fast enough for real-time 30fps CCTV, acceptable quality
- `-crf 23`: good quality/size balance (was ~6 Mbps at `mp4v` raw, now ~6–8 Mbps with better visual quality)
- `-shortest`: ffmpeg stops when stdin closes → `_stop_recording()` closes stdin, ffmpeg finalizes
- `-movflags +faststart`: moov atom at front of file → instant playback start on web/mobile
- `pix_fmt yuv420p`: maximum compatibility (hardware decoders on all platforms)

**Verification:** `ffprobe` confirms the stream is `h264` with `avc1` tag.
iPhone plays it natively.  Android and desktop browsers still work (H.264 is
the most widely supported codec).

## Encoding fallback: audio failure → video-only

If ffmpeg fails to start with audio (mic not available, permission denied),
the recorder retries with `audio_enabled=False`.  This is transparent —
the user still gets video, just without audio.  The failure is logged once.

If ffmpeg itself is not found at all (`shutil.which("ffmpeg")` is None),
audio is disabled and a warning is printed at Recorder init time.

## Design principle: defaults over required config

When all values in a config section have sensible defaults (both at the
dataclass level and at the `.get()` call site), the YAML keys should be
optional — commented out should work. The code must handle `None` for
sections with zero active keys.
