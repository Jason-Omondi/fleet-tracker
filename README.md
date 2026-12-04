# fleet-tracker

![The tracker case opening up: lid, antennas, PCB, battery, base](media/assembly.gif)

## What

A GPS tracker for vehicles, designed end to end and runnable on a PC:

- **Hardware:** a 62 x 46 mm, 4-layer PCB built around a Quectel BG95-M3 (LTE-M / NB-IoT / EGPRS modem with
  built-in GNSS), a soldered-down **MFF2 eSIM**, USB-C charging and a 1-cell LiPo. KiCad 10, generated from
  Python. ERC and DRC are clean, with schematic parity.
- **Enclosure:** a two-part case (74 x 58 x 22.6 mm) with a GNSS patch and an LTE flex antenna inside, light
  pipes for the LEDs, a power button and a USB-C port. Modelled in build123d. STL files are ready to print.
- **Virtual device:** the tracker's firmware logic running in Python. It boots, downloads an eSIM profile,
  attaches to LTE-M, gets a GNSS fix and records pings. It buffers pings in dead zones and uploads them in
  batches, and it models the battery, charging and brown-out.
- **3D viewer:** the real board and case in the browser, driven live by the virtual device: the LEDs blink,
  the USB plug goes in when charging, and the case explodes to show the eSIM.

![The board turning over](media/board_spin.gif)

## Why

It's the device side of [fleet-stream](https://github.com/Jason-Omondi/fleet-stream), a real-time fleet-tracking pipeline:
simulator → ingest API → Redpanda → TimescaleDB / Redis → live map. The pipeline's simulator only produces
JSON. This repo shows where those pings would really come from, and the behaviour the pipeline has to
survive:

- pings recorded while there is no network, uploaded late in a batch;
- the same batch retried after a lost acknowledgement, with the same `event_id`s;
- devices that go silent because the battery browned out or the eSIM profile was disabled.

The pings use fleet-stream's ping v1 format, and a contract test checks them against fleet-stream's golden
file. The virtual device uploads to fleet-stream's ingest API, or to a local file when run on its own.

## How it works

![Inside the assembled tracker, lid see-through, USB-C cable ready to plug in](media/inside.png)

**The board.** The BG95-M3 runs the tracker application itself (QuecOpen), so there is no separate
microcontroller.

| Block | Parts | Notes |
|---|---|---|
| Cellular + GNSS | U1 BG95-M3 | LTE Cat M1 / NB2 / EGPRS, GNSS on its own antenna input |
| eSIM | U2 eUICC, MFF2 package | Wired to the modem's USIM interface with 22 Ω series resistors and a 10 kΩ data pull-up |
| Antennas | J3 (LTE), J4 (GNSS) u.FL | Each behind a pi matching network (0 Ω plus two unfitted capacitors) for tuning on the bench |
| Power | J1 USB-C, U3 MCP73831, J2 LiPo | 450 mA charging; the battery feeds the modem directly (VBAT 3.3–4.3 V), with a 100 µF bulk capacitor for transmit bursts |
| Interface | SW1 power key, D1 network LED, D2 charge LED | D1 is driven through Q1 because NET_STATUS is 1.8 V logic |
| Debug | TXD, RXD, 1V8, RST, STA, GND test pads | 1.8 V UART |

The stack-up is signal + ground / ground plane / battery plane / signal + ground. Every ground and battery
pad drops to its plane through its own via, so only the signals are routed. A custom grid router in
`hardware/tools/gen_pcb.py` places and routes the whole board.

**Switching on.** The power-on sequence below is rendered from the board, with the LEDs following the
firmware's states:

![USB-C plugged in, charge LED, power key, then the network LED through boot, eSIM, search, attached and uplink](media/power_on.gif)

| State | What the firmware does | Network LED |
|---|---|---|
| BOOT | Modem starts its application; GNSS goes on (cold start) | off |
| SIM_INIT | Reads the eUICC (EID, profiles) | off |
| PROFILE_DOWNLOAD | No operator profile yet: requests one, the way an IoT eSIM does under GSMA SGP.32 | short blink every 2 s |
| NET_SEARCH | Profile enabled, searching for LTE-M | short blink every 2 s |
| ATTACHED | Registered; a ping every 5 s while moving (30 s when parked), uploaded in batches | short blink every 3 s |
| uplink | Sends the buffered batch; on failure, backs off and retries the same pings with the same `event_id`s | fast flicker |
| NO_SERVICE | Tunnel or disabled profile: keeps recording and buffering, nothing is dropped | short blink every 2 s |
| BROWNOUT | Battery below 3.3 V: modem off | off |

**The live view.** `device/server.py` runs the firmware at 10 ticks a second and streams its state to the
viewer (Server-Sent Events). Buttons in the viewer drive the device: power key, USB-C, tunnel, eSIM on/off,
route dead zone, drain battery.

![The 3D viewer with live device state](media/viewer.png)

![Show the eSIM: the case opened up around U2](media/viewer_esim.png)

