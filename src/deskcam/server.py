"""DeskCam: one process owns the webcam; you use the browser UI, scripts and AI assistants use the HTTP API.

Run:   deskcam serve            (or: python -m deskcam serve; then open http://127.0.0.1:5077)
API:   GET /snap?mode=photo     -> sharp full-frame photo
       GET /snap?mode=doc       -> notebook/page: flattened + text-enhanced
       captures/latest.jpg always holds the newest capture.
"""
import collections
import datetime
import os
import subprocess
import sys
import threading
import time

import cv2
import numpy as np
from flask import Flask, Response, jsonify, request, send_from_directory

from . import config
from . import net as app_net
from .paths import CAPTURES, LOG_PATH, STATIC_DIR, YUNET_PATH, ensure

# All tunable values live in settings.json (defaults and comments: config.py).
CFG = config.load()
CAM_NAME = os.environ.get("DESKCAM_NAME", CFG["usb_camera"]["name"])
WIDTH, HEIGHT, FPS = CFG["usb_camera"]["width"], CFG["usb_camera"]["height"], CFG["usb_camera"]["fps"]
PORT = int(os.environ.get("DESKCAM_PORT", CFG["server"]["port"]))
ensure()  # data folder: ~/DeskCam, or DESKCAM_HOME

# Without a real console (pythonw, or started in the background) send all output to the log file.
_TO_LOG_FILE = sys.stdout is None or sys.stderr is None or not sys.stdout.isatty()
if _TO_LOG_FILE:
    sys.stdout = sys.stderr = open(LOG_PATH, "a", buffering=1, encoding="utf-8")
else:
    for _s in (sys.stdout, sys.stderr):  # a cp1252 console or pipe must not crash on ✓ and …
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

_last_log = None


def log(msg, dedupe=False):
    """Trace line: timestamped, written to deskcam.log (and the console if there is one)."""
    global _last_log
    if dedupe and msg == _last_log:
        return
    _last_log = msg
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}"
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    if not _TO_LOG_FILE:
        try:
            print(line, flush=True)
        except (OSError, ValueError):  # console gone; the log file already has the line
            pass

app = Flask(__name__, static_folder=None)
import logging  # noqa: E402
logging.getLogger("werkzeug").setLevel(logging.ERROR)  # keep per-request noise out of the trace log




def rtmp_url():
    """Where the camera must push its stream (this PC's LAN address)."""
    return app_net.rtmp_url(CFG)


