# server/python/ — loralarm Python service (migration spec §7)

The Node-RED → ChirpStack + InfluxDB + Python migration target
(`../chirpstack/loralarm-node-red-→-chirpstack-+-influxdb-+-python-migration-spec.md`).

**Ingest answer:** yes, the existing Mosquitto broker is the ingest path. ChirpStack
already publishes every uplink to `application/+/device/+/event/up` (the topic the
Node-RED flows subscribe to), with the codec-decoded payload in `object`. This
package consumes that feed in parallel with Node-RED — no custom gateway code.
Verify on the lora box with `mosquitto_sub -h localhost -t 'application/+/device/+/event/up' -v`.

## Layout

| File | Role |
|---|---|
| `loralarm/event.py` | Parse a ChirpStack up event → `Uplink` (devEUI, fPort, `object`, rssi/snr; fPort 4–7 ASCII settings frames parsed here, not by the codec) |
| `loralarm/families/*.json` | One built-in device-family definition per file (adding a device = adding one file here; `tests/test_families.py` checks every file): config defaults (spec §4), data ports, measurement `fields`, downlink settings, frequency table, alarm rules. See "Adding a device" |
| `loralarm/registry.py` | `Registry`: the alarm rules, device profiles, field transforms and derivations known to one config, as an **instance** (no module-level globals). `fork()` gives an independent copy |
| `loralarm/definitions.py` | Loads those files and the `"profiles"` section of `devices.json` into a registry (validated); `builtin_registry()` is the shared read-only base, every `Config` works on its own fork, so a hot reload has nothing to undo |
| `loralarm/profiles.py` | `DeviceProfile` / `SettingSpec` classes and the standard fields; unknown families get `GENERIC` |
| `loralarm/frame.py` | `Frame` (the evaluated uplink as named `values`) and the field machinery: `from` renames, `transform` steps (`add`, `subtract`, `multiply`, `round`, `clamp`), `derive` (`linear_pct`, `band`); all of them registry plugins |
| `loralarm/config.py` | Per-device config, JSON keyed by devEUI; layering `defaults` < `families[profile]` < `devices[devEUI]` (family defaults come from the profile); `kind` selects the alarm rules, `params` carries rule-specific thresholds and the `$name` references of `fields`; `${ENV_VAR}` strings in the JSON are expanded from the environment |
| `loralarm/alarms.py` | Rule-driven port of the Node-RED alarm subflows: built-in `AlarmRule`s (temp_low/temp_high, battery low/empty, motion, circuit; each limited to device kinds) reading `frame.values`, plus stateful detectors in `AlarmState` (tilt baseline ± tilt_sense per axis, pulse-style motion/circuit, watchdog); fire-once/clear-once; keeps the last measurements per device |
| `loralarm/service.py` | The live service (`python3 -m loralarm`): Engine + watchdog tick + MQTT wiring + state persistence; decides per alarm whether it is notified (alarm window) |
| `loralarm/gateways.py` | Gateway surveillance: heartbeats on the gateway bridge's MQTT topics; a lost gateway is one admin alert instead of a `stale` alarm for every sensor behind it, and the device watchdog pauses meanwhile |
| `loralarm/schedule.py` | Daily time windows (`"21:00-09:00"`, overnight ok) and time zones for `alarm_window` |
| `loralarm/mqttclient.py` | Shared paho-mqtt client builder used by service and replay (guarded callbacks, connect retry) |
| `loralarm/notify.py` | ntfy + Pushover delivery on a worker queue with retries; RFC 2047-encoded titles |
| `loralarm/events.py` | SQLite event log + per-device state snapshots (fixed-width UTC timestamps) |
| `loralarm/downlink.py` | Per-device downlinks: ChirpStack MQTT `command/down`, ports 4–7 ASCII-decimal, frequency translation, CLI (`python3 -m loralarm.downlink`) |
| `loralarm/replay.py` | Test app CLI: replay captured events or subscribe live MQTT |
| `devices.example.json` | Tracked config template — placeholders only, no secrets |
| `tests/` | `python3 -m unittest discover -s tests -t .` (stdlib only); `tests/test_golden.py` replays the real fixtures plus synthetic scenarios and compares console output, notifications and alarm state with `tests/golden/engine.json` — regenerate only for an intended behaviour change: `python3 -m tests.golden --update` |

Codecs stay in ChirpStack (`../chirpstack/codecs/payload_codec_*.js`); this package never
decodes fPort 2 itself — it trusts `object`. The real captured uplinks used as
fixtures are in `../chirpstack/fixtures/`.

### Fields: from the codec object to measurements

The codec is the device boundary, and its field names are the device *type's*
business: the definition's `fields` say how each measurement is made, so a
third-party codec is never edited. Every type starts from the standard fields
below (they only appear when the codec reports the source); a type's own
`fields` add to them or replace one of the same name.

| standard field | made from | used by |
|---|---|---|
| `temperature` | `temperature` − `$tk_correction_c`, rounded to 0.01 | `temp` rule |
| `battery_voltage` | `battery_voltage` (numbers only) | battery rules |
| `battery_pct` | linear between `$batt_empty_v` and `$batt_full_v` | console, status page |
| `battery_status` | `ok` > `$batt_warn_v`, `low` ≥ `$batt_empty_v`, else `empty`; `unknown` without a voltage | `battery_low` / `battery_empty` rules |

