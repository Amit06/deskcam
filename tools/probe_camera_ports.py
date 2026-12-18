"""Gentle second probe of the DJI Action 2 hotspot: only ports 21, 80 and 7001, one at a time.

Run it, join DJIAction-xxxx on this PC, wait until the report says DONE, switch back.
Read-only: FTP is only listed (anonymous), HTTP only fetched with GET, port 7001 only listened to.
Writes camera_ports_probe.txt (and saves anything port 7001 sends to port7001_sample.bin).
"""
import ftplib
import os
import re
import socket
import subprocess
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPORT = os.path.join(HERE, "camera_ports_probe.txt")
SAMPLE = os.path.join(HERE, "port7001_sample.bin")
CAM = "192.168.2.1"
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
lines = []


def out(msg):
    lines.append(f"{time.strftime('%H:%M:%S')}  {msg}")
    with open(REPORT, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def ssid():
    t = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, text=True,
                       creationflags=NOWIN).stdout
    m = re.search(r"^\s*SSID\s*:\s*(.+)$", t, re.M)
    return m.group(1).strip() if m else ""


def step(name, fn):
    try:
        fn()
    except Exception as e:
        out(f"{name}: {type(e).__name__}: {e}")
    time.sleep(1.0)  # be gentle: the camera's network stack is small


def ftp():
    f = ftplib.FTP()
    out("FTP welcome: " + f.connect(CAM, 21, timeout=8))
    out("FTP anonymous login: " + f.login())  # standard anonymous login, read-only listing
    out("FTP cwd: " + f.pwd())
    listing = []
    f.retrlines("LIST", listing.append)
    out("FTP / listing:\n    " + "\n    ".join(listing[:40] or ["<empty>"]))
    for d in ("DCIM", "/DCIM", "sdcard/DCIM", "mnt/sdcard/DCIM"):
        try:
            sub = []
            f.retrlines(f"LIST {d}", sub.append)
            out(f"FTP {d} listing:\n    " + "\n    ".join(sub[:40] or ["<empty>"]))
            for line in sub[:5]:
                name = line.split()[-1]
                inner = []
                f.retrlines(f"LIST {d}/{name}", inner.append)
                out(f"FTP {d}/{name} (first 15):\n    " + "\n    ".join(inner[:15] or ["<empty>"]))
            break
        except ftplib.error_perm:
            continue
    f.quit()


def http():
    for path in ("/", "/index.html", "/live", "/stream", "/video", "/DCIM/", "/api", "/status"):
        try:
            r = urllib.request.urlopen(f"http://{CAM}{path}", timeout=6)
            body = r.read(400)
            out(f"HTTP {path}: {r.status} {r.headers.get('Content-Type')} len={r.headers.get('Content-Length')} "
                f"server={r.headers.get('Server')} body={body[:200]!r}")
        except urllib.error.HTTPError as e:
            out(f"HTTP {path}: {e.code} server={e.headers.get('Server')}")
        except Exception as e:
            out(f"HTTP {path}: {type(e).__name__}: {e}")
        time.sleep(0.5)


def port7001():
    with socket.create_connection((CAM, 7001), timeout=8) as s:
        s.settimeout(6)
        out("7001: connected; listening for 6 s without sending anything")
        data = b""
        try:
            while len(data) < 2_000_000:
                chunk = s.recv(65536)
                if not chunk:
                    break
                data += chunk
        except socket.timeout:
            pass
        out(f"7001: received {len(data)} bytes; first 64: {data[:64].hex(' ')}")
        if data:
            with open(SAMPLE, "wb") as f:
                f.write(data)
            for sig, what in ((b"\x00\x00\x00\x01", "H.264/H.265 start codes"), (b"\xff\xd8", "JPEG"),
                              (b"FLV", "FLV"), (b"RTSP", "RTSP"), (b"\x55", "DJI 0x55 frames?")):
                if sig in data[:4096]:
                    out(f"7001: contains {what}")


def ffprobe_7001():
    r = subprocess.run(["ffprobe", "-v", "error", "-rw_timeout", "5000000", "-show_entries",
                        "stream=codec_name,width,height", "-of", "compact", f"tcp://{CAM}:7001"],
                       capture_output=True, text=True, timeout=20, creationflags=NOWIN)
    out(f"ffprobe tcp://{CAM}:7001: {(r.stdout + r.stderr).strip() or 'nothing'}")


def main():
    out("gentle probe started; waiting for this PC to join DJIAction-* Wi-Fi…")
    t0 = time.time()
    while "djiaction" not in ssid().lower():
        if time.time() - t0 > 1200:
            out("gave up after 20 minutes")
            return
        time.sleep(2)
    out(f"joined {ssid()}; waiting 6 s for the address")
    time.sleep(6)
    step("FTP", ftp)
    step("HTTP", http)
    step("7001", port7001)
    step("ffprobe", ffprobe_7001)
    out("DONE. Switch this PC back to your home Wi-Fi now.")


if __name__ == "__main__":
    main()