class FaceMasker:
    """Finds faces and pixelates them. Uses OpenCV's YuNet model if models/ has it
    (much better: tilted, partial, far-away faces), else OpenCV's built-in Haar cascades."""

    DETECT_W = 640      # detect on a downscaled copy: fast enough for every few frames
    HOLD_S = 0.8        # keep masking a face this long after a missed detection (no flicker leaks)

    def __init__(self):
        self.boxes, self.last_hit, self.n = [], 0.0, 0
        self.yunet = None
        if os.path.exists(YUNET_PATH):
            try:
                self.yunet = cv2.FaceDetectorYN.create(str(YUNET_PATH), "", (320, 320), 0.6, 0.3, 50)
            except Exception as e:
                log(f"YuNet failed to load ({e}); using Haar cascades")
        if self.yunet is None:
            log("face model not found: run `deskcam fetch-model` for better face masking")
            d = cv2.data.haarcascades
            self.frontal = cv2.CascadeClassifier(d + "haarcascade_frontalface_alt2.xml")
            self.profile = cv2.CascadeClassifier(d + "haarcascade_profileface.xml")
        self.detector = "yunet" if self.yunet is not None else "haar"
        log(f"face mask detector: {self.detector}")

    def _detect(self, frame):
        h, w = frame.shape[:2]
        s = self.DETECT_W / w
        small = cv2.resize(frame, (self.DETECT_W, int(h * s)))
        boxes = []
        if self.yunet is not None:
            self.yunet.setInputSize((small.shape[1], small.shape[0]))
            _, faces = self.yunet.detect(small)
            for f in faces if faces is not None else []:
                boxes.append(f[:4])
        else:
            g = cv2.equalizeHist(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY))
            kw = dict(scaleFactor=1.1, minNeighbors=6, minSize=(28, 28))
            boxes += list(self.frontal.detectMultiScale(g, **kw))
            boxes += list(self.profile.detectMultiScale(g, **kw))
            for x, y, bw, bh in self.profile.detectMultiScale(cv2.flip(g, 1), **kw):
                boxes.append((g.shape[1] - x - bw, y, bw, bh))  # profile facing the other way
        return [tuple(np.asarray(b, float) / s) for b in boxes]

    def apply(self, frame):
        self.n += 1
        if self.n % 3 == 0:  # detect every 3rd frame, reuse the boxes in between
            found = self._detect(frame)
            if found:
                self.boxes, self.last_hit = found, time.time()
            elif time.time() - self.last_hit > self.HOLD_S:
                self.boxes = []
        h, w = frame.shape[:2]
        for x, y, bw, bh in self.boxes:
            pad_x, pad_y = bw * 0.35, bh * 0.45  # cover hair, ears and chin too
            x0, y0 = int(max(0, x - pad_x)), int(max(0, y - pad_y))
            x1, y1 = int(min(w, x + bw + pad_x)), int(min(h, y + bh + pad_y))
            if x1 - x0 < 4 or y1 - y0 < 4:
                continue
            roi = frame[y0:y1, x0:x1]
            tiny = cv2.resize(roi, (10, max(1, int(10 * roi.shape[0] / roi.shape[1]))), interpolation=cv2.INTER_AREA)
            frame[y0:y1, x0:x1] = cv2.resize(tiny, (roi.shape[1], roi.shape[0]), interpolation=cv2.INTER_NEAREST)
        return frame