Codec fields that are not declared pass through unchanged, which is what the
built-in rules read directly: `accelerometer` (`{x,y,z}` in g, tilt),
`motion_alert` / `motion_switch` (0/1 pulses, motion and circuit),
`acc_threshold` / `acc_duration` / `acc_frequency` (device-reported wire values,
downlink read-back via `SettingSpec.obj_field`), and anything else
(`humidity`, `leak`, ...) for your own rules. `$name` in a field refers to a
device parameter: a config key (`tk_correction_c`, `batt_warn_v`, ...) or an
entry of the device's `params`. A field whose source is missing or not a number
is left out of the values — never a silent 0 — and a field that cannot be built
(unknown op, unknown `$param`) is logged once and left out.

## Adding a device or sensor

Devices are **data, not code**: one JSON file per family in
[`loralarm/families/`](loralarm/families), and the same schema works in a top-level `"profiles"`
object of `devices.json` (a definition there overrides a built-in of the same
name for that config; `devices.json` is hot-reloaded and a bad definition is
logged and skipped). Full schema: `loralarm/definitions.py`.

1. **Codec** in ChirpStack. If you cannot change its field names or fPort
   (third-party codec), map them in the definition: `fields` (`from` the codec
   name, optional `transform`) and `data_ports`.
2. **Definition** (`families/<name>.json` or `devices.json` → `"profiles"`):

   ```json
   "profiles": {
     "Dragino Switch LDS02": {
       "aliases": ["lds02"],
       "data_ports": [10],
       "fields": {"battery_voltage": {"from": "BAT_V", "unit": "V", "type": "number"},
                  "door_open": {"from": "DOOR_OPEN_STATUS"}},
       "settings": [], "settings_kinds": [],
       "defaults": {"kind": "door", "batt_warn_v": 2.5},
       "rules": [{"kind": "door", "label": "Dörrlarm", "field": "door_open",
                  "when": "truthy", "fire": "dörren är öppen", "clear": "dörren är stängd",
                  "device_kinds": ["door"],
                  "notify_fire": "🚪 DÖRRLARM: {name} — {detail}"}]
     }
   }
   ```

   A sensor with its own calibration is the same shape, e.g. a CO₂ meter
   (`"fields": {"co2_ppm": {"from": "CO2RAW", "type": "number", "transform":
   [{"op": "multiply", "by": "$co2_scale"}, {"op": "round", "n": 0}]}}`, a rule
   on `co2_ppm` with `"param": "co2_max"`, and `co2_scale` / `co2_max` in the
   device's `params`) — `tests/test_frame.py` runs exactly this.

   Conventions (`tests/test_families.py` enforces them for every built-in file):
   the family's default `kind` must be in each rule's `device_kinds`, a rule
   reads a field the family declares, and every family gives its alarm
   `kind`s their own name — alarm kinds are global, a second family reusing one
   is rejected at load. `from` accepts a dotted path into a nested codec object
   (`"button_event.status"`), and a rule with `"release"` is latching (see the
   Milesight WS101 below).

   - `settings` omitted = the standard ACC settings, `[]` = none, else a list of
     `{key, port, lo, hi, obj_field, kind}` (desired values go in the device's
     `params`, pushed and read back like `threshold`).
   - `rules`: `field` names a value of the frame (declared or passed through),
     `when` is `truthy | falsy | eq | ne | gt | ge | lt | le`; the
     comparisons use `value`, or `cfg.params[param]` when the device sets that
     param (`"params": {"humidity_max": 80}`, merged defaults < family < device).
     `fire` may use `{value} {limit} {field}`, `clear` `{limit} {field}`.
     `device_kinds` limits the rule; `group` makes two severities an escalation;
     `"windowed": false` makes it a health alarm that ignores `alarm_window`.
   - `defaults` are the family layer of the config (any device config key,
     including `ntfy_topic`, `pushover_*`, `notify_*`).
3. **Device entry** in `devices.json` under `"devices"` with `"family"` (the
   ChirpStack device-profile name) — see below.

Anything that needs code is a registry call on the registry your `Config` owns
(`config.registry`, or a `builtin_registry().fork()` in tests):
`register_rule(AlarmRule(...))` for a rule, `register_profile(DeviceProfile(...))`
for a profile, `register_transform(name, fn)` / `register_derivation(name, fn)`
for a new calibration (`fn(value, spec, resolve)` / `fn(spec, values, resolve)`,
return `None` to leave the field out). Stateful detectors like tilt are
registered label-only (`check=None`).
`kind` selects which rules run — `sensor` (everything, the default), `door`
(temp, battery, circuit, plus rules naming `door`), others (temp, battery, plus
rules naming that kind) — and whether the auto-downlink settings apply
(`settings_kinds`). An unknown `kind` logs a warning once.

### Examples per device type

[`devices.example.json`](devices.example.json) is the **full template**: every
section the config supports (`profiles` with a custom CO₂ type, `defaults` with
Pushover set once, `families`, five devices with per-device limits, settings and
`params`). The files below are smaller, one per type. Copy one of these into the `"devices"` object of
your `devices.json` and edit
the devEUI, name, topics and limits. Each file is a complete config of its own,
and `tests/test_examples.py` keeps them loading and behaving as described.

| File | Type | What it shows |
|---|---|---|
| [`examples/rak3172.example.json`](examples/rak3172.example.json) | RAK3172 (RUI3 / Cayenne, 3 V cell) | frost limit 2 °C, level-mode circuit, every motion detection alarms, settings pushed on connect: threshold 16, **10 Hz** → RUI3 ODR *index* 2, duration 1 |
| [`examples/rak4631.example.json`](examples/rak4631.example.json) | RAK4631 (Arduino, LiPo) | `tk_correction_c` 8 °C, event-mode circuit, motion only after **3 detections within 30 s**, settings: threshold 8, **10 Hz** → register *code* 47, custom notification texts per alarm kind |
| [`examples/dragino_lds02.example.json`](examples/dragino_lds02.example.json) | Dragino LDS02 door switch | no settings or downlinks, 2 × AAA battery limits, open fires and closed clears with custom door texts, long watchdog (12 h, it only sends on change plus a heartbeat) |

What every entry has in common: `family` is the ChirpStack device-profile name
(or an alias), the secrets are `${ENV_VAR}` placeholders, and everything except
`name` and `family` is optional, because the type's own defaults fill the gaps
(see "Where a value comes from" below). The same key can be set in `defaults`
to apply to every device, or under `families.<type>` to apply to one type.

### Where a value comes from

Later wins: the type's built-in defaults, then `defaults`, then
`families["<type>"]`, then the device entry.

### Alarm window (`alarm_window`)

Only notify inside a daily time window, per device (or per type / for all in
`families` / `defaults`):

```json
"defaults": {"timezone": "Europe/Stockholm"},
"devices": {
  "a84041000000d2": {"name": "Door2", "family": "Dragino Switch LDS02",
                       "alarm_window": "21:00-09:00"}
}
```

- Format `"HH:MM-HH:MM"`, in `timezone` (default `Europe/Stockholm`, summer time
  handled). Start is inclusive, end exclusive. **Overnight windows work**
  (`21:00-09:00` = evening to morning). No key or `""` = always.
- **Outside the window nothing is sent**, on any channel. The alarm is still
  evaluated and written to the events table, with `(utanför larmtid …, ej
  skickat)` added to its detail, so the history is complete.
- **Which alarms:** *activity* alarms (door, motion, circuit, tilt, and your
  own rules by default) respect the window. *Health* alarms (temperature,
  battery low/empty, no contact) always notify. A rule can opt out with
  `"windowed": false`; a device can name the exact kinds that are windowed with
  `"alarm_window_kinds": ["door", "temp_low"]` (this list replaces the default).
- **Clears:** a clear is sent only if its alarm was sent. An alarm that fired
  inside the window and clears after it closed is still reported; a suppressed
  alarm never produces a lone "återställt".
- **A mistake never silences alarms:** a bad window (`"evenings"`, start = end)
  or an unknown time zone is logged once per device as an error and treated as
  "no window".
- **No catch-up:** a door opened at 14:00 and still open at 21:00 does not
  alarm when the window opens (only a new event does).
- Time zone data comes from the OS (`/usr/share/zoneinfo`). In slim containers
  install the `tzdata` package, or the window is ignored (with the error above).
- Planned: in the config rework (ARCHITECTURE.md §13) this becomes a per-recipient
  `hours` filter, so one device can alert different recipients at different times.

### Battery quiet window (`battery_quiet_window`)

Health alarms always notify — `alarm_window` never applies to them. Battery
alarms (`battery_low`/`battery_empty`) get their own nightly pause instead, same
`"HH:MM-HH:MM"` format and semantics as `alarm_window` (overnight ok, empty =
always send, bad value = logged + treated as "always", clear follows its fire):

```json
"defaults": {"battery_quiet_window": "23:00-07:00"}
```

Inside the window the battery alarm is still evaluated and logged (with
`(batterilarm pausat nattetid …, ej skickat)` in the detail) — a dying battery
should not page anyone at 3 AM. The pause is a delay, not a drop: an alarm that is
still active when the window ends is notified then — at the next uplink or
watchdog tick (`--watchdog-interval`, 300 s), so also for a sensor that has gone
silent since, with the latest reading and `(skickat efter batteripausen)` in the
log — and its recovery is sent as usual. Only the level that reports now is sent
(see Battery alarms below). Re-arming a device inside the window (a snooze that
expires at night) defers its battery alarm the same way. A battery kind explicitly
listed in `alarm_window_kinds` is governed by `alarm_window` instead (no deferred
send; the alarm window semantics apply).

### Every device needs its own `devices` entry for notifications

ntfy topic and Pushover credentials are **per-device config**, not part of the
family. A device that is not under `"devices"` still alarms, but with the
default ntfy topic (`loralarm`) and **no Pushover**; the service logs
`device X is not in the config: using defaults …` once when it first sees it.
Add it (see Door1/Door2 in `devices.example.json`), or put `ntfy_topic` /
`pushover_user` / `pushover_token` in `"defaults"` to cover every device:

```json
"a84041000000d1": {"name": "Door1", "family": "Dragino Switch LDS02",
                     "ntfy_topic": "door1", "watchdog_hours": 2,
                     "pushover_user": "${LORALARM_PUSHOVER_USER}",
                     "pushover_token": "${LORALARM_PUSHOVER_TOKEN}"}
```

### Dragino LDS02 door switch

Built in as `families/dragino_lds02.json` (profile name = the ChirpStack
device profile `Dragino Switch LDS02`): fPort 10, `DOOR_OPEN_STATUS` →
`door_open`, `BAT_V` → `battery_voltage` (both declared in its `fields`), kind
`door`, no downlinks, battery
limits for 2 × AAA (full 3.0 / warn 2.5 / empty 2.2 V). Opening the door raises
`Dörrlarm`, closing it clears it ("återställt"); heartbeats while open do not
repeat it.

### Browan TBWL100 water-leak sensor

Built in as `families/browan_tbwl100.json` (profile name = the ChirpStack
device profile `Browan Water sensor`, codec `chirpstack/codecs/payload_codec_browan_tbwl100.js`):
fPort 106, `status` → `water_leak`, `battery` → `battery_voltage`, `humidity`,
kind `water`, no downlinks, battery limits for the 3.6 V Li-SOCl2 cell (full 3.6 /
warn 3.4 / empty 3.1 V). A wet sensor raises `Vattenläcka` (`water_leak`) once,
however often it re-sends; the next dry frame clears it ("Torrt igen").
Starting point: `examples/browan_tbwl100.example.json` (water1/water2, `watchdog_hours` 3
because the sensor sends a keep-alive every 60 min).

### Milesight WS101 smart button

Built in as `families/milesight_ws101.json` (profile name = the ChirpStack
device profile `Smart Button [Milesight]`, codec `chirpstack/codecs/payload_codec_milesight_button_ws101.js`):
fPort 85, `button_event.status` → `button` (dotted `from` path), kind `button`,
no downlinks. Battery arrives as a percentage (`battery` → `battery_pct`), so
the volt-based battery alarms do not apply; `button_battery` alerts below 20 % (override per device with `"params": {"batt_low_pct": 30}`). The
`Knapplarm` rule is **fire-only** (`pulse` in the rule, `when: in` on the
three press statuses): every press — short, long or double — raises one
notification; nothing latches, nothing is cleared, and battery/status frames
change nothing. Real captured uplinks: `chirpstack/fixtures/single-log(ws101 *).json`. Starting point:
`examples/milesight_ws101.example.json` (`watchdog_hours` 0: the button only reports on
a press and on a long interval).

**Button actions (`actions`).** An unmapped press stays a panic alarm. To make a
press do something else, give the device (or a family, under `"defaults"`) an
`actions` list — a device's list replaces the family's. Each entry is a trigger
on a decoded field (`field`, `when`, `value`/`param`, as in alarm rules) plus
`do`:

| `do` | effect |
|---|---|
| `alarm` | keep the normal alarm (explicit; also the default for unmatched presses) |
| `ignore` | swallow the press: no alarm, nothing sent |
| `downlink` | send one frame to `target` (devEUI or name; a name configured in `devices` works before the target has ever uplinked): `port` + `ascii` text or `hex` bytes (1–51), optional `confirmed`; replaces the alarm unless `"alarm": true` |

```json
"actions": [
  {"field": "button", "when": "eq", "value": "double press",
   "do": "downlink", "target": "relay1", "port": 10, "ascii": "001"},
  {"field": "button", "when": "eq", "value": "long press",
   "do": "downlink", "target": "relay1", "port": 10, "ascii": "000"}
]
```

Here short press = panic alarm, double = relay on, long = relay off. Sent
downlinks are logged as `downlink` events on the target (detail names the press);
a failed one (unknown target, no `--dl-topic`, no application id) is logged as an
inactive `downlink` event and never costs the uplink its other alarms. A
bad entry is logged once and skipped. New action types go in `loralarm/actions.py`
(`ACTION_TYPES` + validation) and `Engine._run_actions`. Actions run regardless of
the device's armed state. Toggle (one press alternating on/off) is not built in: the
service cannot know the relay's real state, so map two presses instead.

Stateful detectors (like tilt) still belong in `AlarmState`; register them
label-only with `AlarmRule(kind, label, check=None, ...)`.

## Secrets

Never put real credentials in tracked files. `devices.example.json` uses
`"${LORALARM_PUSHOVER_USER}"` / `"${LORALARM_PUSHOVER_TOKEN}"` placeholders that
`config.py` expands from the environment. Copy it to `devices.json` (untracked,
see `.gitignore`) for the real config, or export the variables. The MQTT password
comes from `--pass-file` or `LORALARM_MQTT_PASSWORD`, not `--pass` (visible in `ps`).

## Run

```bash
cd server/python
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt   # paho-mqtt only

# offline replay of captured real events (no broker needed):
.venv/bin/python3 -m loralarm.replay ../chirpstack/fixtures/*.json --config devices.example.json

# the live service:
.venv/bin/python3 -m loralarm --mqtt <lora-box> --config devices.json \
    --ntfy-url http://<lora-box>:8075 [--tls] [--dry-run]
```

Expected replay output: the two `* alarm` logs each raise one `Rörelselarm`
(motion_alert=1); sensor3 shows `temp=24.0 °C` (raw 32 − Tk 8) and battery 37.8 %.

## Deploy and update (production)

The live service runs in an LXC as user `loralarm`, from a **git checkout**
(not the rsync layout in `server/deploy/`, which still documents where this is heading):

```
/opt/loralarm/loralarm.org            git checkout, owned by loralarm (git runs as loralarm)
└── server/python/
    ├── .venv/                        virtualenv (paho-mqtt; + requirements-web.txt for --web)
    ├── devices.json                  THE live config — gitignored, deployed copy, never edit it
    └── loralarm.db                   SQLite (sessions, events, users) if no --db: keep backups!
~/devices.json                        the MASTER config — the only file you ever edit
/etc/systemd/system/loralarm.service hand-edited unit (repo reference: server/deploy/loralarm.service,
                                     incl. hardening and --db /var/lib/loralarm/loralarm.db)
```

### Deploy from scratch

```bash
sudo useradd -r -s /usr/sbin/nologin loralarm
sudo git clone https://github.com/tompatulpan/loralarm.org.git /opt/loralarm/loralarm.org
sudo chown -R loralarm:loralarm /opt/loralarm/loralarm.org
sudo -u loralarm git config --global --add safe.directory /opt/loralarm/loralarm.org
cd /opt/loralarm/loralarm.org/server/python
sudo -u loralarm python3 -m venv .venv
sudo -u loralarm .venv/bin/pip install -r requirements.txt -r requirements-web.txt
# config: maintain ~/devices.json, then (validate + install, see below)
# unit: cp server/deploy/loralarm.service /etc/systemd/system/ (adjust paths), then:
sudo systemctl daemon-reload && sudo systemctl enable --now loralarm
sudo journalctl -u loralarm -n 30 --no-pager         # expect a clean start, no warnings
```

### Update the code

```bash
cd /opt/loralarm/loralarm.org
sudo -u loralarm git status --short                  # tracked files must be clean
sudo -u loralarm git fetch
sudo -u loralarm git log --oneline HEAD..origin/main # review what is coming
sudo -u loralarm git diff --stat HEAD origin/main
sudo -u loralarm git pull --ff-only
# pip only when requirements changed (check the diff above):
sudo -u loralarm .venv/bin/pip install -r requirements.txt -r requirements-web.txt
sudo systemctl restart loralarm
sudo journalctl -u loralarm -n 30 --no-pager
```

`devices.json` is gitignored, so a pull never touches the live config — but
**never run `git clean -fdx`** on this checkout: it deletes ignored files, i.e. the
live config *and* the database. The `safe.directory` line is needed once because
the checkout is owned by `loralarm`, not your login user; git operations therefore
always run via `sudo -u loralarm`.

### Update the config (devices.json)

Edit the **master** only — `install` overwrites the deployed copy, so in-place edits
to `/opt/.../server/python/devices.json` are lost on the next deploy:

```bash
nano ~/devices.json
python3 -m json.tool ~/devices.json > /dev/null && echo valid
cp ~/devices.json ~/devices.json.$(date +%F).bak
install -o loralarm -g loralarm -m 640 ~/devices.json /opt/loralarm/loralarm.org/server/python/devices.json
sudo systemctl restart loralarm
```

Verify every device resolves the family and battery scale you intended:

```bash
cd /opt/loralarm/loralarm.org/server/python
sudo -u loralarm ./.venv/bin/python3 -c "
from loralarm.config import Config
cfg = Config.load('devices.json')
for eui in cfg.devices:
    c = cfg.for_event(eui)
    print(f'{eui} {c.name:10s} family={c.family!r} full={c.batt_full_v} warn={c.batt_warn_v} empty={c.batt_empty_v}')"
```

Read it back critically: `full=3.1 warn=2.9 empty=2.8` with an unexpected family means
**no family layer applied** (raw code defaults, tuned for 3 V cells) — a family name
that matches neither a `families/*.json` profile nor a `families` key in devices.json.
The service also logs this per uplink: `family 'X' is not defined ... check the spelling`.
Remember the rule that cost us days: naming a family in the `families` section binds
it to nothing — each **device entry** needs `"family": "..."`, and the string must be
a name the repository knows (`RAK3172-BAT`, `RAK3172-LDO`, `RAK4631`, `RAK4631-R`, ...).

## Web app (PWA) users and device access

`--web` starts the status page / push app (needs `requirements-web.txt`; `--static
../../PWA/web` serves the frontend). Users and what they may see are set by the
admin in `devices.json`; the file is hot-reloaded, no restart:

```json
"web_users": [
  {"name": "alice",  "token": "${LORALARM_WEB_TOKEN_ALICE}",  "role": "admin"},
  {"name": "bob", "token": "${LORALARM_WEB_TOKEN_BOB}", "groups": ["kund-a"]}
],
"devices": {
  "ac1f09fffe0000a2": {"name": "sensor3",  "group": "kund-a"},
  "ac1f09fffe0000a1": {"name": "sensor16", "group": "kund-b"},
  "a84041a5d759d001": {"name": "Door1"}
}
```

- A token is the login (`openssl rand -hex 16`); keep it in an environment variable.
- A device with a `group` is visible to members of that group and to admins only; a
  device **without** a group is visible to everyone (so an unassigned device can never
  alarm to nobody). `group` can also be set in `families` or `defaults`.
- The restriction is enforced by the API, not just hidden in the UI: the device list,
  active alarms, event history, arm/disarm, follow settings **and push notifications**
  all honour it. Other groups' devices answer 404.
- Changing `groups` or a device's `group` applies to logged-in users immediately.
- Admins see everything; arm/disarm (snooze or "tills vidare") is open to every role. ntfy and
  Pushover are per-device topics set in the same file and are not affected by groups.

### Web Push (notifications in the PWA)

The channel is built (`webpush.py`, the `/api/push/*` routes, `PWA/web/sw.js`) and
starts working as soon as the instance has a VAPID keypair in its environment.
Generate and verify it with the service venv (`cryptography` arrives with
`requirements-web.txt`):

```bash
python3 -m loralarm.vapid                     # env-file lines: private, public, sub
python3 -m loralarm.vapid --check --env-file /etc/loralarm.env
```

`LORALARM_VAPID_PRIVATE_KEY` is the one that matters: `/api/push/key` derives the
public key from it, so the PWA subscribes with exactly the pair the worker signs
with, and the two can never drift apart. `--check` exits 0 only when the pair can
sign a push, and reports a public key that does not belong to its own private key.
Without a key the worker logs one warning and drops pushes — the alarm path is
unaffected and the PWA simply stays visual-only.

Keep the pair stable: a new key invalidates the registration of every installed
phone. Phones only subscribe over HTTPS (and on iOS only inside the installed app),
so the go-live steps live with the deployment: `../deploy/README.md`, "Web Push".

## Gateway surveillance (a lost gateway is not a lost sensor)

Every uplink reaches the service through a gateway. When the gateway dies, every
sensor behind it goes silent at once — and the per-device watchdog (`stale`,
"Ingen kontakt") would page **every user** about **every sensor**, hours apart,
for a network fault that is already known. So the gateways are watched on their
own (`loralarm/gateways.py`):

```json
"gateways": {
  "a84041000000d3": {"name": "Basenhet"},
  "a84041000000d4": {"name": "Garage", "stale_s": 3600}
}
```

| key | meaning |
|---|---|
| *(the id)* | the gateway id ChirpStack publishes, i.e. the level after `gateway` in `[<prefix>/]gateway/<id>/...` |
| `name` | shown in the alert and in the PWA instead of the id |
| `stale_s` | heartbeat silence that counts as lost; unset = `--gateway-stale`; must be > 0 |

Only gateways listed here (or that have reported) are watched. A listed gateway
that never reports alarms after `stale_s` — measured from when it was *added*
(a hot reload starts its own clock), so a typo'd id cannot hide behind the
service uptime. To retire a gateway, remove it from the section: it stops being
watched, and if it was lost that is logged (no "back" push — it is not back).
What happens when one is lost:

- The **admins** get one notification, `gateway` ("📡 GATEWAY UPPE"), on the ntfy
  topic of `defaults` plus Pushover if set, and by Web Push to admin accounts only
  (`notify_admins_only`) — never to the users of the devices behind it. It is
  **repeated every `--gateway-remind`** (default 12 h, 0 = off) while the gateway
  stays lost, because the pause below hides every sensor behind it. The PWA shows
  an amber banner on the fleet view for admins, and `GET /api/gateways` (admin
  only) lists every gateway with `lost`, `last_seen` and `silent_s`.
- The **device watchdog pauses** while any gateway (or the broker link) is down:
  no `stale` fires, nothing is cleared. The window is skipped in the count — when
  uplinks can arrive again, each device's *silence reference* moves past the gap
  (never past "now"), so a device that was fine keeps a full `watchdog_hours`.
  `last_seen` is never touched: the PWA keeps showing the real "senaste uplink".
- A device heard during the window (a second gateway kept delivering) is left
  alone, and an alarm that fired *before* the gateway was lost stays active and
  is cleared by its next uplink as usual: the users already know about it.
- A **broker outage** is not a gateway loss: nothing can arrive without the link,
  so no gateway is ticked while it is down, and the outage window is skipped in
  the gateway count too — reconnecting does not report every gateway lost and
  then "back".

There is deliberately **no cap** on how long the pause lasts: resuming it would
page every user about every sensor of a known-dead gateway, which is exactly what
this feature prevents. The repeated reminder and the amber banner are the signal;
fix the gateway.

Where the heartbeats come from: any message on a `[<prefix>/]gateway/<id>/...`
topic is a heartbeat — `gateway/<id>/event/stats` on ChirpStack v4,
`gateway/<id>/stats` on v3, each also behind the bridge's region prefix such as
`eu868/gateway/<id>/event/stats` (all four are subscribed by default; the id is
the level after `gateway`, the payload is not parsed). `--gateway-topic` (env `LORALARM_GATEWAY_TOPIC`) takes a
comma-separated list, `''` turns the surveillance off. `--gateway-stale` (env
`LORALARM_GATEWAY_STALE`, default 300 s, must be > 0) is the default silence
threshold and `--gateway-remind` (env `LORALARM_GATEWAY_REMIND`, default 12 h) the
repeat interval; gateway stats arrive every 30-60 s, so many heartbeats are
missed before an alert.

The broker user needs read access to those topics — on the lora box:

```bash
mosquitto_sub -u <user> -P <pass> -t 'gateway/#' -t '+/gateway/#' -v   # what the service would see
```

To actually receive gateway traffic, check which topic your
`chirpstack-gateway-bridge` publishes on (the `event_topic` template of its
`[integration.mqtt]` section; a region prefix like `eu868/gateway/...` is common
and covered by the defaults — anything else needs `--gateway-topic`), and the
service's ACL needs `topic read gateway/#` and `topic read +/gateway/#` (see
`../deploy/mosquitto.acl.example`). Without that read access the subscription
fails silently, and every *listed* gateway alarms as lost after `stale_s`.

