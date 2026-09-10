# ARKA Mission Control

Ground station for the IN-SPACe CAN-7USAT / Model Rocketry competition, team **055**.

Receives Annexure-2 telemetry, validates it, shows it live, and writes
`Flight_055.csv`. Runs against a simulated rocket today and real radios on launch
day, with no code change between them.

```
python3 run_dashboard.py
```

Opens `http://127.0.0.1:8080/` with a simulated flight already running. No
install step, no dependencies.

---

## Requirements

Python 3.9 or newer. Nothing else.

`pyserial` is needed **only** when talking to a real serial port
(`pip install pyserial`). The simulator, the replay mode and the whole test
suite run without it.

## Running it

```
python3 run_dashboard.py                          simulated flight
python3 run_dashboard.py --config mission.json    from a config file
python3 run_dashboard.py --replay logs/Flight_055.csv
python3 run_dashboard.py --write-example mission.json
python3 -m pytest tests/ -q                       260 tests, about 20 seconds
```

## Going from simulator to real radios

This is the one thing the whole design exists to make easy. Write a config:

```
python3 run_dashboard.py --write-example mission.json
```

then edit only the `sources` list:

```json
"sources": [
  {"kind": "serial", "link": "LINK1", "path_id": "LORA",
   "port": "/dev/tty.usbserial-A9007UX1", "baud": 9600,
   "description": "868 MHz LoRa"},
  {"kind": "serial", "link": "LINK1", "path_id": "XBEE",
   "port": "/dev/tty.usbserial-B0011TY2", "baud": 9600,
   "description": "2.4 GHz XBee"}
]
```

and run `python3 run_dashboard.py --config mission.json`. Nothing else changes.
Every input sits behind the same `TelemetrySource` interface, which yields raw
CSV lines and a receive time, so the simulator and the radio go through an
identical parse, validate, merge and log path.

`kind` is one of `simulator`, `serial` or `replay`. `link` is `LINK1`, `LINK2`
or `LINK3`.

## On launch day

1. Start the dashboard with your config. **The uplink comes up inhibited.**
2. When your slot is called, press **ARM UPLINK**.
3. Zero the barometer and accelerometer on the pad.
4. After jury clearance, **Start telemetry**. This is what creates
   `Flight_055.csv`; nothing is written before it.
5. Watch the freshness banner. Green means live. Anything else means the numbers
   on screen are not current, and they are struck through and desaturated so
   they cannot be misread.
6. After launch, a countdown shows the 90 minute transmission deadline.
7. Inhibit the uplink when you are done.

## The plots

**Primary**, side by side at the top:

- **Altitude vs time**, the whole flight, with apogee called out.
- **Thrust curve**, windowed to the burn, with peak thrust, total impulse and
  burn duration.

**Secondary**, below: pressure, temperature, acceleration (X/Y/Z on one axis),
spin rate.

### The thrust curve is derived, not measured

Annexure-2 has no thrust field, so it is computed as

```
thrust = vehicle_mass_kg * ACCEL_Z
```

**Set `vehicle_mass_kg` in your config to the real lift-off mass.** Every number
on that plot scales directly with it, so a wrong mass gives a plausible curve
that is simply untrue.

Known limits, all stated on screen:

- **Drag is neglected**, so the impulse reads low. Against the simulator's known
  900 Ns motor it reports about 830 Ns, an 8% underestimate. Treat it as a floor.
- **Mass is treated as constant** while propellant burns, so late-burn thrust
  reads slightly low.
- **Before ignition the trace sits at one vehicle weight** (41 N for 4.2 kg).
  That is the launch rail holding the vehicle up, not thrust. It is left visible
  because it doubles as an accelerometer check: a different baseline means the
  accelerometer needs zeroing. It is excluded from the impulse and burn figures.

The plot windows itself to `thrust_window_s` after launch detection. Over a full
117 s flight a thrust curve would otherwise be a spike against a flat line.

## What the dashboard guarantees

**Old data never looks current.** Values go stale at 1.0 s and lost at 3.0 s (ten
and thirty missed packets at 10 Hz). Stale readings desaturate and show their
age; lost readings are struck through. Status is always computed from the
current clock, never cached, so a stalled process reports LOST rather than a
frozen NOMINAL.

**A bad packet cannot break anything.** `decode()` never raises and never
returns a packet it does not trust. Rejected rows have no packet object at all,
so they cannot reach the display by accident, and they never enter the chart
history or the competition log. They are kept in the inspector so they can be
looked at.

**Redundancy is error correction, not just uptime.** Link 1 runs over two radios
carrying the same packets. The first *usable* copy wins, so a bad-CRC copy on
the LoRa is transparently covered by a clean copy on the XBee. Duplicate counts
show that both radios are genuinely working.