class Camera:
    def __init__(self):
        self.mask_faces = CFG["view"]["mask_faces"]
        self.source = CFG["source"]  # "usb" webcam mode, or "wifi" (RTMP)
        self.last_frame_t = 0.0
        self.masker = FaceMasker()
        self.lock = threading.Lock()
        self.frames = collections.deque(maxlen=12)  # recent raw frames for burst picking
        # Flip on/off is remembered in settings.json (changes when the camera is re-mounted).
        self.rotate = CFG["view"]["flip"]
        self.cap = None
        self.size = (0, 0)
        self.running = True
        self.settings_requested = False
        threading.Thread(target=self._loop, daemon=True).start()

    # OpenCV only gets 720p from this camera; ffmpeg's DirectShow input gets the full 1080p
    # MJPEG stream, so ffmpeg reads the camera and pipes the JPEG frames to us untouched.
    def _open(self, dialog=False):
        if self.source == "wifi":
            # Wi-Fi: ffmpeg waits as an RTMP server; DJI Mimo (or anything) pushes the stream here.
            # The H.264 stream is re-encoded to MJPEG so the rest of the app is unchanged.
            cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error",
                   "-fflags", "nobuffer", "-flags", "low_delay",
                   "-listen", "1", "-i", app_net.rtmp_listen_url(CFG),
                   "-an", "-c:v", "mjpeg", "-q:v", "3", "-f", "mjpeg", "pipe:1"]
            log(f"waiting for Wi-Fi stream at {rtmp_url()}")
            return subprocess.Popen(cmd, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, bufsize=0,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "dshow",
               "-vcodec", "mjpeg", "-video_size", f"{WIDTH}x{HEIGHT}", "-framerate", str(FPS)]
        if dialog:
            cmd += ["-show_video_device_dialog", "true"]  # the driver's own focus/exposure dialog
        cmd += ["-i", f"video={CAM_NAME}", "-c:v", "copy", "-f", "mjpeg", "pipe:1"]
        log(f"opening '{CAM_NAME}' at {WIDTH}x{HEIGHT}")
        return subprocess.Popen(cmd, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, bufsize=0,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # no console pop-up in tray mode

    def _loop(self):
        buf = b""
        while self.running:
            if self.cap is None or self.cap.poll() is not None or self.settings_requested:
                if self.cap is not None and self.cap.poll() is None:
                    self.cap.kill()
                    self.cap.wait()
                dialog, self.settings_requested = self.settings_requested, False
                self.cap, buf = self._open(dialog), b""
            chunk = self.cap.stdout.read(65536)
            if not chunk:
                time.sleep(0.5)
                continue
            buf += chunk
            while True:  # split the byte stream into JPEGs on the start/end markers
                start = buf.find(b"\xff\xd8")
                end = buf.find(b"\xff\xd9", start + 2) if start >= 0 else -1
                if end < 0:
                    if start > 0:
                        buf = buf[start:]
                    break
                jpg, buf = buf[start:end + 2], buf[end + 2:]
                frame = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
                if frame is None:
                    continue
                self.size = (frame.shape[1], frame.shape[0])
                self.last_frame_t = time.time()
                if self.rotate:
                    # The camera already mirrors its output, so a vertical flip (not a 180°
                    # rotation) turns the upside-down mount into a true, readable view.
                    frame = cv2.flip(frame, 0)
                if self.mask_faces:
                    # Masked before the frame is stored, so the live view, every capture
                    # and everything an assistant reads all get the masked version.
                    frame = self.masker.apply(frame)
                with self.lock:
                    self.frames.append(frame)

    def latest(self):
        with self.lock:
            return self.frames[-1].copy() if self.frames else None

    def burst(self, n=10, timeout=3.0):
        """Wait for n fresh frames, then return them."""
        with self.lock:
            self.frames.clear()
        t0 = time.time()
        while time.time() - t0 < timeout:
            with self.lock:
                if len(self.frames) >= n:
                    return [f.copy() for f in self.frames]
            time.sleep(0.02)
        with self.lock:
            return [f.copy() for f in self.frames]


cam = None  # created in __main__, so the image functions can be imported for testing


# ---------- image processing ----------

def sharpness(img):
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return cv2.Laplacian(g, cv2.CV_64F).var()


def best_of_burst(frames):
    """Average the sharpest frames when the scene is still (cuts sensor noise);
    fall back to the single sharpest frame if something moved."""
    ranked = sorted(frames, key=sharpness, reverse=True)
    best = ranked[0]
    stack = [best]
    small_best = cv2.cvtColor(cv2.resize(best, (480, 270)), cv2.COLOR_BGR2GRAY).astype(np.float32)
    for f in ranked[1:6]:
        small = cv2.cvtColor(cv2.resize(f, (480, 270)), cv2.COLOR_BGR2GRAY).astype(np.float32)
        # Use the worst local difference, not the average: a hand-held page moving
        # over a still background must count as movement, or the stack ghosts.
        diff = np.percentile(np.abs(small - small_best), 99.5)
        if diff < 18:  # nothing moved between these frames
            stack.append(f)
    if len(stack) > 1:
        best = np.mean(np.stack(stack).astype(np.float32), axis=0).clip(0, 255).astype(np.uint8)
    return best, len(stack)


def unsharp(img, amount=0.8, radius=1.2):
    blur = cv2.GaussianBlur(img, (0, 0), radius)
    return cv2.addWeighted(img, 1 + amount, blur, -amount, 0)


def enhance_photo(img):
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    l, a, b = cv2.split(lab)
    l = cv2.createCLAHE(clipLimit=1.6, tileGridSize=(8, 8)).apply(l)
    img = cv2.cvtColor(cv2.merge([l, a, b]), cv2.COLOR_LAB2BGR)
    return unsharp(img, 0.7, 1.2)


def order_corners(pts):
    pts = pts.reshape(4, 2).astype(np.float32)
    s, d = pts.sum(1), np.diff(pts, axis=1).ravel()
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]], np.float32)