## Delivery and reliability notes

- Notifications are queued and sent by one worker with retries (1 s / 5 s backoff);
  a broken `notify_*` template or title falls back to the built-in text.
- `devices.json` is hot-reloaded; a broken edit is logged and the previous config
  stays active. Values of the wrong type are ignored in favour of the lower layer.
- The service uses a fixed MQTT client id (`--client-id`, default `loralarm-service`)
  with a persistent session and QoS 1, so the broker can queue uplinks while the
  service is down — this only helps if ChirpStack publishes at QoS ≥ 1
  (`[integration.mqtt] qos`). Run one service instance per client id.

## Temperature alarms (`temp_low`, `temp_high`)

Two alarm kinds read the calibrated `temperature` (raw minus `tk_correction_c`):

| key | meaning | default |
|---|---|---|
| `temp_alarm_min_c` | `temp_low` fires at or below this | 0.0 (family files set their own) |
| `temp_alarm_max_c` | `temp_high` fires at or above this | unset = no high alarm |
| `temp_alarm_hysteresis_c` | the alarm clears only once the temperature is this far back inside the limit (above low / below high) | 0.0 = clears as soon as the limit is passed |

Example: `temp_alarm_max_c: 30`, `temp_alarm_hysteresis_c: 2` fires at 30 °C and
clears below 28 °C. Both are health alarms (always notify, see Alarm window) and
all three keys work in `defaults`, `families` and per device. The check runs on
the server, so no firmware change is needed.

