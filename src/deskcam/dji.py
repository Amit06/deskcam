"""Control a DJI Osmo Action camera over Bluetooth LE, without DJI Mimo.

Confirmed working on the DJI Action 2 (2026-12-19): pair, stop, prepare, join Wi-Fi,
start an RTMP livestream. Protocol from the open-source reverse-engineering in
dji-remote (Kotlin, MIT), node-osmo (TypeScript, MIT) and DJILib.swift.

Library use (works without the rest of DeskCam; needs only `bleak`):
    from deskcam import dji
    dji.start_stream("rtmp://192.168.1.10:1935/live/cam", "MyWiFi", "password",
                     settings={"resolution": 1080, "bitrate_kbps": 6000, "fps": 30})
    dji.stop_stream()

Command line (settings from settings.json, password from the OS credential store):
    python -m deskcam.dji pair            pair + harmless stop/prepare test
    python -m deskcam.dji start [URL]     start streaming to DeskCam (or URL)
    python -m deskcam.dji stop            stop streaming
    python -m deskcam.dji map             connect and list Bluetooth characteristics only
"""
import asyncio
import struct
import time

from bleak import BleakClient, BleakScanner

# ---- protocol constants: (target, id, type) ----
PAIR = (0x0702, 0x8092, 0x450740)
STOP = (0x0802, 0xEAC8, 0x8E0240)
PREPARE = (0x0802, 0x8C12, 0xE10240)
WIFI = (0x0702, 0x8C19, 0x470740)
START = (0x0802, 0x8C2C, 0x780840)
PAIR_APPROVED_EVENT = 0x460740
STATUS_EVENT = 0x03EE80                   # periodic camera status (seen on the Action 2)
PAIR_PREFIX = b"\x20" + b"284ae5b8d76b3375a04a6417ad71bea3"
STOP_PAYLOAD = bytes.fromhex("01 01 1a 00 01 02")
RESOLUTIONS = {480: 0x47, 720: 0x04, 1080: 0x0A}
FRAME_RATES = {25: 0x02, 30: 0x03}
NAMES = {0x8092: "PAIR", 0xEAC8: "STOP", 0x8C12: "PREPARE", 0x8C19: "WIFI", 0x8C2C: "START"}
# Bluetooth model ids (manufacturer data after DJI company id 0x08AA)
MODELS = {0x0010: "Osmo Action 2", 0x0012: "Osmo Action 3", 0x0014: "Osmo Action 4",
          0x0015: "Osmo Action 5 Pro", 0x0017: "Osmo 360", 0x0018: "Osmo Action 6",
          0x0020: "Osmo Pocket 3", 0x0021: "Osmo Pocket 4"}

DEFAULT_SETTINGS = {"address": "", "name_prefix": "DJIAction", "pin": "dskc", "resolution": 1080,
                    "bitrate_kbps": 6000, "fps": 30, "scan_seconds": 60, "hold_after_start_s": 40}


# ---- frame encoding ----
def crc8(data):
    """CRC-8: poly 0x31, init 0xEE, reflected in/out (loop uses reflected init 0x77, poly 0x8C)."""
    crc = 0x77
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8C if crc & 1 else crc >> 1
    return crc


def crc16(data):
    """CRC-16: poly 0x1021, init 0x496C, reflected in/out (loop uses reflected init 0x3692, poly 0x8408)."""
    crc = 0x3692
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if crc & 1 else crc >> 1
    return crc


def frame(msg, payload=b""):
    """0x55 | len | 0x04 | crc8 | target u16 | id u16 | type u24 | payload | crc16 (all little-endian)."""
    target, mid, mtype = msg
    head = bytes([0x55, 13 + len(payload), 0x04])
    body = head + bytes([crc8(head)]) + struct.pack("<HH", target, mid) + mtype.to_bytes(3, "little") + payload
    return body + struct.pack("<H", crc16(body))


def parse(data):
    """Split bytes into frames: list of (target, id, type, payload, crc_ok)."""
    out, i = [], 0
    while i + 13 <= len(data):
        if data[i] != 0x55:
            i += 1
            continue
        n = data[i + 1]
        f = data[i:i + n]
        if len(f) < n or n < 13:
            break
        ok = crc8(f[:3]) == f[3] and crc16(f[:-2]) == struct.unpack("<H", f[-2:])[0]
        target, mid = struct.unpack("<HH", f[4:8])
        out.append((target, mid, int.from_bytes(f[8:11], "little"), f[11:-2], ok))
        i += n
    return out


def pack_str(s):
    b = s.encode()
    return bytes([len(b)]) + b


def pack_url(s):
    b = s.encode()
    return bytes([len(b), 0]) + b


