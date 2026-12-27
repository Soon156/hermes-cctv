"""Local face detection, enrolment and recognition (OpenCV YuNet + SFace).

Only numeric face signatures are stored; enrolment photos are never copied.
"""
from __future__ import annotations

import hashlib
import json
import os
import queue
import sys
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .alerts import FaceSummary
from .models import DEFAULT_MODELS_DIR, DETECTOR_FILE, RECOGNIZER_FILE, ModelError, missing_models
from .schedule import write_private

MAX_PHOTOS_PER_PERSON = 20
ENROLL_MIN_FACE = 80        # px, shorter side of the face in the original photo
ENROLL_MIN_SHARPNESS = 40   # variance of the Laplacian on the aligned 112x112 face
_DETECT_SIZE = 640          # longest side given to the detector


class FaceError(ModelError):
    """A face operation could not be completed; the message is user-facing."""


# ── Detection and embedding ─────────────────────────────


@dataclass
class Face:
    box: tuple[float, float, float, float]  # x, y, w, h in the source image
    embedding: np.ndarray                   # unit length
    sharpness: float
    frontal: bool

    @property
    def size(self) -> float:
        return min(self.box[2], self.box[3])


class FaceEngine:
    """Finds faces and turns each into a comparable vector. Not thread-safe."""

    def __init__(self, models_dir: Path = DEFAULT_MODELS_DIR, score: float = 0.8) -> None:
        absent = missing_models("faces", models_dir)
        if absent:
            raise FaceError(f"Face models are missing from {models_dir}: {', '.join(absent)}")
        try:
            self._detector = cv2.FaceDetectorYN.create(
                str(models_dir / DETECTOR_FILE), "", (320, 320), score)
            self._recognizer = cv2.FaceRecognizerSF.create(str(models_dir / RECOGNIZER_FILE), "")
        except cv2.error as e:
            raise FaceError(f"Could not load the face models: {e}") from e

    def faces(self, image: np.ndarray) -> list[Face]:
        height, width = image.shape[:2]
        scale = min(1.0, _DETECT_SIZE / max(height, width))
        small = image if scale == 1.0 else cv2.resize(
            image, (max(1, round(width * scale)), max(1, round(height * scale))),
            interpolation=cv2.INTER_AREA)
        self._detector.setInputSize((small.shape[1], small.shape[0]))
        _, rows = self._detector.detect(small)
        found = []
        for row in rows if rows is not None else []:
            row = row.copy()
            row[:14] /= scale  # align from the full-resolution image
            aligned = self._recognizer.alignCrop(image, row)
            vector = self._recognizer.feature(aligned).flatten()
            vector = vector / max(float(np.linalg.norm(vector)), 1e-9)
            gray = cv2.cvtColor(aligned, cv2.COLOR_BGR2GRAY)
            x, y, w, h = (float(v) for v in row[:4])
            found.append(Face((x, y, w, h), vector,
                              float(cv2.Laplacian(gray, cv2.CV_64F).var()), _is_frontal(row)))
        return found


def _is_frontal(row: np.ndarray) -> bool:
    """True when the nose sits between the eyes and the eyes are well apart."""
    eyes = sorted((float(row[4]), float(row[6])))
    gap = eyes[1] - eyes[0]
    if gap < 0.25 * float(row[2]):
        return False
    return eyes[0] + 0.15 * gap < float(row[8]) < eyes[1] - 0.15 * gap


def load_photo(path: str | Path) -> np.ndarray:
    try:
        data = np.fromfile(str(Path(path).expanduser()), dtype=np.uint8)
    except OSError as e:
        raise FaceError(f"cannot read the file ({e.strerror or e})") from e
    image = cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None
    if image is None:
        raise FaceError("not a readable image (use JPG, PNG or WebP)")
    return image


# ── Enrolled people ─────────────────────────────────────


def clean_name(name: str) -> str:
    name = " ".join(unicodedata.normalize("NFC", name).split())
    if not 1 <= len(name) <= 40:
        raise FaceError("A name must be 1 to 40 characters long.")
    if any(unicodedata.category(c).startswith("C") for c in name) or not any(c.isalnum() for c in name):
        raise FaceError("That name contains characters that can't be used.")
    return name


@dataclass
class Person:
    name: str
    embeddings: np.ndarray  # one row per photo
    added: str = ""


