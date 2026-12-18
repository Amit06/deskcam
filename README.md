# DeskCam

A sharp desk camera for people **and** AI assistants, on Windows:

- **Clean, readable captures**: burst capture with sharpest-frame stacking, plus a notebook mode
  that finds the page, flattens it and cleans up the ink, so an assistant can read your handwriting.
- **Hands-free page capture**: press **Num 1** anywhere, hold the page up, and it beeps when it has a sharp shot.
- **Face privacy**: optional pixelation of faces in the live view and every saved image (OpenCV YuNet).
- **Phone-free Wi-Fi streaming from DJI Osmo Action cameras**: the PC pairs with the camera over
  Bluetooth, gives it your Wi-Fi and tells it to stream (RTMP) straight into DeskCam. DJI Mimo
  isn't needed. **Confirmed working on the Osmo Action 2**, which other open-source remotes list as unsupported.
- **Tray app plus HTTP API**: a browser page for you, simple endpoints for scripts and assistants.

> Not affiliated with or endorsed by DJI. "DJI" and "Osmo" are trademarks of SZ DJI Technology Co., Ltd.
> The Bluetooth protocol is community reverse-engineered; see [docs/dji-protocol.md](docs/dji-protocol.md).

## Install

Needs Windows 10/11, Python 3.10+, and [ffmpeg](https://ffmpeg.org/download.html) on your PATH.

```powershell
pip install git+https://github.com/Amit06/deskcam
deskcam fetch-model      # optional: better face detection (YuNet, ~230 KB, checksum-verified)
deskcam open             # starts the tray app and opens http://127.0.0.1:5077
```

## Use

| What | How |
|---|---|
| Start / open / stop | `deskcam start`, `deskcam open`, `deskcam stop`, or the tray menu |
| Photo | **Photo** button, `P`, or `deskcam snap` |
| Notebook page | **Notebook** button, `N`, or `deskcam snap doc` |
| Auto page capture | **Num 1** anywhere: hold the page steady until the beep |
| DJI Wi-Fi stream on/off | Tray → **Start/Stop Wi-Fi camera**, page buttons, or `deskcam wifi-start` / `deskcam wifi-stop` |
| Settings | Tray → **Edit settings**, or `deskcam settings` to print the file's path |

Captures, settings, the face model and the trace log live in `~/DeskCam`
(set `DESKCAM_HOME` to use another folder). `captures/latest.jpg` is always the newest capture.

### DJI Wi-Fi streaming

1. Turn the camera on and keep it near the PC. **Close DJI Mimo** on your phone (it holds the camera's Bluetooth).
2. Click **Start Wi-Fi cam**. The first time:
   - the camera asks you to **approve the pairing** on its screen;
   - DeskCam asks for your **Wi-Fi password** in a small window. It is kept in Windows Credential
     Manager (`deskcam-wifi`), never in a file or log.
3. About 5–20 seconds later the camera is live in DeskCam at up to 1080p30.

If the camera was just switched on and DeskCam says it "isn't responding", let DJI Mimo connect
to it once, close Mimo, and try again (details in [docs/dji-protocol.md](docs/dji-protocol.md)).

The camera and PC must be on the same network, and Windows Firewall must let ffmpeg accept
connections on private networks. The camera streams by itself once started; the Bluetooth link is only for control.

## Settings

`~/DeskCam/settings.json` only needs the keys you change. Every key, with its default and a comment,
is in [`src/deskcam/config.py`](src/deskcam/config.py).

| Key | Default | Meaning |
|---|---|---|
| `server.port` | 5077 | Page/API port |
| `source` | usb | `usb` (webcam) or `wifi` (RTMP stream) |
| `usb_camera.name` / `width` / `height` / `fps` | UVC Camera, 1920, 1080, 30 | DirectShow device and mode |
| `wifi_stream.rtmp_port` / `rtmp_path` / `advertise_host` | 1935, live/deskcam, "" | RTMP listener; `advertise_host` overrides the auto-detected LAN IP |
| `dji.address` / `name_prefix` | "", DJIAction | Which camera to use ("" = first found by name) |
| `dji.pin` | dskc | Shown on the camera when approving pairing |
| `dji.wifi_ssid` | "" | Network for the camera ("" = the PC's current Wi-Fi) |
| `dji.resolution` / `fps` / `bitrate_kbps` | 1080, 30, 6000 | Stream quality (480/720/1080, 25/30, up to 6000) |
| `dji.scan_seconds` / `hold_after_start_s` | 60, 40 | Bluetooth search time; how long to stay connected while the stream sets up |
| `view.flip` / `mask_faces` | false, false | Vertical flip; face pixelation |
| `capture.burst_frames` / `jpeg_quality` | 10, 95 | Snapshot stacking, JPEG quality |
| `hunt.timeout_s` / `still_checks` | 25, 5 | Num 1 page hunt |
| `hotkey.vk` | 97 | Windows virtual-key code (97 = Num 1; 0 disables) |

## HTTP API (`http://127.0.0.1:5077`)

| Call | Does |
|---|---|
| `GET /status` | size, live, source, RTMP URL, flip, mask, Wi-Fi camera state |
| `GET /snap?mode=photo` or `mode=doc` | capture; JSON with the saved file path |
| `POST /hunt`, `GET /hunt/wait?timeout=30` | start the auto page capture / wait for its result |
| `POST /wifi-camera/start` or `/stop`, `GET /wifi-camera/state` | DJI Wi-Fi stream control (asynchronous) |
| `POST /source?to=usb\|wifi`, `POST /mask`, `POST /rotate`, `POST /settings` | switch input, toggle mask/flip, open the driver's camera dialog |
| `GET /stream`, `GET /list`, `GET /captures/<file>` | MJPEG live view, recent captures, images |
| `POST /quit` | stop |

## Use the DJI control on its own

`deskcam.dji` only needs [`bleak`](https://github.com/hbldh/bleak) and works without the rest of DeskCam:

```python
from deskcam import dji

dji.start_stream("rtmp://192.168.1.10:1935/live/cam", "MyWiFi", "wifi-password",
                 settings={"resolution": 1080, "bitrate_kbps": 6000, "fps": 30})
dji.stop_stream()
```

Or from a terminal: `python -m deskcam.dji pair | start [URL] | stop | map`.

## Layout

```
src/deskcam/
  server.py       the app: camera reader (ffmpeg), capture pipeline, face mask, hotkey, tray, API
  dji.py          DJI Osmo Bluetooth LE protocol and control
  config.py       settings and their defaults
  credentials.py  Wi-Fi password in the OS credential store
  net.py          LAN IP and RTMP URLs
  paths.py        data folder (~/DeskCam)
  control.py      the `deskcam` command
  static/index.html
tools/            investigation scripts: Wi-Fi and Bluetooth scanners, Bluetooth service map, camera hotspot probes
docs/             protocol notes and findings
```

## Credits

The DJI Bluetooth message formats come from the reverse-engineering work in
[Moblin](https://github.com/eerimoq/moblin), [dji-remote](https://github.com/dimadesu/dji-remote),
[node-osmo](https://github.com/datagutt/node-osmo), [DJILib.swift](https://github.com/Spillmaker/DJILib.swift)
and [djictl](https://github.com/xaionaro-go/djictl). DeskCam adds the Action 2 confirmation and the
"stay connected after START" finding. Face detection uses [YuNet](https://github.com/opencv/opencv_zoo)
from OpenCV Zoo (Apache-2.0).

## License

MIT, see [LICENSE](LICENSE).
