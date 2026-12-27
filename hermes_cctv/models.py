"""Optional model files, downloaded only when a chosen feature needs them."""
from __future__ import annotations

import hashlib
import os
import urllib.request
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_MODELS_DIR = PROJECT_DIR / "models"
SOURCE = "OpenCV's model collection on GitHub"

_ZOO = "https://github.com/opencv/opencv_zoo/raw/main/models"
DETECTOR_FILE = "face_detection_yunet_2023mar.onnx"
RECOGNIZER_FILE = "face_recognition_sface_2021dec.onnx"
YOLOX_FILE = "object_detection_yolox_2022nov.onnx"
NANODET_FILE = "object_detection_nanodet_2022nov.onnx"

MODELS = {
    DETECTOR_FILE: (
        f"{_ZOO}/face_detection_yunet/{DETECTOR_FILE}",
        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
    ),
    RECOGNIZER_FILE: (
        f"{_ZOO}/face_recognition_sface/{RECOGNIZER_FILE}",
        "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79",
    ),
    YOLOX_FILE: (
        f"{_ZOO}/object_detection_yolox/{YOLOX_FILE}",
        "c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063",
    ),
    NANODET_FILE: (
        f"{_ZOO}/object_detection_nanodet/{NANODET_FILE}",
        "4b82da9944b88577175ee23a459dce2e26e6e4be573def65b1055dc2d9720186",
    ),
}

# name: (files, download size in MB, what it is for)
GROUPS = {
    "faces": ((DETECTOR_FILE, RECOGNIZER_FILE), 39, "recognising people you enrol"),
    "yolox": ((YOLOX_FILE,), 36, "person detection, more accurate"),
    "nanodet": ((NANODET_FILE,), 4, "person detection, lighter"),
}
PERSON_MODELS = ("yolox", "nanodet")


class ModelError(Exception):
    """A model is missing or unusable; the message is user-facing."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def missing_models(group: str, models_dir: Path = DEFAULT_MODELS_DIR) -> list[str]:
    return [name for name in GROUPS[group][0] if not (models_dir / name).is_file()]


def installed(group: str, models_dir: Path = DEFAULT_MODELS_DIR) -> bool:
    return not missing_models(group, models_dir)


def download(group: str, models_dir: Path = DEFAULT_MODELS_DIR) -> list[str]:
    """Download absent or damaged files of a group, verifying each checksum."""
    models_dir.mkdir(parents=True, exist_ok=True)
    fetched = []
    for name in GROUPS[group][0]:
        url, expected = MODELS[name]
        target = models_dir / name
        if target.is_file() and _sha256(target) == expected:
            continue
        part = target.with_suffix(".part")
        try:
            with urllib.request.urlopen(url, timeout=30) as response, open(part, "wb") as out:
                while chunk := response.read(1 << 20):
                    out.write(chunk)
            if _sha256(part) != expected:
                raise ModelError(f"Checksum mismatch for {name}; the download was discarded.")
            os.replace(part, target)
        except OSError as e:
            raise ModelError(f"Could not download {name}: {e}") from e
        finally:
            part.unlink(missing_ok=True)
        fetched.append(name)
    return fetched