def find_page(img):
    """Find the notebook as a bright, unsaturated, solid, roughly rectangular blob
    (white paper on a dark desk). Small pages are fine: down to ~0.5% of the frame."""
    h, w = img.shape[:2]
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    # "Bright" is relative: in a dim room the paper is only light grey.
    # Capped at 130 so a page half in shadow (left page measured ~144) stays whole.
    v_thresh = max(110, min(np.percentile(hsv[..., 2], 85), 130))
    paper = ((hsv[..., 2] > v_thresh) & (hsv[..., 1] < 60)).astype(np.uint8) * 255
    paper = cv2.morphologyEx(paper, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))  # fill in the ink
    paper = cv2.morphologyEx(paper, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    contours, _ = cv2.findContours(paper, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    best, best_score = None, 0
    for c in contours:
        area = cv2.contourArea(c)
        if area < 0.005 * w * h or area > 0.5 * w * h:
            continue
        rect = cv2.minAreaRect(c)
        rw, rh = rect[1]
        if min(rw, rh) == 0:
            continue
        fill = area / (rw * rh)  # 1.0 = perfect rectangle; bedding/clutter score low
        aspect = max(rw, rh) / min(rw, rh)
        if fill < 0.6 or aspect > 3:  # 0.6 tolerates fingers over the page edge
            continue
        x, y, bw, bh = cv2.boundingRect(c)
        if y + bh / 2 < 0.25 * h:  # top of the frame is the monitor/TV, not the desk
            continue
        cx = x + bw / 2
        if not (0.2 * w < cx < 0.8 * w):
            continue  # the sides of the frame are bed and wall; pages are held/placed centrally
        roi = cv2.cvtColor(img[y:y + bh, x:x + bw], cv2.COLOR_BGR2GRAY)
        if cv2.Laplacian(roi, cv2.CV_64F).var() < 5:
            continue  # completely blank: wall or blown-out light, not a written page
        score = area * fill
        if score > best_score:
            best, best_score = c, score
    if best is None:
        return None
    approx = cv2.approxPolyDP(cv2.convexHull(best), 0.02 * cv2.arcLength(best, True), True)
    pts = approx if len(approx) == 4 else cv2.boxPoints(cv2.minAreaRect(best))
    corners = order_corners(np.asarray(pts, np.float32))
    centre = corners.mean(0)
    return centre + (corners - centre) * 1.03  # small margin so the page edge is kept


def flatten(img, corners):
    tl, tr, br, bl = corners
    W = int(max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl)))
    H = int(max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr)))
    M = cv2.getPerspectiveTransform(corners, np.float32([[0, 0], [W, 0], [W, H], [0, H]]))
    return cv2.warpPerspective(img, M, (W, H), flags=cv2.INTER_CUBIC)


def enhance_doc(img):
    """Upscale (small pages a lot), flatten uneven lighting, and boost ink contrast."""
    f = min(6.0, max(2.0, 1600 / max(img.shape[:2])))
    img = cv2.resize(img, None, fx=f, fy=f, interpolation=cv2.INTER_LANCZOS4)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    bg = cv2.medianBlur(cv2.dilate(gray, np.ones((7, 7), np.uint8)), 31)  # paper without ink
    norm = cv2.divide(gray, bg, scale=255)  # removes shadows / lamp gradient
    # Stretch between the darkest ink and the typical paper level, measured on this page,
    # so faint pencil/pen stays visible instead of being clipped to white.
    lo, hi = np.percentile(norm, 0.5), np.percentile(norm, 50)
    if hi - lo < 10:
        hi = lo + 10
    lut = np.clip((np.arange(256) - lo) / (hi - lo), 0, 1) ** 1.6 * 255
    norm = cv2.LUT(norm, lut.astype(np.uint8))  # paper -> white, ink -> clearly dark
    return unsharp(norm, 0.6, 1.0)


def save(img, tag):
    name = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3] + f"_{tag}.jpg"
    path = os.path.join(CAPTURES, name)
    params = [cv2.IMWRITE_JPEG_QUALITY, config.get("capture.jpeg_quality")]
    cv2.imwrite(path, img, params)
    cv2.imwrite(os.path.join(CAPTURES, "latest.jpg"), img, params)
    return name, path


