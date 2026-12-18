"""Connect to the DJI camera over Bluetooth LE, list its services/characteristics,
read the readable ones, and listen to notifications. Sends no commands.
Usage: python bt_map.py [CAMERA_BT_ADDRESS] [listen_seconds]"""
import asyncio
import sys
import time

from bleak import BleakClient, BleakScanner

NAME_PREFIX = "DJIAction"
ARGS = [a for a in sys.argv[1:] if not a.isdigit()]
ADDR = (ARGS[0] if ARGS else "").upper()  # optional: camera Bluetooth address


async def main(listen):
    print("looking for the camera…", flush=True)
    dev = await BleakScanner.find_device_by_filter(
        lambda d, a: (ADDR and d.address.upper() == ADDR) or (a.local_name or "").startswith(NAME_PREFIX),
        timeout=20)
    if dev is None:
        print("camera not found over Bluetooth (is it on and close by?)")
        return
    print(f"found {dev.name} {dev.address}; connecting…", flush=True)
    async with BleakClient(dev, timeout=20) as client:
        print(f"connected: {client.is_connected}  mtu={client.mtu_size}", flush=True)
        notify = []
        for svc in client.services:
            print(f"\nSERVICE {svc.uuid}  {svc.description}")
            for ch in svc.characteristics:
                props = ",".join(ch.properties)
                line = f"  CHAR {ch.uuid}  [{props}]  handle={ch.handle}  {ch.description}"
                if "read" in ch.properties:
                    try:
                        v = await client.read_gatt_char(ch)
                        line += f"\n       value: {v.hex(' ')}  {v!r}"
                    except Exception as e:
                        line += f"\n       read failed: {e}"
                print(line, flush=True)
                if "notify" in ch.properties or "indicate" in ch.properties:
                    notify.append(ch)

        t0 = time.time()

        def on_note(ch, data):
            print(f"  +{time.time() - t0:5.1f}s NOTIFY {ch.uuid[4:8]}: {bytes(data).hex(' ')}", flush=True)

        for ch in notify:
            try:
                await client.start_notify(ch, on_note)
            except Exception as e:
                print(f"  could not subscribe to {ch.uuid}: {e}")
        print(f"\nlistening to {len(notify)} notify characteristics for {listen}s…", flush=True)
        await asyncio.sleep(listen)
    print("disconnected")


if __name__ == "__main__":
    secs = [int(a) for a in sys.argv[1:] if a.isdigit()]
    asyncio.run(main(secs[0] if secs else 15))