**Status and limits.** This is a design study, not a production device.

- **Not reviewed for manufacture.** Check every footprint against its datasheet, especially the MFF2 eSIM pad
  map (`hardware/tools/make_footprints.py`), which differs between eUICC vendors.
- **RF is laid out, not designed.** The 0.3 mm antenna traces are a placeholder: the real 50 Ω width comes
  from the fab's stack-up, and the matching networks need a VNA.
- **Via-in-pad.** The vias under the module's inner ground pads must be filled and capped.
- **Simulated identifiers.** The eSIM, operator and network are simulated, and the EID and ICCID are fake.
- **Estimates.** Battery currents are rough averages, and the LED patterns are illustrative (check the BG95
  datasheet for the real NET_STATUS timing).
- **Simplified 3D models.** The BG95, eSIM and JST models are simple shapes built from nominal package sizes.

## Run it locally

You need **Python 3.14+** (for `uuid.uuid7`) and a browser. The device and viewer use only the standard
library, and three.js is included in `viewer/vendor`, so the viewer works offline.

```
git clone git@github.com:Jason-Omondi/fleet-tracker.git
cd fleet-tracker
py device\server.py           # macOS / Linux: python3 device/server.py
```

1. Open <http://127.0.0.1:8765>.
2. Press **Power key**. Within about 30 s the device boots, gets an eSIM profile, attaches and gets a fix.
3. Then try **Enter / leave tunnel**: pings turn orange (buffered) on the map and green once they're
   uploaded. Also try **Plug / unplug USB-C**, **Disable / enable eSIM** and **Drain battery**.

Uploaded batches are appended to `device/outbox/uplink.ndjson`, one JSON array per line: exactly the body
fleet-stream's `POST /pings` takes.

You can open the viewer in a particular state:
- `http://127.0.0.1:8765/?explode=0.8&lid=0.15` opens the case and makes the lid see-through.
- `http://127.0.0.1:8765/?esim=1` flies to the eSIM.

### Sending pings to fleet-stream

Start fleet-stream (its Docker stack plus `ingest` and `consumer`, see its README), then:

```
py device\server.py --vehicle-id KMGY-680B --autostart --ingest-url http://127.0.0.1:8080/pings
```

The device posts each batch to `POST /pings` and forgets the pings only after a 200, which ingest sends once
the batch is in its event log. When an upload fails:

| Response | What the device does |
|---|---|
| No connection, timeout, 429, 5xx | Keeps the pings and resends the same batch, waiting 2 s, then 4 s, up to 60 s between tries (longer if the server sends `Retry-After`) |
| 400 listing invalid pings | Drops those pings, since they can never be accepted, and resends the rest |
| Any other 400, 413, 415 | Drops the batch |

Add `--ack-log acks.txt` to record every acknowledged `event_id`, then check them all reached the database
with fleet-stream's `scripts\verify.ps1 -AckLog <path>`.

### Tests

```
py -m unittest discover -s device     # unit tests, plus the contract test when fleet-stream is next to this repo
scripts/e2e.sh                        # bash, with fleet-stream's Docker stack running (Windows: PYTHON=py)
```

The end-to-end check runs fleet-stream's ingest and consumer, drives the tracker over HTTP, stops ingest for
30 s so uploads fail and are retried, then checks that every acknowledged ping was stored exactly once. CI
runs both on every pull request.

### Rebuilding the design

Only needed if you change the hardware or the case. It requires KiCad 10, and build123d for the 3D parts.

```
# board: KiCad's bundled python
<kicad>\bin\python.exe hardware\tools\make_footprints.py
<kicad>\bin\python.exe hardware\tools\gen_schematic.py
<kicad>\bin\python.exe hardware\tools\gen_pcb.py
kicad-cli pcb drc --refill-zones --save-board --schematic-parity hardware\fleet-tracker.kicad_pcb
kicad-cli pcb export glb --user-origin 131x123mm --include-tracks --include-pads --include-silkscreen --include-soldermask --no-dnp -o viewer\models\board.glb hardware\fleet-tracker.kicad_pcb

# 3D parts and case: python -m venv .venv && .venv\Scripts\pip install build123d==0.13.0
.venv\Scripts\python.exe hardware\tools\make_models.py
.venv\Scripts\python.exe enclosure\enclosure.py

# README images and animations (needs Pillow)
py hardware\tools\make_media.py <kicad>\bin\kicad-cli.exe
```

The schematic is in `hardware/fleet-tracker.kicad_sch`, with a vector copy in
[`hardware/renders/fleet-tracker.svg`](hardware/renders/fleet-tracker.svg).

## Contributing

Pull requests go to `develop` and need passing CI and a code-owner review. See
[CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT. See [LICENSE](LICENSE). Two exceptions:

- three.js in `viewer/vendor/three` is MIT-licensed by its authors.
- Three footprints in `hardware/lib/tracker.pretty` are modified copies from the KiCad library, so they stay
  under CC BY-SA 4.0. See [its licence note](hardware/lib/tracker.pretty/LICENSE.md).