class FaceStore:
    """One private JSON file of face signatures per person."""

    def __init__(self, directory: str | Path) -> None:
        self._dir = Path(directory).expanduser()

    def _path(self, name: str) -> Path:
        key = hashlib.sha256(clean_name(name).casefold().encode()).hexdigest()[:16]
        return self._dir / f"{key}.json"

    def version(self) -> tuple:
        """Changes whenever anyone is added, updated or removed."""
        try:
            return tuple(sorted((p.name, p.stat().st_mtime_ns) for p in self._dir.glob("*.json")))
        except OSError:
            return ()

    def people(self) -> list[Person]:
        result = []
        for path in sorted(self._dir.glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                vectors = np.asarray(raw["embeddings"], dtype=np.float32)
                if raw.get("model") != RECOGNIZER_FILE or vectors.ndim != 2:
                    raise ValueError("incompatible face data")
                result.append(Person(str(raw["name"]), vectors, str(raw.get("added", ""))))
            except (OSError, ValueError, KeyError, TypeError) as e:
                print(f"Warning: ignoring face file {path.name}: {e}", file=sys.stderr)
        return sorted(result, key=lambda p: p.name.casefold())

    def get(self, name: str) -> Person | None:
        key = clean_name(name).casefold()
        return next((p for p in self.people() if p.name.casefold() == key), None)

    def save(self, person: Person) -> None:
        path = self._path(person.name)
        self._dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self._dir, 0o700)
        write_private(path, json.dumps({
            "name": person.name,
            "added": person.added or time.strftime("%Y-%m-%d"),
            "model": RECOGNIZER_FILE,
            "embeddings": [[round(float(v), 6) for v in row] for row in person.embeddings],
        }, ensure_ascii=False))

    def forget(self, name: str) -> bool:
        try:
            self._path(name).unlink()
            return True
        except FileNotFoundError:
            return False


def best_match(embedding: np.ndarray, people: list[Person]) -> tuple[str | None, float]:
    """Closest enrolled person and their cosine similarity."""
    best: tuple[str | None, float] = (None, -1.0)
    for person in people:
        score = float(np.max(person.embeddings @ embedding))
        if score > best[1]:
            best = (person.name, score)
    return best


def expand_photos(paths: list[str]) -> list[Path]:
    """Expand folders into the images directly inside them."""
    photos: list[Path] = []
    for raw in paths:
        path = Path(raw).expanduser()
        if path.is_dir():
            photos += sorted(p for p in path.iterdir()
                             if p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".bmp"})
        else:
            photos.append(path)
    return photos


def enroll(engine: Any, store: FaceStore, name: str, photos: list[Path],
           threshold: float) -> dict[str, Any]:
    """Add photos to a person, explaining every photo that is rejected."""
    name = clean_name(name)
    if not photos:
        raise FaceError("No photos were given.")
    existing = store.get(name)
    others = [p for p in store.people() if existing is None or p.name != existing.name]
    vectors = list(existing.embeddings) if existing else []
    accepted, rejected = [], []

    for photo in photos:
        try:
            if len(vectors) >= MAX_PHOTOS_PER_PERSON:
                raise FaceError(f"already have the maximum of {MAX_PHOTOS_PER_PERSON} photos")
            faces = engine.faces(load_photo(photo))
            if not faces:
                raise FaceError("no face found")
            if len(faces) > 1:
                raise FaceError(f"{len(faces)} faces found; send a photo of just one person")
            face = faces[0]
            if face.size < ENROLL_MIN_FACE:
                raise FaceError("the face is too small; move closer or crop the photo")
            if not face.frontal:
                raise FaceError("the face is turned too far away; look towards the camera")
            if face.sharpness < ENROLL_MIN_SHARPNESS:
                raise FaceError("the face is too blurry")
            other, score = best_match(face.embedding, others)
            if other and score >= threshold:
                raise FaceError(f"this looks like {other}, who is already enrolled")
            if vectors:
                same = float(np.max(np.stack(vectors) @ face.embedding))
                if same > 0.999:
                    raise FaceError("this photo was already added")
                if same < threshold:
                    raise FaceError(f"this doesn't look like the other photos of {name}")
            vectors.append(face.embedding)
            accepted.append(str(photo))
        except FaceError as e:
            rejected.append({"photo": str(photo), "reason": str(e)})

    if accepted:
        store.save(Person(existing.name if existing else name, np.stack(vectors),
                          existing.added if existing else ""))
    return {"name": existing.name if existing else name, "accepted": accepted,
            "rejected": rejected, "total_photos": len(vectors)}


# ── Recognition during a clip ───────────────────────────


@dataclass
class _Track:
    """One person followed across the sampled frames of a clip."""

    box: tuple[float, float, float, float]
    embedding: np.ndarray
    seen_at: float
    hits: int = 0
    votes: dict[str, int] = field(default_factory=dict)


