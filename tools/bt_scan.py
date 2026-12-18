"""Listen for Bluetooth LE advertisements and flag DJI devices. Read-only: it never connects.
Usage: python bt_scan.py [seconds]"""
import asyncio
import sys

from bleak import BleakScanner

DJI_COMPANY_ID = 0x08AA  # Bluetooth SIG company identifier for SZ DJI Technology


async def main(seconds):
    found = {}

    def seen(dev, adv):
        found[dev.address] = (dev, adv)

    async with BleakScanner(detection_callback=seen):
        await asyncio.sleep(seconds)

    print(f"{len(found)} Bluetooth LE devices heard in {seconds}s")
    dji = []
    for addr, (dev, adv) in sorted(found.items(), key=lambda kv: -(kv[1][1].rssi or -999)):
        name = adv.local_name or dev.name or ""
        is_dji = DJI_COMPANY_ID in adv.manufacturer_data or any(
            k in name.lower() for k in ("dji", "osmo", "action"))
        if is_dji:
            dji.append(addr)
        mfr = ", ".join(f"0x{k:04X}:{v.hex()[:24]}" for k, v in adv.manufacturer_data.items())
        if is_dji or "--all" in sys.argv:
            print(f"  {'DJI >> ' if is_dji else '       '}{name or '<no name>':28} {addr}  rssi {adv.rssi}  {mfr}")
            if is_dji and adv.service_uuids:
                print(f"         services: {', '.join(adv.service_uuids)}")
    print(">>> DJI camera heard over Bluetooth" if dji else ">>> no DJI device heard")


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 15))