# ---------- routes ----------

@app.route("/")
def index():
    return send_from_directory(STATIC_DIR, "index.html")


@app.route("/stream")
def stream():
    def gen():
        while True:
            f = cam.latest()
            if f is None:
                time.sleep(0.1)
                continue
            ok, jpg = cv2.imencode(".jpg", f, [cv2.IMWRITE_JPEG_QUALITY, 80])
            if ok:
                yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpg.tobytes() + b"\r\n"
            time.sleep(1 / 20)
    return Response(gen(), mimetype="multipart/x-mixed-replace; boundary=frame")


def capture(mode, corners=None):
    frames = cam.burst(config.get("capture.burst_frames"))
    if not frames:
        return {"error": "no frames from camera"}
    img, stacked = best_of_burst(frames)
    info = {"mode": mode, "frames_stacked": stacked, "source_size": f"{img.shape[1]}x{img.shape[0]}"}
    if mode == "doc":
        corners = find_page(img) if corners is None else corners
        info["page_found"] = corners is not None
        page = flatten(img, corners) if corners is not None else img
        _, color_path = save(enhance_photo(page), "doc-color")
        info["color_file"] = color_path
        out = enhance_doc(page)
    else:
        out = enhance_photo(img)
    name, path = save(out, mode)
    info.update(file=path, url=f"/captures/{name}", size=f"{out.shape[1]}x{out.shape[0]}")
    log(f"capture {mode}: {name} {info['size']} stacked={stacked}"
        + (f" page_found={info['page_found']}" if mode == "doc" else ""))
    return info


@app.route("/snap")
def snap():
    info = capture(request.args.get("mode", "photo"))
    return jsonify(info), (503 if "error" in info else 200)


# ---------- hunt: watch until a page is in view and held still, then capture ----------

hunt_state = {"active": False, "message": "idle", "done": None, "seq": 0}
hunt_lock = threading.Lock()


def beep(ok=True):
    try:
        import winsound
        if ok:
            winsound.Beep(880, 120); winsound.Beep(1320, 180)
        else:
            winsound.Beep(330, 400)
    except Exception:
        pass


def hunt(timeout=None, still_checks=None):
    timeout = timeout or config.get("hunt.timeout_s")
    still_checks = still_checks or config.get("hunt.still_checks")

    def say(msg):
        hunt_state["message"] = msg
        log(f"hunt: {msg}", dedupe=True)

    try:
        say("looking for the page…")
        t0, prev, steady = time.time(), None, 0
        while time.time() - t0 < timeout:
            f = cam.latest()
            corners = find_page(f) if f is not None else None
            if corners is None:
                prev, steady = None, 0
                say("show me the page…")
            else:
                size = np.linalg.norm(corners[2] - corners[0])
                moved = np.abs(corners - prev).max() if prev is not None else 1e9
                steady = steady + 1 if moved < 0.015 * size else 0
                prev = corners
                say(f"page found, hold still… {steady}/{still_checks}")
                if steady >= still_checks:
                    say("capturing…")
                    info = capture("doc")
                    if info.get("page_found") and info.get("frames_stacked", 0) >= 2:
                        info["finished"] = time.strftime("%H:%M:%S")
                        hunt_state["done"] = info
                        hunt_state["seq"] += 1
                        say("done ✓")
                        beep(True)
                        return
                    steady = 0  # moved during the burst; keep trying
                    say("moved during capture, hold still…")
            time.sleep(0.15)
        say("timed out: no steady page found")
        beep(False)
    finally:
        hunt_state["active"] = False


def start_hunt():
    with hunt_lock:
        if hunt_state["active"]:
            return False
        hunt_state["active"] = True
    threading.Thread(target=hunt, daemon=True).start()
    return True


