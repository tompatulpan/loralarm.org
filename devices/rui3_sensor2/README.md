# rui3_sensor2 — modular LoRaLarm RUI3 firmware

Second-generation RUI3 firmware for **RAK3172** (STM32WLE5) and **RAK4631-R** (nRF52840) with
WisBlock sensors RAK1901/1902/1903/1904/1906 and a switch input. It is a **drop-in replacement for
[`../rui3_sensor`](../rui3_sensor)** (v33): same LoRaWAN behaviour, same Cayenne LPP channel map, same
AT commands, same downlinks, so the server and codecs need no change. The old firmware stays as the
reference until this one has run in the field.

What changed is the structure: the 1,100-line `.ino` is split into modules with one job each, the
decision logic is pure and unit-tested on the host, and adding a sensor is one table row.

For the payload channel table, hardware list, battery-sensing modes and power notes see the
[`rui3_sensor` README](../rui3_sensor/README.md); everything there still applies. What you have to
provision on a new node is listed under [Provisioning with AT commands](#provisioning-with-at-commands).

## Getting started

1. **Pick the hardware.** A RAK3172 (STM32WLE5) or RAK4631-R (nRF52840) core module and the WisBlock sensors
   you want to report (RAK1901, RAK1902, RAK1903, RAK1904, RAK1906), on a RAK19003 or RAK19007 base board with
   an optional switch on `WB_IO1`. The RAK1904 belongs in **Slot D**, and `ACC_INT_PIN` in `config.h` must
   match the slot you actually use.
2. **Build and flash** — the FQBNs, region flags and libraries are in [Build](#build). Open
   `devices/rui3_sensor2` itself as the workspace folder, otherwise the board options are not picked up.
3. **Provision the node** — six AT commands over USB serial or WisToolBox, listed under
   [Provisioning with AT commands](#provisioning-with-at-commands). Nothing works before them: an all-zero
   AppEUI or AppKey skips the join, and `ATC+SENDINT=0` (the default) means the node never transmits at all.
4. **Watch the first boot.** The log must reach `OTAA credentials verified`, `Join started — retry every
   255 s`, `joined!`, `Link policy: ADR=on, TXP=0 (~16 dBm EIRP)` and a first heartbeat ending in
   `Transmission successful - ready for sleep`. Every other path — no gateway, no coverage, a stale session —
   is in the table under [Connection supervision](#connection-supervision).
5. **Confirm on the server.** Frames arrive every `SENDINT` seconds, the version byte on ch 7 reads `102`
   (this firmware line), and the battery voltage on ch 1 matches a multimeter. If ch 1 is off, the divider
   calibration is described in [Build](#build).

## Provisioning with AT commands

Join mode (OTAA), region (EU868), Class A and the link policy (ADR on, TXP 0) are written by the
firmware on every boot, and `lorawan_enforce_link_policy()` restores them before each uplink if
anything changed them, so none of that is worth provisioning. What you do have to set, once per node,
over USB serial or with WisToolBox over BLE:

```
AT+NWM=1                        # network mode: 1 = LoRaWAN (the module default)
AT+DEVEUI=AC1F09FFFE0A1B2C      # must match the device entry in the network server
AT+APPEUI=70B3D57ED0000000      # AppEUI / JoinEUI
AT+APPKEY=2B7E151628AED2A6ABF7158809CF4F3C
ATC+SENDINT=300                 # heartbeat interval in seconds, 0 = no uplinks at all
ATZ                             # reboot so the join runs with the new keys
```

| Command | Why it is needed |
|---|---|
| `AT+NWM=1` | `lorawan_setup()` takes the join path only when the network mode is 1; in P2P it registers the P2P callbacks and the node sends P2P frames instead. The firmware never sets it, so a module that was switched to P2P stays there |
| `AT+DEVEUI` | RUI3 derives a default from the MCU's unique ID; set it explicitly so the node matches its server entry |
| `AT+APPEUI`, `AT+APPKEY` | `otaa_credentials_ok()` skips the join while either is all-zero (`ERROR: AppEUI is all-zeros — not provisioned!`) |
| `ATC+SENDINT` | Default `0` disables telemetry: `heartbeat_run()` returns before the sensors are woken, so a frame is never built. The 60 s battery supervision keeps running |

**The prefix matters.** `AT+...` are the native RUI3 commands. The application's own commands
(`SENDINT`, `MININT`, `BATCRIT`, `BATMODE`, `STATUS`) go through `api.system.atMode.add()` and exist
only with the `ATC+` prefix — `AT+SENDINT=300` fails. They are registered after the boot guard and the
5 s window in `setup()`, so type them a few seconds after boot.

**Reboot with `ATZ`, not `AT+BOOT`.** The `setup()` comment ("5-second window to send AT+BOOT") is
inherited from RAK's template and is misleading: `AT+BOOT` puts the module into DFU boot mode and it
stays silent until power-cycled.

Verify after the reboot:

```
AT+VER            # rui3_sensor2-v102
ATC+STATUS?       # network mode, join state, region, DevEUI, AppEUI, send time, battery threshold and mode
ATC+SENDINT?
ATC+BATCRIT?
```

A cold boot logs `OTAA credentials verified`, then the join (`Join started — retry every 255 s, up to
255 attempts`), and after the join `Link policy: ADR=on, TXP=0 (~16 dBm EIRP)` plus
`Send interval found 300000`. `OTAA credentials missing` means an all-zero AppEUI or AppKey and no join
will happen; a restored session logs `Already joined (cached session) — skipping join setup`.

Not needed, or already correct by default:

- `ATC+BATCRIT` — the platform defaults are the recommended values (2800 mV on RAK4631-R, true VBAT via
  `WB_A0`; 2500 mV on RAK3172). See the battery notes under Build.
- `ATC+BATMODE` — RAK3172 LDO boards only; ignored on RAK4631-R, which always reads its fixed divider.
- `ATC+MININT` — accepted and stored, but no code path reads it (kept for v33 compatibility).
- `AT+CFM` / `AT+RETY` — unconfirmed uplinks are what the firmware expects; the daily link check sends
  its own confirmed frame (`LINK_CHECK_RETRIES`).
- `AT+NJM`, `AT+BAND`, `AT+CLASS` — overwritten on every boot. `AT+ADR`, `AT+TXP`, `AT+DR` — reverted
  before the next uplink.

The keys live in the module's own flash; erasing it (BSP switch, full-chip flash, the RAK4631 → RAK4631-R
conversion) takes all four settings with it, so re-enter them afterwards.

## Module map

| File | Responsibility |
|---|---|
| `rui3_sensor2.ino` | `setup()` sequencing and `loop()` — nothing else |
| `config.h` | Compile-time settings: logging, pins, join/battery policy, timing, LPP channel map, `FW_VERSION_BYTE` |
| `state.h` / `state.cpp` | All cross-module runtime state in one place, with which context may touch it |
| `sensors.h` / `sensors.cpp` | **Sensor registry** — one table drives init, wake-up, read, shutdown, alert reads and conflicts |
| `RAK1901…1906_*.cpp` | Sensor drivers (unchanged apart from the registry hooks) |
| `battery.h` / `battery.cpp` | Boot guard, confirmed-critical check, shutdown latch, per-tick supervision |
| `uplink.h` / `uplink.cpp` | Heartbeat (`sensor_handler`), packet send, send timer, per-frame payload budget |
| `lorawan.h` / `lorawan.cpp` | Join policy, callbacks, downlink handling, P2P callbacks |
| `custom_at.cpp` | Flash settings and the custom AT commands (`SENDINT`, `MININT`, `BATCRIT`, `BATMODE`, `STATUS`) |
| `switch_gpio.cpp` | Debounced switch input |
| `platform*.{h,cpp}` | MCU differences (battery ADC, BLE, power rail) — no `#ifdef` for the MCU elsewhere |
| `battery_policy.h`, `send_policy.h`, `downlink_parse.h`, `payload_budget.h` | **Pure** decision rules, no Arduino includes, host-tested |

### Adding a sensor
1. Write `init_x / read_x / startup_x / shutdown_x` in its own `.cpp` and declare them in `sensors.h`.
2. Add a `SensorId` and one row in the table in `sensors.cpp`. Set `suppressed_by` if it writes the
   same LPP channels as another sensor (as the RAK1906 does for RAK1901/1902) and `read_alert` if it
   can give a quick temperature/humidity reading for a motion frame (otherwise `nullptr`).
3. Add its I2C address to `i2c_known[]` (diagnostics) and, if it has a new measurement, a channel in `config.h`.

No change is needed in `sensor_handler`, `setup()` or the alert path.

## Behaviour notes (differences from v33)

- **Version byte is 102** (`FW_VERSION_BYTE`), so a node on this line is distinguishable on ch 7.
- **Downlink range check fixed.** v33 computed the 3-digit value in a `uint8_t`, so `300` wrapped to
  `44` and was accepted on port 5. It is now validated as a real number and rejected.
- Motion alerts carry live X/Y/Z and temp/humidity: from the RAK1901 if present, otherwise from the
  RAK1906 via a quick heater-off reading (`read_rak1906_fast`, ch 2/3 only — no pressure or gas, to
  keep the alert fast). v33 only did this for the RAK1901. `heartbeat_busy` still defers an alert
  that fires mid-heartbeat.
- Everything else — join/ADR/TXP handling, battery latch and hysteresis, boot guard, caching of the
  session, BLE re-arm on nRF52 — is a straight port.

## Payload budget (DR-dependent frame limit)

The LoRaWAN limit an uplink must obey is the *current data rate's* FRMPayload budget (EU868:
43 usable bytes at DR0–DR2, 107 at DR3–DR5 — see `payload_budget.h`, which refuses to compile
for any other region). The wire budget, not the code, decides what fits: a fully populated
board (RAK1906 + RAK1903 + RAK1904 + switch + deferred motion in the same heartbeat) builds a
**52-byte** frame, which v33 could only have dropped at DR0–DR2 — and at the shipped fixed
DR3 it always fits, which made the gap invisible.

Every frame (heartbeat, motion alert, switch event) now works the same way:

1. `reset()` then `uplink_arm_frame_budget()`: `WisCayenne::setMaxSize()` shrinks the usable
   buffer to the FRMPayload budget of the DR the frame will use (the full 255-byte buffer in P2P).
2. Channels are appended **most-important-first**: supply/battery/config block (ch 1, 7–10, 13),
   motion (ch 12), switch (ch 11), then the sensors in `read_order` (acc ch 6, temp/humidity
   ch 2/3, pressure ch 4, light ch 5, VOC ch 14 last).
3. Cayenne-level overflow is a *skip*, not a frame drop: at a low DR the telemetry tail
   (pressure/light/gas) is left out and the heartbeat logged
   (`Payload trimmed to N bytes`); every channel the alarm rules read still goes out.
4. Before arming, the configured link policy (DR) is re-applied, so the budget matches the DR
   the stack will actually use. There is deliberately no second size check in `send_packet()`:
   flash headroom on the RAK3172 is only a few hundred bytes, and the stack already rejects an
   oversized frame (logged as `Enqueue returned false`).

`tests/host/test_payload_budget.cpp` locks the whole accounting: the EU868 table, the
52-byte worst case, the DR0 build (40 bytes, all alarm-relevant channels kept) and the event
frames. The wire format of a DR3 frame is unchanged — the server and codecs need no change.

## Connection supervision

Radio settings are fixed after every join: +16 dBm (TXP 0), ADR off, DR3 (`POST_JOIN_*` in `config.h`;
`lorawan_enforce_link_policy()` restores them before each uplink if anything changed them). Two jobs run
on one periodic tick (`RAK_TIMER_4`, `REJOIN_CHECK_INTERVAL_MS`; production 1 h, test 1 min):

```mermaid
flowchart TD
    B[Boot] --> G[battery boot guard] --> S["lorawan_setup:<br/>OTAA, EU868, class A,<br/>credentials check, start tick"]
    S --> J{Stack joined?}
    J -- no --> I["Initial join series<br/>TXP 0, ADR off, DR3<br/>255 attempts x 255 s, ~18 h"]
    J -- yes --> OK
    I -- JOINED --> OK["JOINED: link policy applied,<br/>heartbeat timer + first uplink"]
    I -- gives up --> UJ

    OK --> T1{{"tick, joined"}}
    T1 --> C1{"LINK_CHECK_TICKS<br/>reached? (prod 24 = daily)"}
    C1 -- no --> OK
    C1 -- yes --> C2["next uplink is CONFIRMED<br/>LINK_CHECK_RETRIES = 3"]
    C2 --> C3{"send callback status"}
    C3 -- "0: network answered" --> OK
    C3 -- "non-zero: no answer" --> F["rejoin_requested"]
    F --> L{"low-battery<br/>latch?"}
    L -- yes --> OK
    L -- no --> FJ["loop(): fresh join, long series<br/>255 attempts"]
    FJ -- JOINED --> OK
    FJ -- fails --> UJ

    UJ["Not joined: heartbeats skipped,<br/>motion alerts dropped"] --> T2{{"tick, not joined"}}
    T2 --> U1{"REJOIN_RETRY_TICKS<br/>reached? (prod 24 = daily)"}
    U1 -- no --> UJ
    U1 -- yes --> U2{"low-battery latch?"}
    U2 -- yes --> UJ
    U2 -- no --> U3["short join series<br/>5 attempts x 255 s, ~21 min"]
    U3 -- JOINED --> OK
    U3 -- fails --> UJ
```

| Scenario | What happens |
|---|---|
| Normal start, in range | Joins, applies the link policy, sends a first heartbeat immediately, then every `SENDINT`. |
| Battery swap, out of range | Starts unjoined, retries every 255 s for ~18 h, then once a day (5 attempts). Joins on the next attempt after it is back in range. |
| Gateway down for hours, node joined | The node keeps sending; at the next link check the confirmed uplink gets no answer, so it forces a fresh join (255 attempts) and recovers when the gateway returns. |
| Device deleted/reset in the network server | Same as above: the link check fails, the node rejoins and succeeds once the device exists again with the same keys. |
| Session valid, network fine | The check logs `Link check OK` and nothing else changes. |
| Low battery latched | No join, rejoin or link-check traffic until the supply recovers (same rule as the heartbeat). |

`config.h` is set to the production values: a 1 h tick with `REJOIN_RETRY_TICKS` and `LINK_CHECK_TICKS` = 24.
For bench tests use a 1 min tick and 10 ticks (see the comments there). Each join series writes 2 KB of
flash, so never deploy the test values.

## Build

Arduino CLI / IDE with the RUI3 BSP (tested with `rak_rui` 4.3.0):

```
arduino-cli compile --fqbn <fqbn> devices/rui3_sensor2
```

| Board | FQBN |
|---|---|
| RAK3172 | `sketch.yaml` (arduino-cli) or `.vscode/arduino.json` (VS Code Arduino extension): EU868 only, AT + LoRaWAN |
| RAK4631-R | `rak_rui:nrf52:WisCoreRAK4631Board:debug=l0,supportEU868=1` (other regions `=2` to save flash) |

Libraries: CayenneLPP, RAKwireless RAK1901 SHTC3, LPS35HW, ClosedCube OPT3001, Adafruit LIS3DH,
Adafruit BME680 (+ BusIO, Unified Sensor).

Verify `ACC_INT_PIN` matches your base board slot.

**Battery sensing.** RAK4631 always measures the cell through the `WB_A0` divider.
RAK3172 ships in two layouts, selected per device with `ATC+BATMODE`:

- `ATC+BATMODE=0` (default): cell feeds VDD directly — VDDA via the internal Vrefint reference.
- `ATC+BATMODE=1`: cell behind an LDO — wire a high-impedance divider (>= 10 MOhm total,
  100 nF at the pin) from the cell to `BATT_SENSE_PIN` (`config.h`, default `WB_A0`, set to
  match the carrier wiring) and calibrate `BATT_SENSE_DIVIDER` (`platform_stm32.cpp`) against
  a multimeter: `new = current * multimeter_V / code_V`. The ratio is compile-time, so an
  uncalibrated build reads low: the low-battery latch trips and TX is suppressed (no alarm
  uplink) until you flash a calibrated build. An unwired or shorted pin latches too. The boot
  guard always measures Mode 0, so a dead cell on an LDO board is only caught by the first
  heartbeat. Never run a battery-powered LDO board on Mode 0: it would report the regulator
  output until the cell dies.

**Only enable the region you use.** With every LoRaWAN region compiled in (the BSP default), the
RAK3172 image overflows flash by about 19 KB (`region 'ROM' overflowed`). Both `sketch.yaml` and
`.vscode/arduino.json` switch the other regions off (`=2`; in BSP 4.3.0 `=1` is on, `=2` is off).
Neither file is read if the IDE ignores it: `sketch.yaml` is used by `arduino-cli` only, and the VS Code
extension reads `.vscode/arduino.json` from the **opened workspace folder**, so open
`devices/rui3_sensor2` itself (not the repo root) or set the options in the board configuration.

## Host tests

The battery, heartbeat-content, downlink and payload-budget rules need no hardware:

```
make -C devices/rui3_sensor2/tests/host
```

Sensor drivers, the radio and the sleep behaviour can only be verified on a device — flash-test
after any change to them.
