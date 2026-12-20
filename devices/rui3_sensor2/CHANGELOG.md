# Changelog

## [Unreleased]

### Documentation — nRF52840 sleep-current notes corrected, no code change

`platform.h` and `platform_nrf52.cpp` blamed an "enabled-idle SAADC, ~50 uA,
unavoidable" for the RAK4631-R sleep current. That is not true on RUI3 BSP 4.3.0:
`analogRead()` -> `udrv_adc_read()` -> `uhal_adc_read()` calls
`nrf_drv_saadc_uninit()` (-> `nrf_saadc_disable()`) after **every** conversion, and
`api.system.bat.get()` takes the same path, so the SAADC is off during sleep and
there is no floor to clear. `platform_pre_sleep()` stays a no-op for the right
reason now.

- Also corrected: the comment claiming `platform_pre_sleep()` is "a no-op on both
  MCUs" (wrong since v101 — the STM32 implementation clears ADC ADEN), and the
  stale `~425 uA` / `~45 uA` / `~35 uA` / `~25 uA` figures, which were not
  consistently measured and disagreed with each other.
- What replaced them is the mechanism and a procedure: advertising runs at
  `APP_ADV_INTERVAL` = 100 ms and is the expensive state; an idle SoftDevice is a
  few uA and can never be switched off (`uhal_stop_ble()` only stops advertising),
  which is the structural difference to a non-Bluetooth Arduino sketch on the same
  board. Measure joined, > 60 s after boot and after the last uplink, with a scope
  or PPK2 — advertising shows as periodic spikes, not a flat offset; the 255 s
  rejoin retry of an unjoined node inflates the average.
- The GPIOTE suspicion is settled in the same comment block: RUI3's GPIO suspend
  reconfigures no pin in this BSP (`nrf_gpio_cfg_default()` is commented out), so
  the RAK1904 interrupt pin needs no parking on nRF52840, unlike STM32WLE5 where
  `INPUT_PULLDOWN` parking is required.

## [v103] — Heartbeats follow `ATC+SENDINT` on RAK4631-R

A RAK4631-R provisioned with `ATC+SENDINT=300` sent a heartbeat every 60 s instead of every 300 s.
`ATC+SENDINT?` answered `300` and the boot log printed `Send timer started: 300000 ms`, so the
stored setting looked right; only the cadence was wrong — 1440 uplinks a day instead of 288.

The cause is in the RUI3 nRF52840 timer layer, not in provisioning. `app_timer_start()` returns
`NRF_SUCCESS` without touching the period while the timer is active, and a periodic timer stays
active between expiries, so `api.system.timer.start()` on a running periodic timer is a silent
no-op that still reports success. `uplink_timer_setup()` always arms `RAK_TIMER_0` with
`BATTERY_CHECK_INTERVAL_MS` (60 s), because the OTAA join started in `lorawan_setup()` has not
completed yet, and `uplink_start_after_join()` then asked for the configured interval without
stopping the timer first.

- `uplink_start_after_join()` stops `RAK_TIMER_0` before starting it with
  `custom_parameters.send_interval`. Both join paths (live join, restored session at boot) run
  through it, and `rejoin_tick` never touches `RAK_TIMER_0`, so the interval is also correct after
  a reboot and after a rejoin.
- RAK3172 was never affected: the STM32 timer layer's `UTIL_TIMER_SetPeriod()` stops and restarts
  the timer, so the new period applied there. `ATC+SENDINT` itself already did stop + start
  (`custom_at.cpp`), which is why re-issuing it on a running node fixed the cadence until the next
  boot.
- No frame-format change, no change to `ATC+SENDINT` semantics, and the 60 s protection cadence
  while unjoined or with `SENDINT=0` is untouched.
- Version byte 102 → 103 (`FW_VERSION_BYTE` / `FW_VERSION_STR`).

## [v102] — Frames obey the DR-dependent payload budget

The payload code only guarded the 255-byte Cayenne buffer; whether a frame fit the radio was
left to the fixed-DR3 link policy. A fully populated board (RAK1906 + RAK1903 + RAK1904 +
switch, deferred motion) builds a **52-byte** heartbeat — above the 43 usable FRMPayload
bytes at DR0-DR2 (51 MACPayload − FHDR 7 − FPort 1), where the stack silently drops it. v33
with ADR on could legitimately land on those DRs; this firmware is protected structurally
instead of by luck.