def hotkey_listener(vk=None):  # default 0x61 = VK_NUMPAD1 (Num Lock on); settings.json hotkey.vk
    """Global hotkey: works while any window has focus. Windows only."""
    vk = CFG["hotkey"]["vk"] if vk is None else vk
    if not vk:
        log("hotkey disabled in settings")
        return
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    if not user32.RegisterHotKey(None, 1, 0x4000, vk):  # 0x4000 = MOD_NOREPEAT
        log("could not register the Num 1 hotkey (another app has it?)")
        return
    log("hotkey ready: press Num 1 to capture the page")
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
        if msg.message == 0x0312:  # WM_HOTKEY
            start_hunt()


@app.route("/hunt", methods=["POST", "GET"])
def hunt_route():
    started = start_hunt()
    return jsonify(started=started, **hunt_state)


@app.route("/hunt/state")
def hunt_state_route():
    return jsonify(hunt_state)


@app.route("/hunt/wait")
def hunt_wait():
    """For assistants and scripts: block until the running (or next) hunt finishes, then return the result."""
    seq, t0, seen_active = hunt_state["seq"], time.time(), False
    while time.time() - t0 < float(request.args.get("timeout", 60)):
        seen_active = seen_active or hunt_state["active"]
        if hunt_state["seq"] != seq or (seen_active and not hunt_state["active"]):
            break  # finished (done or timed out)
        time.sleep(0.2)
    return jsonify(hunt_state)


@app.route("/captures/<path:name>")
def captures(name):
    return send_from_directory(CAPTURES, name)


@app.route("/list")
def list_captures():
    files = sorted((f for f in os.listdir(CAPTURES) if f != "latest.jpg"), reverse=True)[:24]
    return jsonify(files)


@app.route("/rotate", methods=["POST"])
def rotate():
    cam.rotate = not cam.rotate
    config.set("view.flip", cam.rotate)
    log(f"flip set to {cam.rotate}")
    return jsonify(rotate=cam.rotate)


@app.route("/settings", methods=["POST"])
def settings():
    cam.settings_requested = True
    return jsonify(ok=True)


def set_mask(on):
    cam.mask_faces = on
    config.set("view.mask_faces", on)
    log(f"face mask {'on' if on else 'off'} ({cam.masker.detector})")


def set_source(src):
    """Switch between the USB webcam and the Wi-Fi (RTMP) stream; restarts the reader."""
    if src not in ("usb", "wifi"):
        return
    cam.source = src
    config.set("source", src)
    log(f"source set to {src}" + (f" ({rtmp_url()})" if src == "wifi" else ""))
    with cam.lock:
        cam.frames.clear()
    if cam.cap is not None and cam.cap.poll() is None:
        cam.cap.kill()  # the loop notices and reopens with the new source


@app.route("/source", methods=["POST"])
def source_route():
    set_source(request.args.get("to") or ("usb" if cam.source == "wifi" else "wifi"))
    return jsonify(source=cam.source, rtmp_url=rtmp_url())


@app.route("/mask", methods=["POST"])
def mask_route():
    set_mask(not cam.mask_faces)
    return jsonify(mask_faces=cam.mask_faces, detector=cam.masker.detector,
                   source=cam.source, rtmp_url=rtmp_url(), live=time.time() - cam.last_frame_t < 2)


# ---------- Wi-Fi camera (DJI over Bluetooth) ----------
# Pairs with the DJI camera over Bluetooth, tells it to join this PC's Wi-Fi and stream to
# DeskCam's RTMP address. The Wi-Fi password comes from Windows Credential Manager; the first
# time, a small dialog asks you for it. Settings: "dji" in settings.json.

wifi_cam = {"busy": False, "message": "", "ok": None, "model": None}


def wifi_say(msg):
    wifi_cam["message"] = msg
    log(f"wifi-cam: {msg}")


