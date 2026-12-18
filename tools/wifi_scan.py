"""Force a fresh Wi-Fi scan (Windows WLAN API) and list every access point,
flagging hidden networks and DJI hardware. Usage: python wifi_scan.py [--watch SECONDS]"""
import ctypes
import re
import subprocess
import sys
import time
from ctypes import wintypes

# Known DJI MAC prefixes (IEEE OUI registry; DJI uses several).
DJI_OUIS = {"60:60:1f", "34:d2:62", "48:1c:b9", "04:a8:5a", "0c:9a:e6", "8c:58:23", "e4:7a:2c", "58:b8:58", "9c:5a:8a"}

wlanapi = ctypes.WinDLL("wlanapi.dll")


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]


class WLAN_INTERFACE_INFO(ctypes.Structure):
    _fields_ = [("InterfaceGuid", GUID), ("strInterfaceDescription", ctypes.c_wchar * 256), ("isState", ctypes.c_uint)]


class WLAN_INTERFACE_INFO_LIST(ctypes.Structure):
    _fields_ = [("dwNumberOfItems", wintypes.DWORD), ("dwIndex", wintypes.DWORD), ("InterfaceInfo", WLAN_INTERFACE_INFO * 8)]


def trigger_scan():
    """Ask every Wi-Fi adapter for a fresh scan (Windows otherwise shows a cached list)."""
    handle, ver = wintypes.HANDLE(), wintypes.DWORD()
    if wlanapi.WlanOpenHandle(2, None, ctypes.byref(ver), ctypes.byref(handle)) != 0:
        return False
    ifaces = ctypes.POINTER(WLAN_INTERFACE_INFO_LIST)()
    wlanapi.WlanEnumInterfaces(handle, None, ctypes.byref(ifaces))
    for i in range(ifaces.contents.dwNumberOfItems):
        wlanapi.WlanScan(handle, ctypes.byref(ifaces.contents.InterfaceInfo[i].InterfaceGuid), None, None, None)
    wlanapi.WlanFreeMemory(ifaces)
    wlanapi.WlanCloseHandle(handle, None)
    return True


def scan():
    trigger_scan()
    time.sleep(4.5)  # a scan takes ~4 s
    txt = subprocess.run(["netsh", "wlan", "show", "networks", "mode=bssid"], capture_output=True, text=True).stdout
    aps, ssid = [], None
    for line in txt.splitlines():
        if m := re.match(r"^SSID \d+ : ?(.*)$", line):
            ssid = m.group(1).strip()
        elif m := re.match(r"^\s*BSSID \d+\s*: (\S+)", line):
            aps.append({"ssid": ssid, "bssid": m.group(1).lower()})
        elif aps and (m := re.match(r"^\s*(Signal|Band|Channel)\s*: (.+)$", line)):
            aps[-1][m.group(1).lower()] = m.group(2).strip()
    return aps


SEEN_FIRST = set()


def report(aps):
    if not SEEN_FIRST:
        SEEN_FIRST.update(a["bssid"] for a in aps)
        print(f"{time.strftime('%H:%M:%S')}  baseline: {len(aps)} access points; now watching for new ones", flush=True)
        return
    print(f"{time.strftime('%H:%M:%S')}  {len(aps)} access points")
    for a in sorted(aps, key=lambda a: -int(a.get("signal", "0%").rstrip("%"))):
        oui = a["bssid"][:8]
        tags = []
        if not a["ssid"]:
            tags.append("HIDDEN")
        if oui in DJI_OUIS:
            tags.append("DJI HARDWARE")
        if "dji" in (a["ssid"] or "").lower():
            tags.append("DJI NAME")
        if a["bssid"] not in SEEN_FIRST:
            tags.append("NEW")
        if (tags and tags != ["HIDDEN"]) or "--all" in sys.argv:
            print(f"  {a['ssid'] or '<hidden>':32} {a['bssid']}  {a.get('signal','?'):>4}  "
                  f"{a.get('band','?'):8} ch {a.get('channel','?'):>3}  {' '.join(tags)}")


if __name__ == "__main__":
    watch = int(sys.argv[sys.argv.index("--watch") + 1]) if "--watch" in sys.argv else 0
    t0 = time.time()
    while True:
        aps = scan()
        report(aps)
        if any("dji" in (a["ssid"] or "").lower() or a["bssid"][:8] in DJI_OUIS for a in aps):
            print(">>> DJI camera network FOUND", flush=True)
            break
        if time.time() - t0 >= watch:
            break