## Battery alarms (`battery_low`, `battery_empty`)

The battery levels are derived from `battery_voltage` (see Derived values) and
compared with three thresholds, all settable in `defaults`, `families` and per
device:

| key | meaning | default |
|---|---|---|
| `batt_full_v` | 100 % reference for `battery_pct` | 3.1 |
| `batt_warn_v` | `battery_low` fires at or below this ("low") | 2.9 |
| `batt_empty_v` | `battery_empty` fires below this ("empty") | 2.8 |
| `batt_alarm_hysteresis_v` | the alarm clears only once the voltage is this far back above its threshold (low: > `batt_warn_v` + this; empty: ≥ `batt_empty_v` + this) | 0.0 = clears as soon as the threshold is passed |

Example: `batt_warn_v: 2.9`, `batt_alarm_hysteresis_v: 0.1` fires `battery_low`
at 2.9 V and clears only above 3.0 V — without it, a cell resting at 2.90–2.91 V
fires and clears alternating uplinks. Production sets it **once in `defaults`**
(`0.1` = 100 mV fleet-wide); a `families` or device entry can still override
where a chemistry needs a different margin.

`battery_low` and `battery_empty` are one escalation group — the battery is
reported as one condition, not two:

- low → empty is reported once, with no misleading "OK" in between, and both
  stay active until the battery has recovered completely (above `batt_warn_v` +
  hysteresis). A voltage flapping around `batt_empty_v` therefore notifies once,
  not on every crossing.