def wifi_camera(action):
    """action: "start" or "stop". Runs in a background thread; progress in wifi_cam."""
    from . import credentials
    from . import dji as camera_dji
    if wifi_cam["busy"]:
        return False
    wifi_cam.update(busy=True, ok=None)
    ssid = None

    def bt_log(m):
        wifi_say(m.replace("bluetooth: ", ""))

    def run():
        nonlocal ssid
        try:
            dji = config.load()["dji"]
            if action == "stop":
                camera_dji.stop_stream(dji, log=bt_log)
                wifi_say("camera stopped streaming")
                wifi_cam["ok"] = True
                return
            ssid = dji["wifi_ssid"] or camera_dji.current_ssid()
            if not ssid:
                raise camera_dji.DjiError("this PC is not on Wi-Fi; set dji.wifi_ssid in settings.json")
            if not credentials.has(ssid):
                wifi_say(f"type the password for \"{ssid}\" in the dialog")
                if not credentials.ask_in_separate_process(ssid):
                    raise camera_dji.DjiError("no Wi-Fi password given")
            if cam.source != "wifi":
                set_source("wifi")
            url = rtmp_url()
            live = lambda: time.time() - cam.last_frame_t < 2  # noqa: E731
            wifi_cam["model"] = camera_dji.start_stream(url, ssid, credentials.get(ssid), dji,
                                                        log=bt_log, until=live)
            wifi_say("waiting for video…")
            t0 = time.time()
            while time.time() - t0 < 15:
                if time.time() - cam.last_frame_t < 2:
                    wifi_say(f"live ✓ {cam.size[0]}x{cam.size[1]}")
                    wifi_cam["ok"] = True
                    return
                time.sleep(0.5)
            raise camera_dji.DjiError("camera accepted the command but no video arrived (firewall? other network?)")
        except Exception as e:  # report every failure in the UI and the trace
            if ssid and "wrong password" in str(e):
                credentials.forget(ssid)  # ask again next time
            wifi_say(f"failed: {e}")
            wifi_cam["ok"] = False
        finally:
            wifi_cam["busy"] = False

    threading.Thread(target=run, daemon=True).start()
    return True


@app.route("/wifi-camera/<action>", methods=["POST"])
def wifi_camera_route(action):
    if action not in ("start", "stop"):
        return jsonify(error="action must be start or stop"), 400
    started = wifi_camera(action)
    return jsonify(started=started, **wifi_cam)


@app.route("/wifi-camera/state")
def wifi_camera_state():
    return jsonify(**wifi_cam)


@app.route("/quit", methods=["POST"])
def quit_route():
    """Used by the Stop shortcut: release the camera and exit."""
    log("stop requested")
    cam.running = False
    if cam.cap is not None:
        cam.cap.kill()
    threading.Timer(0.3, lambda: os._exit(0)).start()
    return jsonify(ok=True)


@app.route("/status")
def status():
    return jsonify(size=f"{cam.size[0]}x{cam.size[1]}", rotate=cam.rotate, captures=str(CAPTURES),
                   mask_faces=cam.mask_faces, detector=cam.masker.detector,
                   source=cam.source, rtmp_url=rtmp_url(), live=time.time() - cam.last_frame_t < 2,
                   wifi_camera=wifi_cam)


# ---------- system tray ----------

def tray_image(color):
    """A small camera glyph; the lens colour shows the state."""
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((4, 16, 60, 54), radius=8, fill=(235, 238, 242, 255))
    d.rectangle((20, 9, 40, 18), fill=(235, 238, 242, 255))
    d.ellipse((19, 21, 45, 47), fill=(30, 33, 38, 255))
    d.ellipse((24, 26, 40, 42), fill=color)
    return img


COLORS = {"idle": (120, 128, 140, 255), "hunt": (255, 176, 32, 255),
          "done": (52, 199, 89, 255), "fail": (255, 69, 58, 255)}


