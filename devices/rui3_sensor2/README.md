# rui3_sensor2 — modular LoRaLarm RUI3 firmware

Second-generation RUI3 firmware for **RAK3172** (STM32WLE5) and **RAK4631-R** (nRF52840) with
WisBlock sensors RAK1901/1902/1903/1904/1906 and a switch input. It is wire-compatible with the
legacy `rui3_sensor` v33 — same LoRaWAN behaviour, Cayenne LPP channel map, AT commands and
downlinks — so the server and codecs need no change.

What changed is the structure: the 1,100-line `.ino` is split into modules with one job each, the
decision logic is pure and unit-tested on the host, and adding a sensor is one table row.

This README is self-contained: hardware, payload channels and downlinks are under
[Hardware and payload](#hardware-and-payload), the per-node settings under [Settings](#settings)
and [Provisioning with AT commands](#provisioning-with-at-commands).

## Getting started

1. **Pick the hardware** — cores, sensors and base boards are listed under
   [Hardware and payload](#hardware-and-payload). Mind the RAK1904 slot: `ACC_INT_PIN` in `config.h`
   must match the slot you actually use.
2. **Build and flash** — the FQBNs, region flags and libraries are in [Build](#build). Open
   `devices/rui3_sensor2` itself as the workspace folder, otherwise the board options are not picked up.
3. **Provision the node** — seven AT commands over USB serial or WisToolBox, listed under
   [Provisioning with AT commands](#provisioning-with-at-commands). Nothing works before them: an all-zero
   AppEUI or AppKey skips the join, `ATC+SENDINT=0` (the default) means the node never transmits at all,
   and on a RAK3172 the wrong `ATC+BATMODE` blinds the battery supervision.
4. **Watch the first boot.** The log must reach `OTAA credentials verified`, `Join started — retry every
   255 s`, `joined!`, `Link policy: ADR=on, TXP=0 (~16 dBm EIRP)` and a first heartbeat ending in
   `Transmission successful - ready for sleep`. Every other path — no gateway, no coverage, a stale session —
   is in the table under [Connection supervision](#connection-supervision).
5. **Confirm on the server.** Frames arrive every `SENDINT` seconds, the version byte on ch 7 reads `103`
   (this firmware line), and the battery voltage on ch 1 matches a multimeter. If ch 1 is off in LDO mode,
   the divider calibration is described in [Settings](#settings).

## Settings

The first five rows are what you set per node; everything below them is written by the firmware on
every boot or fixed in `config.h`.

| Setting | Value | Notes |
|---|---|---|
| `AT+NWM` | `1` (LoRaWAN) | the firmware never writes it, so a module left in P2P stays in P2P |
| `AT+DEVEUI`, `AT+APPEUI`, `AT+APPKEY` | per device | an all-zero AppEUI or AppKey skips the join |
| `ATC+SENDINT` | `300` s | `0` = no uplinks at all; the 60 s battery supervision keeps running |
| `ATC+BATMODE` | `0` or `1` | RAK3172 only — **set it to match the carrier**, the default `0` is wrong on an LDO board |
| `ATC+BATCRIT` | `2500` (RAK3172) / `2800` (RAK4631-R) | leave at the platform default unless you want a different cut-off |
| join mode / region / class | OTAA / EU868 / A | firmware, every boot |
| ADR / TXP | on / 0 (+16 dBm EIRP) | firmware, after join and before each uplink |
| join DR / attempts | DR3, 255 × 255 s (~18 h) | `JOIN_DR`, `JOIN_MAX_ATTEMPTS` in `config.h` |
| rejoin retry / link check | 1 h tick × 24 = daily | `config.h` |
| switch input | off | `SWITCH_ENABLED` in `config.h`, build-time |

`ATC+MININT` is stored but read by no code path (v33 compatibility). `ATC+STATUS?` prints everything
in this table except it, so that is the command to run when a node behaves differently than expected.

**Battery mode (RAK3172 only).** `ATC+BATMODE` declares how the cell is wired, and it is a setting you
must provision, not a default to leave alone: mode `0` is only correct when the cell feeds VDD
directly. The RAK4631-R ignores it and always reads the cell through the fixed `WB_A0` divider.

- `0` — cell on VDD, no regulator. The firmware measures VDDA through the internal Vrefint bandgap,
  and VDDA *is* the cell voltage (±0.1 V, plus the `BATT_CAL_GAIN` / `BATT_CAL_OFFSET` correction in
  `platform_stm32.cpp`).
- `1` — cell behind an LDO. VDDA is then the regulator output and says nothing about the cell, so the
  carrier must feed the cell through a high-impedance divider (≥ 10 MΩ total, 100 nF at the pin, ~0.4 µA
  at 4 V) to `BATT_SENSE_PIN` (`config.h`, default `WB_A0`), and `BATT_SENSE_DIVIDER` in
  `platform_stm32.cpp` must be calibrated against a multimeter: `new = current * multimeter_V / code_V`.

Two traps: an LDO board left in mode `0` reports the regulator output until the cell dies, and an
uncalibrated or unwired divider in mode `1` reads low, so the latch trips and TX stays suppressed (no
alarm uplink) until a calibrated build is flashed. The boot guard runs before the settings are loaded
and always measures mode `0`, so on an LDO board a dead cell is caught by the first heartbeat and the
runtime latch, not at boot.

**`ATC+BATCRIT` is per platform, not per mode** — 2500 mV on a RAK3172 in both modes. 2800 mV is
accepted by the command there but migrated back to 2500 at the next boot (it latched healthy 3 V cells
on the ±0.1 V Vrefint measurement); a value between 2501 and 4200 mV is kept if you want a higher
cut-off. On the RAK4631-R, 2800 mV is the minimum and the default and 2500 is rejected: the divider
reads true cell voltage, and 2.8 V is a deeply discharged LiPo.

## Provisioning with AT commands

Once per node, over USB serial or WisToolBox over BLE — the values are the ones in
[Settings](#settings):

```
AT+NWM=1                        # network mode: 1 = LoRaWAN (the module default)
AT+DEVEUI=AC1F09FFFE0A1B2C      # must match the device entry in the network server
AT+APPEUI=70B3D57ED0000000      # AppEUI / JoinEUI
AT+APPKEY=2B7E151628AED2A6ABF7158809CF4F3C
ATC+SENDINT=300                 # heartbeat interval in seconds, 0 = no uplinks at all
ATC+BATMODE=1                   # RAK3172 only: 0 = cell on VDD (default), 1 = cell behind an LDO.
                                #   Set it to match the carrier — the default is wrong on an LDO board.
#ATC+BATCRIT=2500               # optional, only to change the cut-off. Defaults are already correct:
                                #   2500 mV on RAK3172, 2800 mV on RAK4631-R (2500 is rejected there).
ATZ                             # reboot so the join runs with the new keys
```

**The prefix matters.** `AT+...` are the native RUI3 commands. The application's own commands
(`SENDINT`, `MININT`, `BATCRIT`, `BATMODE`, `STATUS`) go through `api.system.atMode.add()` and exist
only with the `ATC+` prefix — `AT+SENDINT=300` fails. They are registered after the boot guard and the
5 s window in `setup()`, so type them a few seconds after boot.

**Reboot with `ATZ`, not `AT+BOOT`.** The `setup()` comment ("5-second window to send AT+BOOT") is
inherited from RAK's template and is misleading: `AT+BOOT` puts the module into DFU boot mode and it
stays silent until power-cycled.

Verify after the reboot:

```
AT+VER            # rui3_sensor2-v103
ATC+STATUS?       # network mode, join state, region, DevEUI, AppEUI, send time, battery threshold and mode
ATC+SENDINT?
ATC+BATMODE?      # 0 = cell on VDD, 1 = cell behind an LDO — must match the carrier (RAK3172)
ATC+BATCRIT?      # 2500 on RAK3172, 2800 on RAK4631-R
```

A cold boot logs `OTAA credentials verified`, then the join (`Join started — retry every 255 s, up to
255 attempts`), and after the join `Link policy: ADR=on, TXP=0 (~16 dBm EIRP)` plus
`Send interval found 300000`. `OTAA credentials missing` means an all-zero AppEUI or AppKey and no join
will happen; a restored session logs `Already joined (cached session) — skipping join setup`.

`AT+CFM` / `AT+RETY` need no setting: uplinks are unconfirmed, and the daily link check sends its own
confirmed frame (`LINK_CHECK_RETRIES`).

The keys live in the module's own flash; erasing it (BSP switch, full-chip flash, the RAK4631 → RAK4631-R
conversion) takes all four settings with it, so re-enter them afterwards.

## Hardware and payload

| Module | Function | Notes |
|---|---|---|
| RAK3172 | STM32WLE5 core | battery mode set with `ATC+BATMODE` |
| RAK4631-R | nRF52840 core | always reads the cell through the `WB_A0` divider |
| RAK1901 | temperature, humidity (SHTC3) | any I²C slot |
| RAK1902 | pressure (LPS35HW) | any I²C slot |
| RAK1903 | light (OPT3001) | any I²C slot |
| RAK1904 | accelerometer / motion (LIS3DH) | **Slot D**: INT1 routes to `WB_IO5`, and `ACC_INT_PIN` in `config.h` must match the slot you use |
| RAK1906 | temperature, humidity, pressure, gas (BME680) | any I²C slot; its readings replace RAK1901/1902 on the same channels |
| RAK19003 / RAK19007 | base board | switch input on `WB_IO1`, `WB_A0` divider fitted |

Sensors are detected over I²C at boot, so only fitted sensors report. The switch input uses the
internal pull-up (~75 µA while closed); an external 1 MΩ pull-up avoids that draw.

### Payload channels (Cayenne LPP)

| Ch | Type | Content |
|---|---|---|
| 1 | Voltage | battery voltage |
| 2 | Temperature | RAK1901 or RAK1906 |
| 3 | Relative humidity | RAK1901 or RAK1906 |
| 4 | Barometric pressure | RAK1902 or RAK1906 |
| 5 | Luminosity | RAK1903 |
| 6 | Accelerometer | X/Y/Z in g, RAK1904 |
| 7 | Digital input | firmware version byte (103) |
| 8–10 | Digital input | ACC threshold, duration, ODR index |
| 11 | Digital output | switch state (1 = HIGH) |
| 12 | Digital output | motion alert (1) |
| 13 | Digital input | low-battery latch (1 = latched) |
| 14 | VOC index | RAK1906 gas resistance in kΩ |

A heartbeat carries ch 1, 7–10 and 13, ch 11 when the switch input is enabled, and the channels of
every fitted sensor. A motion alert carries ch 12, 6, 2/3, 1 and 13; a switch event carries ch 11, 1
and 13. Channels are appended most-important-first and the tail is trimmed at a low data rate — see
[Payload budget](#payload-budget-dr-dependent-frame-limit).

### Downlinks

Three ASCII digits on one port, e.g. `"016"`. Applied at the next heartbeat and saved to flash;
anything else is logged and ignored.

| fPort | Parameter | Range |
|---|---|---|
| 5 | ACC interrupt threshold | 1–127 |
| 6 | ACC ODR frequency index | 1–7 |
| 7 | ACC interrupt duration | 0–127 |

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

## Payload budget (DR-dependent frame limit)

The LoRaWAN limit an uplink must obey is the *current data rate's* FRMPayload budget (EU868:
43 usable bytes at DR0–DR2, 107 at DR3–DR5 — see `payload_budget.h`, which refuses to compile
for any other region). The wire budget, not the code, decides what fits: a fully populated
board (RAK1906 + RAK1903 + RAK1904 + switch + deferred motion in the same heartbeat) builds a
**52-byte** frame, which is over the 43-byte budget at DR0–DR2.

Every frame (heartbeat, motion alert, switch event) works the same way:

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

Radio settings are fixed after every join: +16 dBm (TXP 0) with ADR on, which leaves the DR to the
network — the join itself starts at DR3 (`POST_JOIN_*` in `config.h`;
`lorawan_enforce_link_policy()` restores ADR and TXP before each uplink if anything changed them).
Two jobs run on one periodic tick (`RAK_TIMER_4`, `REJOIN_CHECK_INTERVAL_MS`; production 1 h, test 1 min):

```mermaid
flowchart TD
    B[Boot] --> G[battery boot guard] --> S["lorawan_setup:<br/>OTAA, EU868, class A,<br/>credentials check, start tick"]
    S --> J{Stack joined?}
    J -- no --> I["Initial join series<br/>TXP 0, ADR on, DR3<br/>255 attempts x 255 s, ~18 h"]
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