def start_payload(url, resolution=1080, bitrate_kbps=6000, fps=30, new_protocol=False):
    return (bytes([0x00, 0x2A if new_protocol else 0x2E, 0x00, RESOLUTIONS[resolution]])
            + struct.pack("<H", bitrate_kbps) + b"\x02\x00" + bytes([FRAME_RATES[fps]])
            + b"\x00\x00\x00" + pack_url(url))


class DjiError(RuntimeError):
    pass


class DjiCamera:
    """One Bluetooth session with the camera. Use as: async with DjiCamera(settings, log) as cam: ..."""

    def __init__(self, settings=None, log=print):
        self.s = {**DEFAULT_SETTINGS, **(settings or {})}
        self.log = log
        self.client = None
        self.write_char = None
        self.replies = asyncio.Queue()
        self.last_status = None
        self.model = None

    async def __aenter__(self):
        await self.connect()
        return self

    async def __aexit__(self, *exc):
        if self.client is not None:
            await self.client.disconnect()
            self.log("bluetooth: disconnected")

    async def connect(self):
        addr, prefix = self.s["address"].upper(), self.s["name_prefix"]
        self.log(f"bluetooth: looking for the camera (up to {self.s['scan_seconds']} s; close DJI Mimo first)")
        found, t0 = None, time.time()

        def match(d, adv):
            return (addr and d.address.upper() == addr) or (adv.local_name or "").startswith(prefix)

        while found is None and time.time() - t0 < self.s["scan_seconds"]:
            async with BleakScanner() as scanner:
                end = time.time() + 6
                while time.time() < end and found is None:
                    for d, adv in scanner.discovered_devices_and_advertisement_data.values():
                        if match(d, adv):
                            found = (d, adv)
                            break
                    await asyncio.sleep(0.3)
        if found is None:
            raise DjiError("camera not found over Bluetooth: is it on, nearby, and disconnected from Mimo?")
        dev, adv = found
        mfr = adv.manufacturer_data.get(0x08AA)
        if mfr and len(mfr) >= 2:
            self.model = MODELS.get(int.from_bytes(mfr[:2], "little"), f"unknown model 0x{int.from_bytes(mfr[:2], 'little'):04X}")
        self.log(f"bluetooth: found {adv.local_name or dev.name} {dev.address} ({self.model or 'model ?'}); connecting")
        self.client = BleakClient(dev, timeout=25)
        await self.client.connect()
        chars = {ch.uuid[4:8]: ch for s in self.client.services for ch in s.characteristics}
        for uuid in ("fff3", "fff4"):
            if uuid in chars and {"notify", "indicate"} & set(chars[uuid].properties):
                await self.client.start_notify(chars[uuid], self._on_notify)
        for uuid in ("fff5", "fff3"):  # Action 2/3/4 write to FFF5; Action 5 Pro uses FFF3
            if uuid in chars and {"write", "write-without-response"} & set(chars[uuid].properties):
                self.write_char = chars[uuid]
                break
        if self.write_char is None:
            raise DjiError("no writable DJI characteristic (FFF5/FFF3) found")
        self.log(f"bluetooth: connected, writing to {self.write_char.uuid[4:8]}")

    def _on_notify(self, ch, data):
        for target, mid, mtype, payload, ok in parse(bytes(data)):
            if mtype == STATUS_EVENT:
                self.last_status = payload
                continue
            self.log(f"bluetooth: <- {NAMES.get(mid, hex(mid))} type=0x{mtype:06X} payload={payload.hex(' ')}"
                     + ("" if ok else " (bad crc)"))
            self.replies.put_nowait((mid, mtype, payload))

    async def send(self, msg, payload=b"", secret=False):
        f = frame(msg, payload)
        self.log(f"bluetooth: -> {NAMES.get(msg[1])} " + ("(contains Wi-Fi password, not logged)" if secret else f.hex(" ")))
        no_resp = "write-without-response" in self.write_char.properties
        for i in range(0, len(f), 20):  # 20-byte chunks 30 ms apart, as the reference apps do
            await self.client.write_gatt_char(self.write_char, f[i:i + 20], response=not no_resp)
            await asyncio.sleep(0.03)

    async def wait(self, mid=None, mtype=None, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            try:
                r = await asyncio.wait_for(self.replies.get(), max(0.1, end - time.time()))
            except asyncio.TimeoutError:
                break
            if (mid is None or r[0] == mid) and (mtype is None or r[1] == mtype):
                return r
        return None

    async def request(self, msg, payload=b"", timeout=10, secret=False):
        await self.send(msg, payload, secret=secret)
        r = await self.wait(msg[1], timeout=timeout)
        if r is None:
            if self.last_status is None:  # camera core silent: seen after a cold power-on
                raise DjiError(f"no reply to {NAMES.get(msg[1])}: the camera isn't responding. "
                               "Connect DJI Mimo to it once, close Mimo, then try again")
            raise DjiError(f"no reply to {NAMES.get(msg[1])}")
        return r[2]

    # ---- high-level steps ----
    async def pair(self, approval_timeout=60):
        reply = await self.request(PAIR, PAIR_PREFIX + pack_str(self.s["pin"]))
        if reply[:2] == b"\x00\x01":
            self.log("bluetooth: already paired")
            return
        self.log(f"bluetooth: APPROVE THE PAIRING ON THE CAMERA SCREEN (PIN {self.s['pin']})")
        ev = await self.wait(mtype=PAIR_APPROVED_EVENT, timeout=approval_timeout)
        if not ev or ev[2][:1] != b"\x01":
            raise DjiError("pairing was not approved on the camera")
        self.log("bluetooth: pairing approved")

    async def stop_stream(self):
        return await self.request(STOP, STOP_PAYLOAD)

    async def prepare(self):
        return await self.request(PREPARE, b"\x1a")

    async def join_wifi(self, ssid, password):
        reply = await self.request(WIFI, pack_str(ssid) + pack_str(password), timeout=30, secret=True)
        if reply[:1] != b"\x00":
            raise DjiError(f"camera could not join Wi-Fi \"{ssid}\" (reply {reply.hex(' ')}): wrong password?")
        self.log(f"bluetooth: camera joined Wi-Fi \"{ssid}\"")

    async def start_stream(self, url):
        reply = await self.request(START, start_payload(url, self.s["resolution"], self.s["bitrate_kbps"],
                                                        self.s["fps"]), timeout=60)
        if reply[:1] != b"\x00":
            raise DjiError(f"camera refused to start streaming (reply {reply.hex(' ')})")
        self.log(f"bluetooth: camera accepted: {self.s['resolution']}p/{self.s['fps']}fps "
                 f"{self.s['bitrate_kbps']} kbps to {url}")

    async def hold(self, seconds, until=None):
        """Stay connected while the camera sets up the stream (about 20 s on the Action 2).
        Disconnecting right after START aborts the setup. Stops early once until() is true."""
        end, seen = time.time() + seconds, None
        while time.time() < end:
            if self.last_status is not None and self.last_status[:3] != seen:
                seen = self.last_status[:3]
                self.log(f"bluetooth: camera status {self.last_status.hex(' ')}")
            if until is not None and until():
                return True
            await asyncio.sleep(0.5)
        return until() if until is not None else True


# ---- simple synchronous entry points (for DeskCam, scripts, assistants) ----
async def _start(url, ssid, password, settings, log, until):
    async with DjiCamera(settings, log) as cam:
        await cam.pair()
        await cam.stop_stream()
        await cam.prepare()
        await cam.join_wifi(ssid, password)
        await cam.start_stream(url)
        await cam.hold(cam.s["hold_after_start_s"], until)
        return cam.model


async def _stop(settings, log):
    async with DjiCamera(settings, log) as cam:
        await cam.pair()
        await cam.stop_stream()


def start_stream(url, ssid, password, settings=None, log=print, until=None):
    """Pair -> join Wi-Fi -> stream to url, staying connected until until() is true (video
    arrived) or hold_after_start_s passes. Returns the camera model name. Raises DjiError."""
    return asyncio.run(_start(url, ssid, password, settings, log, until))


def stop_stream(settings=None, log=print):
    asyncio.run(_stop(settings, log))


def current_ssid():
    """The Wi-Fi network this PC is on (Windows only; returns "" elsewhere)."""
    import subprocess
    import sys
    if sys.platform != "win32":
        return ""
    out = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, text=True,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    return next((l.split(":", 1)[1].strip() for l in out.splitlines() if l.strip().startswith("SSID")), "")


def main(argv=None):
    import sys
    from . import config, credentials

    argv = sys.argv[1:] if argv is None else argv
    cfg = config.load()
    dji = cfg["dji"]
    cmd = argv[0] if argv else ""
    if cmd == "start":
        ssid = dji["wifi_ssid"] or current_ssid()
        if not credentials.has(ssid) and not credentials.ask_in_separate_process(ssid):
            sys.exit("no Wi-Fi password given")
        if len(argv) > 1:
            url = argv[1]
        else:
            from . import net
            url = net.rtmp_url(cfg)
        start_stream(url, ssid, credentials.get(ssid), dji)
    elif cmd == "stop":
        stop_stream(dji)
    elif cmd in ("pair", "map"):
        async def run():
            async with DjiCamera(dji) as cam:
                if cmd == "pair":
                    await cam.pair()
                    await cam.stop_stream()
                    await cam.prepare()
                    print("pair test OK")
        asyncio.run(run())
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