- New pure `payload_budget.h` (host-tested in `tests/host/test_payload_budget.cpp`): the
  EU868 MaxMACPayload table (DR0–2: 51, DR3–5: 115, DR6: 242, DR7: 250) with a
  `static_assert` that refuses to build for any region other than EU868.
- `WisCayenne::setMaxSize()` (shrink-only, never above the allocated buffer) plus
  `uplink_arm_frame_budget()`: every frame — heartbeat, motion alert, switch event —
  starts with `reset()` and the budget of the DR it will actually use (full buffer in P2P).
- Heartbeat is assembled most-important-first: supply/battery/config block (ch 1, 7–10, 13),
  motion (ch 12), switch (ch 11), then sensors in the new `read_order` (acc, temp/humidity,
  pressure, light, VOC last). At a low DR the Cayenne layer skips the tail — the frame goes
  out with telemetry dropped (logged), never losing battery/config/motion/switch/acc/temp,
  i.e. every channel the alarm rules read.
- The configured link policy is re-applied before the budget is armed, so the budget matches
  the DR the stack will use. No extra size check in `send_packet()`: the RAK3172 build has only
  a few hundred bytes of flash headroom, and the stack already rejects an oversized frame.
- Wire format unchanged at DR3 — the shipped link policy (ADR off, fixed DR3) is untouched,
  and the server, codecs and codecs' fixtures need no change; only the channel *order* in
  the heartbeat differs, which the channel-keyed codecs ignore.
- Version byte 102 (`FW_VERSION_BYTE` / `FW_VERSION_STR`), bumped with this release so the
  section heading and the value a node reports on ch 7 and over `AT+VER` agree.

## [v101] — RAK3172 battery sensing mode (ATC+BATMODE)

RAK3172 ships in two supply layouts: the cell feeds VDD directly (no regulator), or the cell
sits behind an LDO on the carrier board. The old Vrefint/VDDA sensing can only measure the
first — behind an LDO it reports the regulator output and low-battery supervision silently
stops working (the boot guard and latch can never trip until the cell collapses).

- New flash-backed `ATC+BATMODE` (RAK3172 only): `0` = Mode A (default) — VDDA via the internal
  Vrefint reference, for cells on VDD. `1` = Mode B — external high-impedance divider
  (>= 10 MOhm total, 100 nF at the pin; ~0.4 uA at 4 V) from the cell to `BATT_SENSE_PIN`
  (`config.h`, default `WB_A0`, set to match carrier wiring), with the ADC scale taken from
  Vrefint so LDO tolerance cancels. Calibrate the ratio as `BATT_SENSE_DIVIDER` in
  `platform_stm32.cpp`: `new = current * multimeter_V / code_V`. `BATT_SENSE_DIVIDER` is
  compile-time, not per device. Uncalibrated it reads low, so the latch trips and TX is
  suppressed (no alarm uplink) until a calibrated build is flashed. A pin with no valid sample
  (unwired, shorted, saturated) reports a 0.6 V fault value so it latches too instead of
  disabling supervision. Ignored on RAK4631, which always reads its fixed `WB_A0` divider.
- The new flash field sits in the parameter struct's always-zero padding, so existing devices
  keep their stored settings and start in Mode A. `ATC+STATUS` reports the mode.
- `battery_boot_guard()` still runs before settings load and measures the default mode: on LDO
  devices the boot guard sees the regulated VDDA (passes); the runtime latch in `loop()` then
  supervises the cell with the saved mode. No change for direct-battery devices. Known
  limitation: a dead cell behind an LDO still passes the boot guard, so startup and the cached
  join TX run before the first heartbeat can latch (flash must not be read at low voltage to
  learn the mode earlier).
- RAK3172 sleep current is unchanged: the Mode B GPIO read leaves ADC ADEN set, which
  `platform_pre_sleep()` already clears with `ADC_CR_ADDIS` before Stop 2 entry.
