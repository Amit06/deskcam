"""DeskCam settings: one editable file, settings.json, in your DeskCam data folder (see paths.py).

Every value below is a default. settings.json only needs the keys you want to change;
anything missing falls back to these defaults. The app also writes its toggles
(flip, mask, source) back to settings.json, so changes made in the UI stick.

Secrets are NOT stored here: the Wi-Fi password lives in the OS credential store
(see credentials.py).
"""
import copy
import json
import threading

from .paths import SETTINGS_PATH, ensure

DEFAULTS = {
    "server": {
        "port": 5077,                 # DeskCam web UI / API: http://127.0.0.1:<port>
    },
    "source": "usb",                  # "usb" = USB webcam mode, "wifi" = RTMP stream from the camera
    "usb_camera": {
        "name": "UVC Camera",         # DirectShow device name (ffmpeg -list_devices true -f dshow -i dummy)
        "width": 1920, "height": 1080, "fps": 30,
    },
    "wifi_stream": {
        "rtmp_port": 1935,            # DeskCam listens here for the camera's RTMP stream
        "rtmp_path": "live/deskcam",  # full URL: rtmp://<this PC's LAN IP>:<port>/<path>
        "advertise_host": "",         # IP to give the camera; "" = auto-detect this PC's LAN IP
    },
    "dji": {                          # Bluetooth control of a DJI Osmo Action camera (camera_dji.py)
        "address": "",                # camera's Bluetooth address, e.g. "48:1C:B9:00:00:00"; "" = first match by name
        "name_prefix": "DJIAction",
        "pin": "dskc",                # 4 characters; shown on the camera when it asks to approve pairing
        "wifi_ssid": "",              # Wi-Fi the camera joins; "" = the network this PC is on
        "resolution": 1080,           # 480 | 720 | 1080
        "bitrate_kbps": 6000,         # Mimo's maximum is 6000
        "fps": 30,                    # 25 | 30
        "scan_seconds": 60,           # how long to look for the camera over Bluetooth
        "hold_after_start_s": 40,     # stay connected while the camera sets up the stream (~20 s)
    },
    "view": {
        "flip": False,                # vertical flip (for an upside-down mount)
        "mask_faces": False,          # pixelate faces in the live view and every capture
    },
    "capture": {
        "burst_frames": 10,           # frames grabbed per snapshot; the sharpest still ones are averaged
        "jpeg_quality": 95,
    },
    "hunt": {                         # Num 1 auto page capture
        "timeout_s": 25,
        "still_checks": 5,            # consecutive steady checks (0.15 s apart) before capturing
    },
    "hotkey": {
        "vk": 97,                     # Windows virtual-key code; 97 = Num 1 (Num Lock on). 0 disables it.
    },
}

_lock = threading.Lock()


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _read_file():
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        return {}
    # migrate the early flat format {"flip":…, "mask_faces":…, "source":…}
    view = raw.setdefault("view", {}) if isinstance(raw.get("view", {}), dict) else {}
    for old in ("flip", "mask_faces"):
        if old in raw and not isinstance(raw[old], dict):
            view[old] = raw.pop(old)
    return raw


def load():
    """Full settings: defaults overlaid with settings.json."""
    with _lock:
        return _merge(DEFAULTS, _read_file())


def get(path, default=None):
    """get("dji.bitrate_kbps") -> value."""
    node = load()
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def set(path, value):
    """set("view.flip", True): writes only that key into settings.json."""
    with _lock:
        raw = _read_file()
        node = raw
        parts = path.split(".")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
        ensure()
        with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump(raw, f, indent=2)


def write_full_template():
    """Write every setting (current values) into settings.json so it is easy to edit."""
    with _lock:
        full = _merge(DEFAULTS, _read_file())
        ensure()
        with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump(full, f, indent=2)
    return full