**Links are never conflated.** Link 1, Link 2 and Link 3 report independently,
and Link 1's two radios are broken out underneath it. If one radio dies and the
other is silently carrying the mission, the display says so.

**Commands are honest about what they achieved.** `EXPLICIT` means the vehicle
acknowledged. `INFERRED` means telemetry changed as expected, and says so.
`UNCONFIRMABLE` means success and a dead link are indistinguishable, which is
the truth for anything that turns a transmitter off. Nothing shows a green tick
because a button was pressed.

**Interlocks are enforced on the server.** The uplink gate, typed confirmation
phrases, and the arm-before-fire rule with a 120 s expiry are all checked in
Python. A hand-crafted HTTP request gets the same refusals a button does.

## Files it writes

| File | What it is |
|---|---|
| `Flight_055.csv` | **The competition log.** Header row plus Annexure-2 columns, exactly. Received packets only. |
| `Flight_055_ground.csv` | Which radio delivered each packet, and how clean it was. |
| `Flight_055_events.log` | State changes, commands, gaps, link events, rejected rows. |

The competition log has **no extra columns**, ever. Provenance goes in the
sidecar so the submitted file stays spec-exact. Rows are written byte-for-byte
as received, never re-encoded from the parsed packet.

**The ground log is not the flight record.** It contains only what arrived over
RF, so it has holes wherever the link dropped. The onboard SD card is
authoritative. The dashboard says this on screen.

## Layout

```
groundstation/
  config.py        every operator tunable, loadable from JSON
  radio_config.py  the team 055 assignment, and the unresolved placeholders
  packet.py        the Annexure-2 codec
  build.py         a running station from a Config
  sources/
    base.py        TelemetrySource: raw lines in, nothing interpreted
    simulator.py   a simulated rocket through all 8 states, with fault injection
    replay.py      a recorded CSV played back
    serial_source.py  real radios over a UART
  core/
    aggregator.py  decode, merge two radios, deduplicate
    link_monitor.py  per-path and per-link health
    mission_state.py  mirrors FSW_STATE, never invents it
    history.py     bounded chart buffers
    logger.py      the three files above
    commands.py    the command table and ack tracking
    simulation.py  flight computer SIM mode (Section F)
    station.py     one poll(), one snapshot()
  web/
    server.py      stdlib HTTP, server sent events, command endpoints
    api.py         snapshot to JSON
    static/        the page
tests/             260 tests
```

## Radio configuration

Assignment values live in `groundstation/radio_config.py` and are **as printed**
on the official row. Do not recompute them.

```
LoRa    866.50 MHz main / 865.25 MHz backup, SF9, BW 125 kHz, CR 4/5
Sync    0xB0        (SX126x register: 0xB404)
XBee    Ch 19 (2445 MHz) main / Ch 12 (2410 MHz) backup
PAN ID  0x1030
```

The rules describe the sync word as `0x80 + Team ID`, which for team 055 gives
`0xB7`. The assignment row says `0xB0`, and the PAN ID independently agrees. Use
the printed values. **A radio programmed from the formula will hear nothing at
all while looking perfectly healthy.**

### Still unresolved

Two blocks in `radio_config.py` are placeholders marked `resolved: False`. The
dashboard prints them at startup so they cannot quietly pass for real settings.

- **Link 2 (CAN-7USAT)** has no frequency of its own. The team is assigned four
  channels and Link 1 uses all of them.
- **Link 3 (GCU)** radio is unspecified. Must avoid 433 MHz (ignition),
  865 to 868 MHz (telemetry), 915 MHz, the 2.4 GHz XBee channels and 446 MHz.

## Notes for the avionics team

- **Provisional commands.** Only the seven in the flight software overview are
  settled. The per-radio switches, channel changes, SIM commands and launch
  control are proposals, marked with an orange badge on screen and
  `provisional=True` in `commands.py`. Both ends must agree before flight.
- **`PRESSURE` is pascals** at 1 Pa resolution, not hPa.
- **CRC is optional and ours.** Annexure-2 defines none. If the flight software
  appends `CRC:<hex>` (CRC-16/CCITT-FALSE over everything before `;CRC:`) as the
  last `OPTIONAL_DATA` segment, set `require_crc` to `true` and every packet gets
  integrity-checked.
- **The E22 sync word may not be reachable.** Stock transparent firmware
  generally does not expose it. If that holds for these modules, meeting the
  mandated sync word needs the SX1262 driven directly.
- The module write path in `serial_source.py` requires `allow_write=True`
  because its register map has not been verified against hardware. Reading and
  comparing is safe and catches a mismatched ground radio.