- Version byte 101 (`FW_VERSION_BYTE` / `FW_VERSION_STR`); payload unchanged.
- Sleep current with no RAK1904 fitted: the unused `ACC_INT_PIN` (and `SW_INT_PIN` while the
  switch is disabled) were floating inputs, which on the STM32WLE5 drew ~350 uA bursts at ~2 Hz
  (bench: ~50 uA average vs ~25 uA with the module present). `platform_init()` now parks both
  with `INPUT_PULLDOWN`, and `init_rak1904()` re-parks `ACC_INT_PIN` when no sensor answers.
  With a RAK1904 present nothing changes.

## [v100] — Modular rewrite (wire-compatible with rui3_sensor v33)

New firmware line, `devices/rui3_sensor2`, ported from `rui3_sensor` v33. No payload, AT-command,
downlink or server change; see README.md for the module map.

- `.ino` reduced to `setup()` / `loop()`; logic moved to `battery`, `uplink`, `lorawan`, `sensors`
  and `state` modules.
- Sensor registry (`sensors.cpp`): one table replaces five hand-written `has_rakXXXX` blocks in
  init, wake-up, read and shutdown. The RAK1906-supersedes-RAK1901/1902 rule is the `suppressed_by`
  field, used by both the heartbeat and the motion alert, so the two can no longer disagree.
- All shared globals declared in `state.h` with the contexts that may touch them; unused
  `rx_data_*` and dead commented-out code removed.
- Pure decision rules extracted to `battery_policy.h`, `send_policy.h`, `downlink_parse.h` with
  host tests (`tests/host`, 51 checks).
- Fix: downlink values above 255 wrapped in a `uint8_t` (`300` -> `44`) and were accepted on
  port 5; they are now rejected as out of range.
- Link policy after join is now configurable (`POST_JOIN_ADR/TXP/DR` in `config.h`) and defaults to
  **fixed full power, ADR off, DR pinned to JOIN_DR (DR3)** instead of 12 dBm + ADR: the node may be
  moved closer to or further from the gateway and must still reach it. Applied the same way after a
  fresh join and after a restored cached session (previously the cached path only did it when
  `SENDINT` != 0 and always switched ADR on). Trade-offs are documented at the defines; set
  `POST_JOIN_ADR 1` / `POST_JOIN_TXP 2` for the old behaviour. `lorawan_enforce_link_policy()` runs
  before every LoRaWAN uplink; if ADR/TXP/DR have drifted from the policy (e.g. a LinkADRReq
  from the network) it logs `Link drift: ...` and restores them. Each uplink logs its DR/TXP/ADR.
- Fixed the join comment: 255 attempts x 255 s is ~18 h, not ~35 h (`JOIN_MAX_ATTEMPTS`).
- Rejoin retry: the stack gives up after the initial ~18 h join series, which left a node that was
  offline longer (gateway down, moved) unjoined until a reboot. A periodic tick (`RAK_TIMER_4`,
  `REJOIN_CHECK_INTERVAL_MS`) now starts a new short series (`REJOIN_RETRY_ATTEMPTS` = 5, ~21 min)
  after every `REJOIN_RETRY_TICKS` ticks of being unjoined, at max power and DR3, until a join
  succeeds. Production values are 1 h x 24 (daily), which are the current settings; the bench test
  values (1 min x 10) are in the `config.h` comments. It does nothing while joined and is skipped
  while the low-battery latch is active. Verified on a node: out of range, retry at 10 min, rejoin.
- Link check: "joined" only means the node holds a session, so a node whose device was deleted
  or reset in the network server kept sending into the void and never rejoined. Every
  `LINK_CHECK_TICKS` ticks (production: 24 x 1 h = daily, the current setting)
  the next uplink is sent **confirmed** with `LINK_CHECK_RETRIES` = 3 retries. The stack calls the
  send callback only after its retries: status 0 = the network answered (`Link check OK`), anything
  else = no answer, `Link check FAILED (status n)`, and `loop()` forces a fresh join with the long
  series (255 attempts). Skipped while the low-battery latch is active; if `SENDINT` is 0 the
  check waits for the next uplink. Verified on hardware (Stage A bench, 2026-11-16, `tests/bench`):
  a confirmed uplink with no answer reports status 4 (+EVT:SEND_CONFIRMED_FAILED(4)), the forced
  rejoin runs while the stack still reports joined, and the node recovered ~3 min after the
  gateway returned (incl. gateway boot). The serial log also prints the stack's own
  `+EVT:SEND_CONFIRMED_OK/FAILED(n)`.
