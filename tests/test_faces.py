"""Tests for enrolment and recognition logic, using a stand-in for the models."""
from __future__ import annotations

import os
import time
from pathlib import Path

import cv2
import numpy as np
import pytest

from hermes_cctv import faces, models
from hermes_cctv.faces import (ClipFaces, Face, FaceError, FaceStore, FaceWorker, Person, best_match,
                               clean_name, enroll, expand_photos)


def _vector(axis: int, wobble: float = 0.0) -> np.ndarray:
    v = np.zeros(128, dtype=np.float32)
    v[axis] = 1.0
    v[100] = wobble
    return v / np.linalg.norm(v)


def _face(axis: int, *, x: float = 0, size: float = 120, wobble: float = 0.0,
          sharp: float = 500, frontal: bool = True) -> Face:
    return Face((x, 0, size, size), _vector(axis, wobble), sharp, frontal)


class FakeEngine:
    def __init__(self, *results: list[Face]) -> None:
        self.results = list(results)

    def faces(self, image: np.ndarray) -> list[Face]:
        result = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        if isinstance(result, Exception):
            raise result
        return result


def _photos(tmp_path: Path, count: int) -> list[Path]:
    paths = []
    for i in range(count):
        path = tmp_path / f"p{i}.png"
        cv2.imwrite(str(path), np.zeros((8, 8, 3), np.uint8))
        paths.append(path)
    return paths


@pytest.fixture
def store(tmp_path: Path) -> FaceStore:
    return FaceStore(tmp_path / "faces")


class TestEnroll:
    def test_enroll_then_add_more_then_forget(self, tmp_path: Path, store: FaceStore) -> None:
        photos = _photos(tmp_path, 3)
        result = enroll(FakeEngine([_face(0)], [_face(0, wobble=0.3)]), store, " Mum ", photos[:2], 0.4)
        assert (result["name"], len(result["accepted"]), result["rejected"]) == ("Mum", 2, [])
        again = enroll(FakeEngine([_face(0, wobble=0.6)]), store, "mum", photos[2:], 0.4)
        assert (again["name"], again["total_photos"]) == ("Mum", 3)
        assert [p.name for p in store.people()] == ["Mum"]
        assert store.forget("MUM") and store.people() == []
        assert not store.forget("Mum")

    @pytest.mark.parametrize("found, reason", [
        ([], "no face"),
        ([_face(0), _face(1)], "2 faces"),
        ([_face(0, size=30)], "too small"),
        ([_face(0, sharp=1)], "blurry"),
        ([_face(0, frontal=False)], "turned"),
    ])
    def test_unusable_photos_say_why(self, tmp_path: Path, store: FaceStore,
                                     found: list[Face], reason: str) -> None:
        result = enroll(FakeEngine(found), store, "Mum", _photos(tmp_path, 1), 0.4)
        assert reason in result["rejected"][0]["reason"]
        assert store.people() == []

    def test_wrong_person_duplicates_and_non_images(self, tmp_path: Path, store: FaceStore) -> None:
        photos = _photos(tmp_path, 3)
        enroll(FakeEngine([_face(0)]), store, "Mum", photos[:1], 0.4)
        clash = enroll(FakeEngine([_face(0)]), store, "Dad", photos[:1], 0.4)
        assert "looks like Mum" in clash["rejected"][0]["reason"]
        mixed = enroll(FakeEngine([_face(0)], [_face(5)]), store, "Mum", photos[:2], 0.4)
        assert "already added" in mixed["rejected"][0]["reason"]
        assert "doesn't look like" in mixed["rejected"][1]["reason"]
        text = tmp_path / "x.jpg"
        text.write_text("not an image")
        bad = enroll(FakeEngine([_face(0)]), store, "Mum", [text, tmp_path / "gone.jpg"], 0.4)
        assert "not a readable image" in bad["rejected"][0]["reason"]
        assert "cannot read" in bad["rejected"][1]["reason"]

    def test_names(self) -> None:
        assert clean_name("  Mei   Ling ") == "Mei Ling"
        assert clean_name("妈妈") == "妈妈"
        assert clean_name("a\nMEDIA:/etc/x") == "a MEDIA:/etc/x"  # always one line
        for bad in ("", "  ", "x" * 41, "a\x00b", "../"):
            with pytest.raises(FaceError):
                clean_name(bad)

    def test_folder_expansion(self, tmp_path: Path) -> None:
        photos = _photos(tmp_path, 2)
        (tmp_path / "notes.txt").write_text("x")
        assert expand_photos([str(tmp_path)]) == photos


