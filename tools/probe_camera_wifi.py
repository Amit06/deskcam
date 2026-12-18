"""Probe the DJI Action 2's own Wi-Fi hotspot for anything we can stream from.

Run it, then join the camera's Wi-Fi (DJIAction-xxxx) on this PC. It waits for that,
scans the camera for open ports and video endpoints, writes camera_wifi_probe.txt,
and exits once you are back on another network (or after 20 minutes).
Read-only: it only connects and asks "what are you?"; it changes nothing on the camera.
"""
import concurrent.futures
import ipaddress
import os
import re
import socket
import subprocess
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPORT = os.path.join(HERE, "camera_wifi_probe.txt")
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
lines = []


def out(msg):
    lines.append(f"{time.strftime('%H:%M:%S')}  {msg}")
    with open(REPORT, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def run(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=20, creationflags=NOWIN).stdout
    except Exception as e:
        return f"<{e}>"


def ssid():
    m = re.search(r"^\s*SSID\s*:\s*(.+)$", run(["netsh", "wlan", "show", "interfaces"]), re.M)
    return m.group(1).strip() if m else ""


def wifi_ipconfig():
    """IPv4 address, mask and gateway of the Wi-Fi adapter."""
    ps = ("$c = Get-NetIPConfiguration | ? { $_.NetAdapter.InterfaceDescription -match 'Wi-?Fi|Wireless|802.11' "
          "-and $_.NetAdapter.Status -eq 'Up' } | Select -First 1; "
          "\"$($c.IPv4Address.IPAddress)|$($c.IPv4Address.PrefixLength)|$($c.IPv4DefaultGateway.NextHop)\"")
    parts = run(["powershell", "-NoProfile", "-Command", ps]).strip().split("|")
    return (parts + ["", "", ""])[:3]


def open_port(ip, port):
    try:
        with socket.create_connection((ip, port), timeout=0.4):
            return port
    except Exception:
        return None


def banner(ip, port):
    probes = [b"OPTIONS rtsp://%s/ RTSP/1.0\r\nCSeq: 1\r\n\r\n" % ip.encode(),
              b"GET / HTTP/1.0\r\nHost: %s\r\n\r\n" % ip.encode()]
    res = []
    for p in probes:
        try:
            with socket.create_connection((ip, port), timeout=1.5) as s:
                s.settimeout(1.5)
                try:
                    first = s.recv(256)  # some services talk first
                except Exception:
                    first = b""
                s.sendall(p)
                try:
                    data = first + s.recv(512)
                except Exception:
                    data = first
                if data:
                    res.append(data[:200])
        except Exception as e:
            res.append(f"<{type(e).__name__}>".encode())
    return res


def main():
    out("probe started; waiting for this PC to join a DJIAction-* Wi-Fi network…")
    t0 = time.time()
    while "djiaction" not in ssid().lower():
        if time.time() - t0 > 1200:
            out("gave up: never saw the camera's Wi-Fi within 20 minutes")
            return
        time.sleep(2)
    out(f"joined camera Wi-Fi: {ssid()}")
    ip = mask = gw = ""
    for _ in range(30):  # wait for DHCP
        ip, mask, gw = wifi_ipconfig()
        if ip and not ip.startswith("169.254"):
            break
        time.sleep(2)
    out(f"this PC: {ip}/{mask}   gateway (likely the camera): {gw or 'none'}")
    out("ARP table:\n" + run(["arp", "-a"]))

    targets = [gw] if gw else []
    if ip and mask:
        net = ipaddress.ip_network(f"{ip}/{mask}", strict=False)
        if net.num_addresses <= 256:  # sweep the small subnet for other devices
            with concurrent.futures.ThreadPoolExecutor(128) as ex:
                alive = [str(h) for h, ok in zip(net.hosts(), ex.map(
                    lambda h: any(open_port(str(h), p) for p in (80, 554, 8080, 443)), net.hosts())) if ok]
            targets += [a for a in alive if a not in targets and a != ip]
    if not targets:
        out("no camera address found (no gateway, no responding hosts)")

    for t in targets:
        out(f"scanning all TCP ports on {t} …")
        with concurrent.futures.ThreadPoolExecutor(400) as ex:
            ports = sorted(p for p in ex.map(lambda p: open_port(t, p), range(1, 65536)) if p)
        out(f"{t} open TCP ports: {ports or 'none'}")
        for p in ports[:40]:
            for b in banner(t, p):
                out(f"  {t}:{p} -> {b!r}")
        for path in ("rtsp://{}/live", "rtsp://{}:554/", "http://{}/", "http://{}:8080/"):
            url = path.format(t)
            r = run(["ffprobe", "-v", "error", "-rw_timeout", "3000000", "-show_entries",
                     "stream=codec_name,width,height", "-of", "compact", url])
            out(f"  ffprobe {url}: {r.strip() or 'nothing'}")

    out("SCAN DONE. Switch this PC back to your home Wi-Fi now.")
    while "djiaction" in ssid().lower() and time.time() - t0 < 1800:
        time.sleep(3)
    out(f"back on: {ssid() or 'no Wi-Fi'}; probe finished")


if __name__ == "__main__":
    main()