- Only the level that reports now is shown in the web app and re-notified on
  re-arm. `battery_empty` reports while empty and until the voltage is back at
  `batt_empty_v` + hysteresis (in that narrow band `battery_low` reports too);
  from there `battery_low` reports alone and `battery_empty` is only latched in
  the background.
- On recovery both clears are logged, but one "Batteri OK" is sent (the other
  row says `ej skickat: återställningen aviseras en gång`).

A frame without `battery_voltage` neither fires nor clears a battery alarm: an
active alarm is held until a real reading is back above its clear limit (a dead
device is the `stale` watchdog's job). The clear limit is compared with a 1 nV
tolerance, so a reading exactly on it (e.g. 3.3 V for `batt_empty_v` 3.2 +
0.1) releases despite float rounding. The config loader warns once per device if
`batt_warn_v` is not above `batt_empty_v`, and resets a negative
`batt_alarm_hysteresis_v` to 0.

## Circuit alarm (`circuit_mode`)

- `level` (RAK3172/RUI3): the switch state is in every heartbeat → fire on open, clear on close.
- `event` (RAK4631, default for that family): the firmware sends the circuit bit in
  **one** frame when the contact opens and nothing when it closes, and every other
  frame (timer, ACC alarm) has the bit clear. So each pulse is a fire-only alarm
  (pulses within `circuit_hold_s`, default 30 s, count as one) and no "återställt" is
  sent. Override per family or device in `devices.json` with `circuit_mode`.
## Motion alarm (`motion_mode`)

- The firmware sends `motion_alert=1` in **one** frame per accelerometer interrupt
  and never in heartbeats, so the bit is a pulse, not a level.
- `event` (**default**): every detection is reported — each pulse fires a
  fire-only `Rörelselarm` (no "återställt"), so shaking a device shows every
  detection. Detections are counted in a sliding `motion_window_s` (default 30 s)
  window and included in the alarm detail ("3 detekteringar inom 30 s").
- `motion_min_detections` (default 1) sets how many detections within
  `motion_window_s` trigger the alarm: 1 = every detection (transparent, current
  behaviour); set it to 3 to alarm only on "3 detections within 30 s".
- `level`: the old fire-once/clear-once behaviour (fires on the first pulse, clears
  on the next frame without the bit, re-arms after that). Override per family or
  device in `devices.json` with `motion_mode`.

## Tests

```bash
cd server/python
python3 -m unittest discover -s tests -t .        # stdlib only
# or: pytest                                       # if installed
```

## Downlinks (per device, spec §7.4)

Path (confirmed against the ChirpStack v4 MQTT integration docs): publish to
`application/<APPLICATION_ID>/device/<DEV_EUI>/command/down` with
`{"devEui": "...", "confirmed": false, "fPort": N, "data": "<base64>"}` — raw
`data` bypasses the device-profile codec (`object` would go through
`encodeDownlink`). The ChirpStack **application is a property of each device
registration, not of its profile/family** — RAK4631 sensors can sit in `larm`
and in `sublarm` at the same time. The live service therefore learns the
application ID per device from uplink events (`deviceInfo.applicationId`,
cached in `Engine.app_ids`) and that value always wins; no config needed once
a device has sent one uplink. For the CLI / devices that have not uplinked
yet, set `application_id` **per device** in `devices.json`
(`devices.<devEui>.application_id`, e.g. `"${LORALARM_CS_APP_LARM}"` — one env
var per application, referenced from whichever devices live there). Putting
`application_id` in `defaults`/`families` is only correct when that whole
layer shares one application; `config.py` logs a warning when it sees it
there. CLI precedence: `--app-id` > the device's `application_id` in the config
(device > family > defaults) > `LORALARM_CS_APP_ID` env (a last-resort fallback,
so one global env var cannot override a device that lives in another application).
A wrong app UUID would publish the downlink to
an application the device is not in, so unknown = clean error, never a guess.

Device-side protocol, both families (3-digit zero-padded ASCII decimal, 0–255):

| fPort | meaning | RAK4631 | RUI3 |
|---|---|---|---|
| 4 | command (test alarm etc.) | yes | ignored by firmware |
| 5 | interrupt threshold 1–127 | `"016"` | `"016"` |
| 6 | ODR frequency | register code 31/47/63/79/95 | index 1–7 (`"002"` = 10 Hz) |
| 7 | interrupt duration 0–127 | `"001"` | `"001"` |

Frequency translation (spec §7.4): 31/47/63/79/95 = 1/10/25/50/100 Hz ↔ RUI3
index 1–5. Accepts Hz, register codes, RUI3 indices, or explicit
`hz:`/`code:`/`index:` prefixes; translated per the device's family
(`--family` / the device's `family` in devices.json). RUI3-only
rates 200/400 Hz (index 6/7) have no RAK4631 code and are rejected.

### 1. Desired settings in `devices.json` (recommended, automatic)

Declare the settings once per device — the service pushes them as downlinks
whenever the device's own report (every fPort-2 uplink carries
`acc_threshold` / `acc_frequency` / `acc_duration`) differs, and immediately
when `devices.json` is edited and hot-reloaded (ChirpStack queues the downlink
until the device's next uplink, so sleeping Class A devices are fine):

```json
"devices": {
  "ac1f09fffe0000a2": {
    "name": "sensor3",
    "threshold": 8,
    "frequency": 10,
    "duration": 1
  }
}
```

Keys: `threshold` (1–127), `duration` (0–127), `frequency` (Hz / code / index,
see above) — the settings of the standard (`GENERIC`/RAK) profile; a profile
registered with other `SettingSpec`s defines its own keys. `command` (port 4) is
one-shot only — not from the config. Devices whose `kind` is not in the
profile's `settings_kinds` (e.g. `door`) are never auto-pushed. Unknown
keys (e.g. a `threshol` typo) are ignored with a warning at load. Keys can also
go in `defaults` / `families` to apply fleet-wide. Set `family` (the family
option, e.g. `RAK4631`/`RAK3172-BAT`) on the device entry — that entry is the
single source of truth for the service; the ChirpStack device-profile name only
routes devices missing from the config (a differing name logs one warning).

Console status on each sensor uplink (integers without `.0`, frequency in Hz
with the wire code/index in parens):

```
    acc settings: threshold=2 want 8 -> sending, frequency=100 Hz (code 95) want 10 Hz (code 47) -> sending, duration=1 ok
```

Read-back: every settings downlink sent by the service (auto, config-reload,
MQTT command)
is remembered until a sensor uplink reports that value in `acc_threshold` /
`acc_frequency` / `acc_duration`; the service then logs `downlink OK <<<` and
a `kind="downlink_ok"` row. A `downlink` row without a later `downlink_ok`
means the device has not applied it (frame not delivered, or rejected by the
firmware). Query: `select ts, device_name, kind, detail from events where
kind like 'downlink%' order by ts desc`.

Resend limits: a queued downlink is only delivered after the device's next
uplink, which still reports the old value, so the same value is not re-sent
within `DL_RESEND_S` (1 h) and is given up on after `DL_MAX_ATTEMPTS` (5) sends
without the device reporting it back (e.g. firmware rejects the value). A
config reload resets both. A failed publish is logged and retried on the next
uplink; it never suppresses alarm notifications.

### 2. One-shot per device (CLI or MQTT)

Both log one `kind="downlink"` row per frame to the events table:

```bash
# CLI, one-shot (resolves --dev by devEUI or configured name); with no --set/--raw
# it pushes the device's configured threshold/frequency/duration:
.venv/bin/python3 -m loralarm.downlink --mqtt <lora-box> --config devices.json \
    --dev sensor3                       # push what devices.json says, now
.venv/bin/python3 -m loralarm.downlink --mqtt <lora-box> --config devices.json \
    --dev sensor16 --set frequency=50 --set threshold=16 [--confirmed] [--dry-run]
# raw frame:
.venv/bin/python3 -m loralarm.downlink --mqtt <lora-box> --config devices.json \
    --dev ac1f09fffe0000a1 --raw --fport 6 --value 002

# live service: subscribes loralarm/down/<devEui-or-name> (--dl-topic),
# payload {"threshold":16,"frequency":50} or {"port":6,"value":"002"}:
mosquitto_pub -h <lora-box> -t 'loralarm/down/sensor16' -m '{"frequency": 50}'
```

## Next steps (spec §11, ARCHITECTURE.md §10)

1. **Architecture v2 phase 2 — detectors** (the current priority):
   `Detector` API, generic `AlarmTracker`, snapshot v2 + v1 converter,
   threshold hysteresis/debounce. (Battery alarms already have hysteresis:
   `batt_alarm_hysteresis_v` — what remains for v2 is the *generic*
   rule-level hysteresis/debounce.) Exit
   criteria: parity on the fixtures, per-detector tests, `alarms.py` reduced.
2. Then phases 3–5: config layering (`groups`, named channels + routes),
   dispatcher + delivery log + persistent outbox, engine split.
3. ~~Downlinks via ChirpStack MQTT downlink topic~~ — done (`loralarm/downlink.py`).
4. ~~Status page / PWA (spec §9)~~ — done, first version (`--web`,
   `loralarm/webapp.py` + `PWA/web/`): live deployment and parity with the PWA
   brief still to verify.
5. **Node-RED parallel run** (spec §11 step 7): define the retirement criteria
   (N days, alarm-for-alarm diff per device, zero missed) and start recording
   the comparison now, so the data accumulates while v2 is built. Notification
   cutover waits for v2 phases 1–4.
6. ChirpStack REST registry cache (devEUI → name/profile) — after v2
   (`DeviceSource` seam).
7. On the lora box (quick live checks, no repo work): verify the
   `device_frmpayload_data_*` measurements in the Influx bucket (spec §11
   step 4) and drag out the meta measurement name (rssi/snr, spec §12).