def run_tray():
    import webbrowser
    import pystray

    url = f"http://127.0.0.1:{PORT}"
    icons = {k: tray_image(c) for k, c in COLORS.items()}

    def do_photo(icon, item):
        def go():
            info = capture("photo")
            log(f"photo: {info.get('file', info.get('error'))}")
            if "error" not in info:
                icon.notify("Photo saved", "DeskCam")
        threading.Thread(target=go, daemon=True).start()

    def open_path(p):
        if os.path.exists(p):
            os.startfile(p)

    def quit_app(icon, item):
        log("quit from tray")
        cam.running = False
        if cam.cap is not None:
            cam.cap.kill()
        icon.stop()
        os._exit(0)

    menu = pystray.Menu(
        pystray.MenuItem("Capture page   (Num 1)", lambda i, _: start_hunt(), default=True),
        pystray.MenuItem("Take photo", do_photo),
        pystray.MenuItem("Start Wi-Fi camera", lambda i, _: wifi_camera("start"),
                         enabled=lambda _: not wifi_cam["busy"]),
        pystray.MenuItem("Stop Wi-Fi camera", lambda i, _: wifi_camera("stop"),
                         enabled=lambda _: not wifi_cam["busy"]),
        pystray.MenuItem("Use Wi-Fi camera stream", lambda i, _: set_source("usb" if cam.source == "wifi" else "wifi"),
                         checked=lambda _: cam.source == "wifi"),
        pystray.MenuItem("Mask faces", lambda i, _: set_mask(not cam.mask_faces),
                         checked=lambda _: cam.mask_faces),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Open DeskCam", lambda i, _: webbrowser.open(url)),
        pystray.MenuItem("Open latest capture", lambda i, _: open_path(os.path.join(CAPTURES, "latest.jpg"))),
        pystray.MenuItem("Open captures folder", lambda i, _: open_path(CAPTURES)),
        pystray.MenuItem("Open trace log", lambda i, _: open_path(LOG_PATH)),
        pystray.MenuItem("Edit settings", lambda i, _: open_path(config.SETTINGS_PATH)),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Stop DeskCam", quit_app),
    )
    icon = pystray.Icon("deskcam", icons["idle"], "DeskCam: idle", menu)

    def watch(icon):
        icon.visible = True
        seq, msg, done_until = hunt_state["seq"], None, 0
        wifi_seen = None
        while True:
            if wifi_cam["ok"] is not None and wifi_cam["message"] != wifi_seen:
                wifi_seen = wifi_cam["message"]
                icon.notify(f"Wi-Fi camera: {wifi_seen}"[:200], "DeskCam")
            m = hunt_state["message"]
            if hunt_state["active"]:
                state = "hunt"
            elif hunt_state["seq"] != seq:
                seq, done_until = hunt_state["seq"], time.time() + 4
                icon.notify("Page captured ✓  Ask your assistant to read it.", "DeskCam")
                state = "done"
            elif time.time() < done_until:
                state = "done"
            elif m.startswith("timed out") and m != msg:
                icon.notify("No steady page found. Hold it up and press Num 1 again.", "DeskCam")
                state = "fail"
            else:
                state = "fail" if m.startswith("timed out") else "idle"
            msg = m
            icon.icon = icons[state]
            icon.title = f"DeskCam: {m}"[:120]
            time.sleep(0.3)

    icon.run(setup=lambda i: threading.Thread(target=watch, args=(i,), daemon=True).start())


def port_in_use():
    import socket
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", PORT)) == 0


def main(argv=None):
    """Run the server. --no-tray: foreground, no tray icon. --write-settings: write every setting."""
    global cam
    argv = sys.argv[1:] if argv is None else argv
    if not os.path.exists(config.SETTINGS_PATH) or "--write-settings" in argv:
        config.write_full_template()
    if port_in_use():
        log(f"DeskCam is already running on port {PORT}; not starting a second copy")
        sys.exit(1)
    cam = Camera()
    threading.Thread(target=hotkey_listener, daemon=True).start()
    log(f"started, open http://127.0.0.1:{PORT}")
    if "--no-tray" in argv:
        app.run(host="127.0.0.1", port=PORT, threaded=True)
    else:
        threading.Thread(target=lambda: app.run(host="127.0.0.1", port=PORT, threaded=True),
                         daemon=True).start()
        run_tray()


if __name__ == "__main__":
    main()
