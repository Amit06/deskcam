"""Where DeskCam keeps your data: settings, captures, the trace log and the face model.

Default: a "DeskCam" folder in your home directory. Override with the DESKCAM_HOME
environment variable. Nothing personal is stored inside the package itself.
"""
import os
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
STATIC_DIR = PACKAGE_DIR / "static"

DATA_DIR = Path(os.environ.get("DESKCAM_HOME") or Path.home() / "DeskCam")
SETTINGS_PATH = DATA_DIR / "settings.json"
CAPTURES = DATA_DIR / "captures"
MODELS = DATA_DIR / "models"
LOG_PATH = DATA_DIR / "deskcam.log"

YUNET_FILE = "face_detection_yunet_2023mar.onnx"
YUNET_PATH = MODELS / YUNET_FILE
YUNET_URL = ("https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/"
             + YUNET_FILE)
YUNET_SHA256 = "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"


def ensure():
    for d in (DATA_DIR, CAPTURES, MODELS):
        d.mkdir(parents=True, exist_ok=True)


def fetch_face_model():
    """Download OpenCV's YuNet face detector (Apache-2.0, about 230 KB) and verify its checksum."""
    import hashlib
    import urllib.request
    ensure()
    data = urllib.request.urlopen(YUNET_URL, timeout=60).read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != YUNET_SHA256:
        raise RuntimeError(f"checksum mismatch for {YUNET_FILE}: got {digest}")
    YUNET_PATH.write_bytes(data)
    return YUNET_PATH