- Stage B bench (2026-11-16, `tests/bench`, production values, RAK3172 EVB): the RUI3 session
  cache does **not** survive a reset on this BSP. Every reboot reads `njs=0`, `join()` returns
  false ("restore in progress or stack busy"), and the stack silently re-joins over the air
  seconds later (fCnt reset observed 3 -> 0 via MQTT; B1.5). With no coverage it prints
  `join fail! Next retry in 255 s (auto-rejoin active)` — the stack retries on its own every
  255 s, heartbeats skip (`Not joined, skip sending`), and the node rejoins within one
  interval after coverage returns (recovery incl. gateway boot <= ~6 min; B2). So plan
  outcome "U (boots unjoined)" for both soft reset and power cycle; a cached-session boot
  (outcome C) has never been observed on this board. Bench harness notes: Rui3's
  background join, the MQTT probe (ChirpStack v3 REST is gone) and the third boot outcome
  are all driven/validated by `tests/bench/bench.py` (see its README).
- Review fixes (code review of the first version):
  - `sensor_handler()` is now a thin wrapper that owns `heartbeat_busy` for the whole run and drops a
    second call that arrives mid-run (timer, `loop()` after a battery recovery, join callback).
    `battery_loop_check()` also waits instead of calling it while busy.
  - `handle_gpio()` (switch) now defers while a heartbeat is running and carries battery voltage
    and the latch flag like a motion alert (`append_supply_state()`), so a latched node never sends
    a healthy-looking switch frame.
  - `send_acc_alert()` also waits until `setup_complete`: its ISR is attached in `init_rak1904()`
    before the RAK1906 init, so an early motion event could touch I2C mid-init.
  - `ATC+SENDINT` / `ATC+MININT` reject values above 2,147,483 s (`INTERVAL_MAX_S`); larger ones
    wrapped the ms multiply (4294968 s -> 704 ms, a sub-second uplink loop with a flash write each).
  - `AT+STATUS` no longer indexes `regions_list` out of range; log text in `setup_rak1904()` said
    port 6 where the duration is port 7; compile-time check that the tick counts fit a `uint8_t`.
  - Docs/comments: the stale nRF52 SAADC text in `platform.h` / `platform_nrf52.cpp`, the motion
    comments (a failed immediate send is lost, not retried by the heartbeat) and the LORA-context
    exception in `lorawan.cpp`.
  - Switch input: `gpioInterruptEnabled` was never set anywhere, so the switch never ran. It now
    follows the new `SWITCH_ENABLED` define in `config.h` (default 0 = off, same behaviour as
    before; set 1 to enable, not yet tested on hardware).
  - Not changed: `MININT` is stored but never read (v33 compatibility).
- `version_byte` = 100 (new line; v33 stays the last of the old one).
- Motion alerts also carry temp/humidity on RAK1906 nodes (found on a real node: the alert had none).
  `read_rak1906_fast()` runs one forced measurement with the gas heater off, then restores the
  heater profile; the full reading takes ~390 ms, the quick one should be tens of ms (to be measured
  on hardware). The sensor table's `read_alert` hook replaces the old `read_in_alert` flag.
- BME680 IIR filter switched off (`BME680_FILTER_SIZE_0`, was size 3). With one forced reading per
  heartbeat each reading only moved part of the way to the real value (T decayed over several
  heartbeats on a real node after it was handled), delaying temperature alarms. Readings are now
  slightly noisier but follow changes at once. Hardware check pending.
- `[ALERT]` log line reports how many sensors were added to each motion frame.
- Verified: builds for RAK3172 (RUI3 BSP 4.3.0) at 172,256 B flash / 32,504 B RAM versus 172,648 B /
  32,360 B for `rui3_sensor` v33, and for RAK4631 (`WisCoreRAK4631Board`) at 327,892 B / 75,488 B versus
  329,840 B / 75,340 B. Not yet flash-tested on hardware.
