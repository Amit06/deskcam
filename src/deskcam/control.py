"""deskcam: command line for people, shortcuts, scripts and assistants.

  deskcam start          start DeskCam in the tray (no window)
  deskcam open           start if needed, open the view in the browser
  deskcam stop           stop DeskCam
  deskcam serve          run the server in this console (add --no-tray for no tray icon)
  deskcam status         print DeskCam status JSON
  deskcam wifi-start     DJI camera: Bluetooth pair -> join Wi-Fi -> stream into DeskCam
  deskcam wifi-stop      DJI camera: stop streaming
  deskcam snap [doc]     take a photo (or a flattened notebook page) and print the file path
  deskcam fetch-model    download the YuNet face model for better face masking
  deskcam settings       print where settings.json is, writing every setting into it
"""
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser

from . import config, paths

URL = f"http://127.0.0.1:{config.get('server.port')}"  # not "localhost": Windows tries IPv6 first (2 s)


def running():
    try:
        urllib.request.urlopen(URL + "/status", timeout=1)
        return True
    except Exception:
        return False


def _post(path, timeout=5):
    return urllib.request.urlopen(urllib.request.Request(URL + path, method="POST"), timeout=timeout)


def start():
    if running():
        return True
    exe = sys.executable
    if exe.lower().endswith("python.exe"):
        exe = exe[:-10] + "pythonw.exe"  # tray app without a console window
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([exe, "-m", "deskcam.server"], creationflags=flags,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)  # detached from this console; the server logs to its file
    for _ in range(60):  # wait up to ~15 s for the server
        time.sleep(0.25)
        if running():
            return True
    return False


def stop():
    if running():
        try:
            _post("/quit", timeout=2)
        except Exception:
            pass


def wifi(action):
    if not start():
        print("DeskCam did not start; see", paths.LOG_PATH)
        return 1
    _post(f"/wifi-camera/{action}")
    last = None
    for _ in range(240):  # up to 2 min
        time.sleep(0.5)
        st = json.load(urllib.request.urlopen(URL + "/wifi-camera/state", timeout=3))
        if st["message"] != last:
            last = st["message"]
            print(last, flush=True)
        if not st["busy"]:
            return 0 if st["ok"] else 1
    return 1


def main(argv=None):
    if sys.stdout is not None:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # ✓ etc. on a cp1252 console
    argv = sys.argv[1:] if argv is None else argv
    action = argv[0] if argv else "help"
    if action == "start":
        return 0 if start() else 1
    if action == "open":
        if start():
            webbrowser.open(URL)
            return 0
        return 1
    if action == "stop":
        stop()
        return 0
    if action == "serve":
        from . import server
        server.main(argv[1:])
        return 0
    if action in ("wifi-start", "wifi-stop"):
        return wifi(action.split("-")[1])
    if action == "status":
        print(urllib.request.urlopen(URL + "/status", timeout=3).read().decode() if running() else "not running")
        return 0
    if action == "snap":
        if not start():
            return 1
        mode = "doc" if argv[1:2] == ["doc"] else "photo"
        try:
            info = json.load(urllib.request.urlopen(f"{URL}/snap?mode={mode}", timeout=30))
        except urllib.error.HTTPError as e:  # 503 = no frames yet (camera not live)
            info = json.load(e)
        print(info.get("file") or info.get("error"))
        return 0 if "file" in info else 1
    if action == "fetch-model":
        print("saved", paths.fetch_face_model())
        return 0
    if action == "settings":
        config.write_full_template()
        print(paths.SETTINGS_PATH)
        return 0
    print(__doc__)
    return 0 if action in ("help", "-h", "--help") else 2


if __name__ == "__main__":
    sys.exit(main())
