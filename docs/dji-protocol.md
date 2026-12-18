# DJI Osmo Action: Bluetooth LE livestream control

These notes cover what DeskCam sends, and what an **Osmo Action 2** answered, on 2026-12-19.
The message formats come from community reverse-engineering (Moblin, dji-remote, node-osmo,
DJILib.swift, djictl). The Action 2 results are new: those projects list it as not working.

## Finding the camera

- Advertises with Bluetooth SIG company ID **0x08AA** (SZ DJI Technology). The manufacturer data
  after the company ID starts with a little-endian model ID:

  | Model ID | Camera |
  |---|---|
  | 0x0010 | Osmo Action 2 |
  | 0x0012 | Osmo Action 3 |
  | 0x0014 | Osmo Action 4 |
  | 0x0015 | Osmo Action 5 Pro |
  | 0x0017 | Osmo 360 |
  | 0x0018 | Osmo Action 6 |
  | 0x0020 / 0x0021 | Osmo Pocket 3 / 4 |

- Local name `DJIAction-XXXXXX`. GATT service **FFF0**:
  - **FFF5**: write (write-without-response supported). Action 2/3/4 commands go here.
  - **FFF3**, **FFF4**: notify/indicate. On the Action 2, replies arrived on FFF4.
- A phone running DJI Mimo keeps the camera's Bluetooth busy; close Mimo first.

## Frame format

```
55 | len | 04 | crc8 | target (u16) | id (u16) | type (u24) | payload | crc16 (u16)
```

- All multi-byte fields are little-endian. `len` = 13 + payload length (the whole frame).
- `crc8` covers the first 3 bytes. It is CRC-8 with poly 0x31 and init 0xEE, reflected
  (as a bitwise loop: init 0x77, poly 0x8C, shifting right).
- `crc16` covers everything before it. It is CRC-16 with poly 0x1021 and init 0x496C, reflected
  (loop: init 0x3692, poly 0x8408).
- Replies set bit 0x80 in the type's top byte (0x450740 → 0x4507C0) and echo the id.
- Send in 20-byte chunks about 30 ms apart.

## Sequence that works on the Action 2

| Step | target | id | type | payload | Action 2 reply |
|---|---|---|---|---|---|
| PAIR | 0x0702 | 0x8092 | 0x450740 | `20` + ASCII `284ae5b8d76b3375a04a6417ad71bea3` + len-prefixed PIN | `00 02` first time (approve on camera; event type 0x460740 payload `01`), then `00 01` (already paired) |
| STOP | 0x0802 | 0xEAC8 | 0x8E0240 | `01 01 1a 00 01 02` | `00` |
| PREPARE | 0x0802 | 0x8C12 | 0xE10240 | `1a` | `00` |
| WIFI | 0x0702 | 0x8C19 | 0x470740 | len-prefixed SSID + len-prefixed password | `00` = joined |
| START | 0x0802 | 0x8C2C | 0x780840 | see below | `00` |

START payload (Action 2/3 layout):

```
00 2E 00 <res> <bitrate u16 kbps> 02 00 <fps> 00 00 00 <url len> 00 <url bytes>
res: 0x47 = 480p, 0x04 = 720p, 0x0A = 1080p        fps: 0x02 = 25, 0x03 = 30
```

## The catch: stay connected after START

After acknowledging START, the Action 2 spends about **5–20 seconds** joining Wi-Fi and connecting
to the RTMP server, reporting progress in status events (type **0x03EE80**, roughly once a second).
The meaning of the bytes isn't decoded yet. This is the sequence observed on a successful start:

```
02 09 00 00 00 00 00 00 20
02 08 00 00 00 00 00 00 30
02 08 01 00 00 00 00 00 30
02 08 02 00 00 00 00 00 30   <- video reaches the RTMP server around here
```

**If the central disconnects right after the START reply, the camera abandons the stream and no
video ever arrives.** Staying connected until video arrives (DeskCam waits up to
`dji.hold_after_start_s`) made it work every time. This may be why the Action 2 was believed unsupported.

Once streaming, the camera itself is the RTMP client (its Wi-Fi MAC connects to the server);
Bluetooth can be dropped and the stream continues.

## Wake-up after a cold power-on

After the camera is switched on from fully off, the Action 2 still answers PAIR (`00 01`), but its
camera core can stay silent: no reply to STOP/PREPARE and no 0x03EE80 status events. Letting DJI
Mimo connect once (then closing Mimo) wakes it, and the full sequence works again. The message Mimo
sends to wake it hasn't been identified yet; a Bluetooth HCI snoop log from Mimo would reveal it.
DeskCam reports this case with a hint instead of a bare timeout.

## Why other remotes fail on the Action 2

Two differences from newer cameras, both visible in the replies above:

1. The **WIFI reply is a single byte `00`**. Code that requires `00 00` (as Moblin's does) treats a
   successful join as a failure and stops before START.
2. **Disconnecting right after START** aborts the stream setup (see above).

## Other findings

- After "reset device connection" on the camera, its Bluetooth name suffix can change
  (`DJIAction-XXXXXX`); match on the prefix or the address, not the full name.

- **USB webcam mode** shows up as "UVC Camera" with 1280×720 and 1920×1080 at 30 fps only
  (MJPEG/H.264). OpenCV's DirectShow and MSMF backends only negotiate 720p; ffmpeg's dshow input gets 1080p.
- **The camera's own Wi-Fi hotspot** (5 GHz, enabled by Mimo over Bluetooth) runs FTP on 21
  (password-protected), lighttpd on 80 (403 on `/` and `/DCIM`) and a proprietary live-view
  service on 7001 (not RTSP or RTMP). It is not a practical source of live video.