def _overlap(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    w = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    h = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    return w * h / (a[2] * a[3] + b[2] * b[3] - w * h)


class ClipFaces:
    """Combines faces from several frames so one bad frame decides nothing.

    A person needs 2 matching frames, and at least a quarter of their frames,
    to count as known. A face seen in 3 frames without that is unknown.
    """

    KNOWN_HITS = 2
    KNOWN_SHARE = 0.25
    UNKNOWN_HITS = 3
    LINK_SECONDS = 1.5

    def __init__(self, people: list[Person], threshold: float, min_face: int) -> None:
        self._people = people
        self._threshold = threshold
        self._min_face = min_face
        self._tracks: list[_Track] = []
        self._lock = threading.Lock()

    def add(self, faces: list[Face], now: float) -> None:
        with self._lock:
            self._add(faces, now)

    def _add(self, faces: list[Face], now: float) -> None:
        taken: set[int] = set()
        for face in faces:
            if face.size < self._min_face or not face.frontal:
                continue  # too little to judge; never counts as a stranger
            track = self._link(face, now, taken)
            taken.add(id(track))
            track.box, track.embedding, track.seen_at = face.box, face.embedding, now
            track.hits += 1
            name, score = best_match(face.embedding, self._people)
            if name and score >= self._threshold:
                track.votes[name] = track.votes.get(name, 0) + 1

    def _link(self, face: Face, now: float, taken: set[int]) -> _Track:
        free = [t for t in self._tracks if id(t) not in taken]
        for track in free:
            if now - track.seen_at <= self.LINK_SECONDS and _overlap(track.box, face.box) > 0.3:
                return track
        for track in free:
            if float(track.embedding @ face.embedding) >= self._threshold:
                return track
        track = _Track(face.box, face.embedding, now)
        self._tracks.append(track)
        return track

    def summary(self) -> FaceSummary:
        with self._lock:
            return self._summary()

    def _summary(self) -> FaceSummary:
        people: set[str] = set()
        unknown = 0
        for track in self._tracks:
            name = max(track.votes, key=lambda n: track.votes[n]) if track.votes else None
            votes = track.votes[name] if name else 0
            if name and votes >= self.KNOWN_HITS and votes >= self.KNOWN_SHARE * track.hits:
                people.add(name)
            elif track.hits >= self.UNKNOWN_HITS:
                unknown += 1
        return FaceSummary(sorted(people), unknown)


class FaceWorker:
    """Recognises faces on a background thread so recording never waits.

    Frames are dropped while the worker is busy. Any failure leaves an empty
    summary, which means the clip is alerted like ordinary motion.
    """

    def __init__(self, engine: Any, store: FaceStore, threshold: float,
                 min_face: int, sample_fps: float) -> None:
        self._engine = engine
        self._store = store
        self._threshold = threshold
        self._min_face = min_face
        self._interval = 1.0 / sample_fps
        self._people: list[Person] = []
        self._version: tuple | None = None
        self._clip: ClipFaces | None = None
        self._next_sample = 0.0
        self._failed = False
        self._queue: queue.Queue = queue.Queue(maxsize=1)
        self._thread = threading.Thread(target=self._work, name="faces", daemon=True)
        self._thread.start()

    def begin(self) -> None:
        """Start a new clip, picking up people enrolled since the last one."""
        version = self._store.version()
        if version != self._version:
            self._people = self._store.people()
            self._version = version
        # With nobody enrolled everyone would be a stranger, so stay out of it.
        self._clip = ClipFaces(self._people, self._threshold, self._min_face) if self._people else None
        self._next_sample = 0.0

    def submit(self, frame: np.ndarray) -> None:
        now = time.monotonic()
        if self._clip is None or now < self._next_sample or self._queue.full():
            return
        self._next_sample = now + self._interval
        self._queue.put_nowait((self._clip, frame.copy(), now))

    @property
    def ready(self) -> bool:
        """True while someone is enrolled, so faces can be told apart."""
        return self._clip is not None

    def current(self) -> FaceSummary:
        """Who has been seen so far, without waiting."""
        clip = self._clip
        return clip.summary() if clip else FaceSummary()

    def finish(self, timeout: float = 3.0) -> FaceSummary:
        """Wait briefly for queued frames, then report who was in the clip."""
        clip, self._clip = self._clip, None
        if clip is None:
            return FaceSummary()
        done = threading.Event()
        deadline = time.monotonic() + timeout
        try:
            self._queue.put(done, timeout=timeout)
        except queue.Full:
            print("Warning: face recognition is too slow; result may be incomplete", file=sys.stderr)
            return clip.summary()
        done.wait(max(0.0, deadline - time.monotonic()))
        return clip.summary()

    def close(self) -> None:
        try:
            self._queue.put(None, timeout=1)
        except queue.Full:
            return  # daemon thread; it ends with the process
        self._thread.join(timeout=3)

    def _work(self) -> None:
        while (item := self._queue.get()) is not None:
            if isinstance(item, threading.Event):
                item.set()
                continue
            clip, frame, now = item
            try:
                clip.add(self._engine.faces(frame), now)
            except Exception as e:  # recognition must never take recording down
                if not self._failed:
                    print(f"Warning: face recognition failed: {e}", file=sys.stderr)
                    self._failed = True