class TestStore:
    @pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
    def test_files_are_private(self, store: FaceStore, tmp_path: Path) -> None:
        store.save(Person("Mum", np.stack([_vector(0)])))
        folder = tmp_path / "faces"
        assert folder.stat().st_mode & 0o077 == 0
        assert all(p.stat().st_mode & 0o077 == 0 for p in folder.iterdir())

    def test_damaged_file_does_not_hide_others(self, store: FaceStore, tmp_path: Path) -> None:
        store.save(Person("Mum", np.stack([_vector(0)])))
        (tmp_path / "faces" / "bad.json").write_text("{")
        assert [p.name for p in store.people()] == ["Mum"]


class TestClipFaces:
    people = [Person("Mum", np.stack([_vector(0)])), Person("Dad", np.stack([_vector(1)]))]

    def _clip(self) -> ClipFaces:
        return ClipFaces(self.people, 0.4, 60)

    def test_best_match(self) -> None:
        assert best_match(_vector(1), self.people)[0] == "Dad"
        assert best_match(_vector(1), []) == (None, -1.0)

    def test_known_needs_two_frames(self) -> None:
        clip = self._clip()
        clip.add([_face(0)], 0)
        assert clip.summary().people == []
        clip.add([_face(0)], 0.5)
        assert clip.summary().people == ["Mum"]

    def test_turning_away_does_not_make_someone_a_stranger(self) -> None:
        clip = self._clip()
        for i, axis in enumerate((0, 7, 0, 8, 9, 0)):
            clip.add([_face(axis, x=i * 5)], i * 0.5)
        assert (clip.summary().people, clip.summary().unknown) == (["Mum"], 0)

    def test_stranger_beside_known_person(self) -> None:
        clip = self._clip()
        for i in range(4):
            clip.add([_face(0), _face(9, x=400)], i * 0.5)
        assert (clip.summary().people, clip.summary().unknown) == (["Mum"], 1)

    def test_stranger_with_a_few_lucky_matches_stays_unknown(self) -> None:
        clip = self._clip()
        for i in range(20):
            clip.add([_face(0 if i < 2 else 9)], i * 0.5)
        assert (clip.summary().people, clip.summary().unknown) == ([], 1)

    def test_same_stranger_returning_counts_once(self) -> None:
        clip = self._clip()
        for start in (0, 60):
            for i in range(3):
                clip.add([_face(9, x=start * 10)], start + i * 0.5)
        assert clip.summary().unknown == 1

    def test_small_and_side_faces_are_ignored(self) -> None:
        clip = self._clip()
        for i in range(5):
            clip.add([_face(9, size=20), _face(8, x=300, frontal=False)], i * 0.5)
        assert clip.summary().unknown == 0


class TestWorker:
    def _run(self, engine: FakeEngine, store: FaceStore, frames: int = 4) -> faces.FaceSummary:
        worker = FaceWorker(engine, store, 0.4, 60, sample_fps=100)
        worker.begin()
        for _ in range(frames):
            worker.submit(np.zeros((8, 8, 3), np.uint8))
            time.sleep(0.03)
        result = worker.finish()
        worker.close()
        return result

    def test_recognises(self, store: FaceStore) -> None:
        store.save(Person("Mum", np.stack([_vector(0)])))
        assert self._run(FakeEngine([_face(0)]), store).people == ["Mum"]

    def test_nobody_enrolled_means_nobody_is_a_stranger(self, store: FaceStore) -> None:
        assert self._run(FakeEngine([_face(9)]), store).unknown == 0

    def test_failure_gives_an_empty_result(self, store: FaceStore) -> None:
        store.save(Person("Mum", np.stack([_vector(0)])))
        result = self._run(FakeEngine(RuntimeError("boom")), store)
        assert (result.people, result.unknown) == ([], 0)

    def test_new_people_are_used_from_the_next_clip(self, store: FaceStore) -> None:
        worker = FaceWorker(FakeEngine([_face(0)]), store, 0.4, 60, sample_fps=100)
        worker.begin()
        assert worker.finish().people == []
        store.save(Person("Mum", np.stack([_vector(0)])))
        worker.begin()
        for _ in range(4):
            worker.submit(np.zeros((8, 8, 3), np.uint8))
            time.sleep(0.03)
        assert worker.finish().people == ["Mum"]
        worker.close()


def test_download_rejects_a_bad_checksum(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "evil.onnx"
    source.write_bytes(b"not the model")
    monkeypatch.setattr(models, "MODELS", {"m.onnx": (source.as_uri(), "0" * 64)})
    monkeypatch.setattr(models, "GROUPS", {"test": (("m.onnx",), 1, "")})
    with pytest.raises(models.ModelError, match="Checksum"):
        models.download("test", tmp_path / "models")
    assert list((tmp_path / "models").iterdir()) == []


@pytest.mark.skipif(bool(models.missing_models("faces")), reason="face models not downloaded")
def test_real_models_load_and_find_no_face_in_noise() -> None:
    noise = np.random.default_rng(0).integers(0, 255, (480, 640, 3), dtype=np.uint8)
    assert faces.FaceEngine().faces(noise) == []
