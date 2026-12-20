# Multi-instance operation — one loralarm per house/organisation

Status: **plan, for review — nothing here is implemented yet.** No code or
deployment file has been changed for this; see §6 for the phased rollout.

Related: `../python/ARCHITECTURE.md` (service design), `loralarm-service-deployment-guide.md`
(single-instance production ops), `../python/README.md` "Device visibility"
(what `group`/`groups` do today), `../python/devices.example.json` (config template),
`../houses/` (worked per-house examples: legacy `villa`, organisation `stugen`, minimal `hamn`).

## 1. Background and decision

Today one loralarm instance serves everyone, and `group`/`groups` in
`devices.json` steer PWA visibility. That mechanism answers *"which user may
see which sensor"* — not *"which organisation owns which sensor"*:

| Limit of groups-as-tenants | Consequence at scale |
|---|---|
| An admin always sees every device (`webapp.py` visibility filter) | A house A admin sees house B's sensors |
| One flat `devices.json`, one reload | Editing one house risks breaking them all |
| One process, one SQLite `--db`, one ntfy/Pushover namespace | Crash, config error or event storm in one house silences every house (the split fixes this at *process* level only: the LXC, Mosquitto and ChirpStack stay shared failure domains, hence the operator health monitor built before house #2, §9 Q7) |
| One `defaults` layer shared by all devices | Notification credentials and texts are one family's, not one org's |

**Decision (option B): one loralarm instance per house/organisation.** The
service is aligned for it already — everything that would need to be
per-organisation is a per-instance CLI flag or file:

| Concern | Instance-scoped today via |
|---|---|
| Config | `--config` (`service.py:795`) |
| Event log | `--db` (`service.py:797`) |
| MQTT client-id | `--client-id` (`service.py:786`) — default is *not* per house, see §3 |
| Downlink command topic | `--dl-topic` (`service.py:805`) |
| Web/PWA port, static dir | `--web`, `--web-host`, `--web-port`, `--static` |
| Secrets per instance | systemd `EnvironmentFile` (`loralarm.env`) |
| VAPID keys (web push) | one keypair *per server* by design |
| ChirpStack downlink routing | per-device `application_id` in `devices.json` |

Groups stay exactly as they are: the tool for subdividing *within* one house
(villa vs garage), never a tenant boundary.

What this plan does **not** do: the single-instance multi-tenant refactor
(`org` dimension in config + DB + PWA). Revisit triggers are listed in §8.

## 2. What is shared, what is per house

One host (the current Debian LXC) runs N instances of the same code tree.
Everything carrying tenant data or tenant secrets is split per house; the
pipeline up to MQTT is shared because ChirpStack and the broker already
partition by application.

| Shared, one copy | Per house `<house>` |
|---|---|
| Code: `/opt/loralarm/python`, venv, PWA static `/opt/loralarm/web` | `/etc/loralarm/<house>/devices.json` (only that house's devices; its own `defaults`/`web_users`) |
| Lora box: ChirpStack, Mosquitto, ntfy | `/etc/loralarm/<house>.env` + MQTT credentials (`<house>.mqttuser`, `<house>.mqttpass`) |
| systemd template unit `loralarm@.service` (§4) | `/var/lib/loralarm/<house>/loralarm.db` |
| Deploy scripts + operator health monitor (`loralarm-health.timer`, `/etc/loralarm/monitor.env`) | systemd instance `loralarm@<house>.service`, running as its own OS user `loralarm-<house>` |
| Repo master for every `devices.json` | PWA web port (e.g. stugen 8082, the next 8083; the existing house stays on 8080), tunnel hostname, VAPID keypair |
| | ChirpStack organisation + one application, a broker user with an ACL, notification channels (ntfy topics, Pushover users) and their `${ENV}` secrets |

Exception, decided (§9 Q2): the existing house keeps running on the untouched
`loralarm.service` (OS user `loralarm`, broker user `loralarm`, port 8080,
`/etc/loralarm/devices.json`, `/var/lib/loralarm/loralarm.db`) alongside the
template instances. Everything in the per-house column applies to *new*
houses only, until the optional Phase 2 conversion.

**Naming rule:** one lowercase slug `<house>` matching `[a-z0-9]+` (e.g.
`villa`, `stugen`, `friskolan`; no `-`/`_`, which are easy to mishandle in unit
names, paths and client-ids) used consistently for the systemd instance, config directory,
env file, broker user, MQTT client-id, web port and tunnel hostname. Anything
named once is findable everywhere.

A per-house `devices.json` gets real benefits the shared file could not offer:
`defaults` may now carry *that house's* Pushover user, ntfy topic and Swedish
notification texts; `profiles` needed by only one house live in that house's
file only; and removing every device of a group is a file edit, not a
careful cherry-pick.

## 3. Instance isolation — what must change

Reviewing every hardcoded or default value against the needs of N instances
on one broker:

| # | Gap | Change |
|---|---|---|
| 1 | **Uplink topic hardcoded** `TOPIC_UP = "application/+/device/+/event/up"` (`mqttclient.py:17`): every instance on the broker receives *every* house's uplink JSON, logs `device X is not in the config` noise for the others, and tenant traffic crosses instance boundaries | Add `--up-topic`, whose argparse default is the env `LORALARM_UP_TOPIC` falling back to today's value (same pattern as `--dl-topic`); an empty value is rejected. `mqttclient` subscribes to it. Each *new* house sets `LORALARM_UP_TOPIC=application/<cs-app-id>/device/+/event/up` in its env file; the existing instance gets the same treatment as a comma-separated list of its `LARM`/`SUBLARM` applications (step P2 in §6), since gap #5 makes the filter mandatory for *every* instance on a shared broker. The ChirpStack downlink publish path (`application/<app>/device/<eui>/command/down`, from per-device `application_id`) is already per-application and needs no change. Note the broker ACL (§4) already filters delivery per user, so this is defence in depth and noise reduction; the ACL stays the enforceable boundary |
| 2 | **`--client-id` default is one fixed string** (`loralarm-service`, `service.py:786`): with QoS-1 persistent sessions two instances on one broker kick each other off in the loop documented in the guide's Troubleshooting section | Template unit sets `--client-id loralarm-<house>` (§4); deploy checklist asserts uniqueness |
| 3 | **Command topic default `loralarm/down/+`** (`downlink.py:56`): the PWA/CLI downlink injection topic would be seen by all instances; the owning instance acts on the device name, the others fail to resolve it and `on_dl_command` writes a *failed `downlink` event into their own DB* | Namespace it: `--dl-topic loralarm/<house>/down/+`, so a house's command topic is ACL-enforceable on the broker |
| 4 | **ntfy and Pushover credentials are house-owned** but the shared env file invited copy-paste | Per-house `.env` only, never a shared one; `loralarm@.service` loads `/etc/loralarm/%i.env` and nothing else |
| 5 | **Unknown-device handling is not just log noise.** `Engine.on_uplink` runs the full alarm pipeline for a device missing from the config, using the *default* ntfy topic (and Pushover if `defaults` carries it). With every instance on `application/+/…`, house A's alarms would be delivered to house B's default channels and vice versa — a real cross-house leak, from the first day two instances share a broker | The per-instance uplink filter (#1) is therefore a **hard prerequisite for running two instances**, including on the *existing* instance (which then needs `LORALARM_UP_TOPIC` for its `LARM` and `SUBLARM` applications, so `--up-topic` accepts a comma-separated list). Keep the "device X is not in the config" warning: with filters in place it again only means a device was added in ChirpStack but forgotten in that house's `devices.json` |

No change needed for VAPID, web sessions (cookies are per hostname), watchdog
(each instance has its own and alarms to its own channels — desirable
failure isolation), or the SQLite schema (one file per house instead of an
`org` column).

## 4. Target deployment layout

### Sketch: the instances on the server

The whole multi-instance model on one page, drawn with the three example
houses of `../houses/` so every line is real rather than a placeholder
(villa = the existing instance, stugen = the organisation, hamn = the
minimal device-only house without `--web`):

```text
 YOUR DEV MACHINE (this repo)
 ┌───────────────────────────────────────────────────────────────────────────┐
 │ server/python             ── deploy.sh <lxc> [house] ─────▶ the ONE shared │
 │ server/houses/<house>/    ── push-config.sh (planned) ───▶ /etc/loralarm…  │
 │ server/deploy/            (this plan, unit, scripts, mosquitto.acl.example) │
 └───────────────────────────────────────────────────────────────────────────┘
                                        │ code sync, config push, gated restart
                                        ▼
 ┌────────────────── LXC — ONE SHARED CODE TREE, N INSTANCES ─────────────────┐
 │ /opt/loralarm/python + web + .venv     shared code, read-only instances   │
 │ loralarm-health.timer (P4) → operator Pushover/ntfy  ·  monitor.env        │
 │                                                                            │
 │ (1) loralarm.service      EXISTING house (villa) — legacy, untouched      │
 │     OS user loralarm · client-id loralarm-service · broker user loralarm      │
 │     flat files: /etc/loralarm/{devices.json,loralarm.env,mqtt.pass}        │
 │                  /var/lib/loralarm/loralarm.db                             │
 │     up: application/LARM/…,application/SUBLARM/…   (the P2 env line)      │
 │     cmd: loralarm/down/+ (legacy, stays)                                   │
 │     --web 0.0.0.0:8080 → tunnel villa.<domain>   alarms → hemmets kanaler│
 │                                                                            │
 │ (2) loralarm@stugen.service              %i = stugen (template unit)       │
 │     OS user loralarm-stugen · client-id loralarm-stugen · user stugen      │
 │     /etc/loralarm/stugen/devices.json + stugen.env / stugen.mqttpass       │
 │     /var/lib/loralarm/stugen/loralarm.db                                   │
 │     up: application/STUGEN/…  ·  cmd: loralarm/stugen/down/+               │
 │     --web 127.0.0.1:8082 → tunnel stugen.<domain>                           │
 │     alarms → the organisation's Pushover + ntfy/stugen                        │
 │                                                                            │
 │ (3) loralarm@hamn.service                minimal — NO PWA (--web dropped)   │
 │     OS user loralarm-hamn · client-id loralarm-hamn · user hamn            │
 │     /etc/loralarm/hamn/devices.json + hamn.env / hamn.mqttpass             │
 │     /var/lib/loralarm/hamn/loralarm.db                                     │
 │     up: application/HAMN/…  ·  cmd: loralarm/hamn/down/+                   │
 │     no port, no tunnel · alarms → klubbens ntfy/hamnpiren + Pushover      │
 └───────┬──────────────────────┬─────────────────────┬───────────────────────┘
         │ one MQTT conn each   │                     │        ntfy (all houses)
         ▼                      ▼                     ▼
 ┌───────────────────── LORA BOX (192.0.2.26) ──────────────────────────────┐
 │ Mosquitto: ACL per user — loralarm → LARM+SUBLARM · stugen → STUGEN ·         │
 │            hamn → HAMN  (server/deploy/mosquitto.acl.example)              │
 │ ChirpStack: org "villa" → apps LARM + SUBLARM                              │
 │             org "associationen" → app STUGEN    gateways shared,          │
 │             org "the club" → app HAMN          device profiles per org   │
 └────────────────────────────────────────────────────────────────────────────┘
```

Read it together with §2: everything left inside the LXC box except the
`/opt` tree and the health timer is per-house; everything below the first
line of each instance is what `%i` expands to. `(1)` shows why the parallel
path exists — none of its files move, none of its flags change. `(3)` shows
the floor: a house that is only MQTT → alarms → ntfy/Pushover still needs
the full isolation set (own user, env, db, topics, ACL) but nothing else.

### Sketch: the data flow, gateway → PWA

The same journey horizontally, in the four scenarios a house actually
lives through. This is the *deployment* view — one level above the
engine-internal pipeline in `../python/ARCHITECTURE.md` §3. Stations
`(1)`–`(7)` are shared with the sketch above; hamn's flows are A and D
only (no `--web`, so B/C do not exist there — a feature, for a
device-only house).

```text
 STATIONS (left → right; radio side on the lora box, instances on the LXC)

  (1) sensor          (3) ChirpStack org → app          (5) loralarm@<house>
  (2) gateway(s)          codec → values, published        match --up-topic → frame
      shared by all       as JSON on MQTT                 detectors → AlarmTracker
      houses          (4) Mosquitto:                      renderer (house's texts)
                          ACL per broker user =              dispatcher: one worker
                          the TENANT boundary               per channel, retry
                                                      (6) ntfy · Pushover · webpush → (7) 📱


 A · UPLINK — stugen's water leak. Identical shape for every house, every alarm kind.

   e8e1e100077cc01 ──LoRa──▶ (2) shared gateway(s) ──▶ (3) org associationen
   "vatten-disk", probe wet                          app STUGEN · codec TBWL100
                                                    → frame values as JSON
        (4) publishes application/STUGEN/device/e8e1…/event/up
        ── ACL: user stugen reads only this house's apps──▶ (5) loralarm@stugen
              up-topic match → detector fires water_leak (once)
              renderer: "💧 VATTENLÄCKA i vatten-disk" → dispatcher
        ──▶ (6) ntfy/stugen + Pushover + webpush ──▶ (7) 📱 carol, dave, erin
   [villa: the same walk with user loralarm, the LARM+SUBLARM app pair and per-device
    ntfy topics stands in for (3)/(4)/(5)/(6) — everything else identical]


 B · PWA READ — carol opens the status page. No radio. villa: same via :8080 (LAN/tunnel).

   📱 ──HTTPS──▶ tunnel stugen.<domain> ──▶ 127.0.0.1:8082 = --web of loralarm@stugen
       cookie + VAPID claims are per hostname (own port, own keypair)
                login with her WEB token → she sees devices of her groups
   (stuga — not forradet), live values + event history from THE HOUSE's SQLite
                she subscribes to webpush in the PWA → pushed items ride path (6)→(7),
   for THIS house's VAPID key only. web_users/groups never leave devices.json.


 C · DOWNLINK — the reverse direction: phone/CLI → device. Always via the house's instance.

   PWA snooze/disarm ──in-app──▶ (5) loralarm@stugen webapp ─┐
   CLI / mosquitto_pub to loralarm/stugen/down/<dev-or-name> ─┤ on_dl_command
   (ACL-stugen — write) on the house's command topic         │ (resolves <dev> in ITS
        (5) publishes on its own broker session:             ▼  OWN devices.json —
        application/STUGEN/device/<eui>/command/down            cross-house = error)
        ── ACL write──▶ (4) ──▶ (3) ChirpStack enqueue ──▶ (2) gateway ──LoRa──▶ (1) device
        ack/settings echo returns with the NEXT uplink, i.e. path A.
        Also automatic, no human in the loop: an uplink that disagrees with the
        configured threshold/frequency/duration reuses the exact same publish.


 D · NO RADIO AT ALL — the paths that never touch a gateway

   watchdog: (5) Engine.tick on the instance ▶ no uplink within watchdog_hours ▶
             "stale" alarm through the same dispatcher as A ("📡 {name}: …")
   health:   loralarm-health.timer on the LXC ▶ systemctl is-active + GET
             /api/health per instance ▶ the OPERATOR's Pushover/ntfy — a watchdog
             cannot report its own process being dead (§9 Q7)
```

Which isolation element guards which flow (§7 in one row each):

| Scenario | What keeps it inside one house |
|---|---|
| A uplink | instance `--up-topic` (code layer) + Mosquitto ACL read (boundary); renderer/dispatcher use only that house's devices.json |
| B PWA | own tunnel hostname + port (cookies, VAPID per keypair) + web_users/groups live in that house's devices.json only |
| C downlink | house-prefixed `--dl-topic` + ACL readwrite on it; `application_id` per device keeps the publish in the house's app |
| D internal | own SQLite (watchdog sees only this house's last frames); health timer alerts the operator, in whose interest all houses lie |

### Filesystem

```
/opt/loralarm/python/            # shared code (deploy.sh, unchanged)
/opt/loralarm/web/               # shared PWA static
/opt/loralarm/.venv/             # shared venv
/etc/loralarm/<house>/devices.json     # 640 loralarm-<house>:loralarm-<house>
/etc/loralarm/<house>.env              # 640 root:loralarm-<house> (incl. LORALARM_MQTT_USER)
/etc/loralarm/<house>.mqttpass         # 640 root:loralarm-<house>  (pass file as today)
/var/lib/loralarm/<house>/loralarm.db  # per-house event log, owned by loralarm-<house>
/etc/loralarm/monitor.env              # 640 root:loralarm (operator Pushover/ntfy for the health monitor)
```

### systemd template unit `loralarm@.service`

Adapted from today's `loralarm.service`; hardening block carried over
unchanged. `%i` (instance = house slug) is used in every tenant path:

```ini
[Unit]
Description=LoRaLarm alarm service for %i (MQTT -> alarms -> ntfy/Pushover + PWA)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=loralarm-%i
Group=loralarm-%i
WorkingDirectory=/opt/loralarm/python
EnvironmentFile=/etc/loralarm/%i.env

ExecStart=/opt/loralarm/.venv/bin/python3 -m loralarm \
    --mqtt ${LORALARM_MQTT_HOST} \
    --client-id loralarm-%i \
    --config /etc/loralarm/%i/devices.json \
    --pass-file /etc/loralarm/%i.mqttpass \
    --db /var/lib/loralarm/%i/loralarm.db \
    --dl-topic loralarm/%i/down/+ \
    --ntfy-url ${LORALARM_NTFY_URL} \
    --web --web-host 127.0.0.1 --web-port ${LORALARM_WEB_PORT} \
    --static /opt/loralarm/web

Restart=always
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=-/var/lib/loralarm/%i
ReadOnlyPaths=/opt/loralarm
ProtectKernelTunables=true
ProtectControlGroups=true
RestrictSUIDSGID=true

[Install]
WantedBy=multi-user.target
```

Decisions embedded here, all revisable at review:

- **Web binds 127.0.0.1 only** — the PWA is reached via the tunnel (per-house
  hostname → `localhost:<port>`), so LAN exposure shrinks from "all ports on
  0.0.0.0" to one local socket per house. If direct LAN access is still
  wanted, keep `--web-host 0.0.0.0` per instance. HTTPS-only reachability is
  also why the unit drops `--web-insecure-cookie` (§9 Q8): new houses get
  secure cookies; the existing instance keeps today's flags until the
  optional Phase 2 conversion.
- **MQTT host/port/ntfy URL move from unit to env**, so a house on another
  broker someday is a config edit, not a unit edit.
- **No `$(cat ...)` in systemd units.** The service already reads
  `LORALARM_MQTT_USER`, `LORALARM_UP_TOPIC` (new), `LORALARM_WEB_PORT`,
  `LORALARM_NTFY_URL`/`_TOKEN` from the environment, so the user and up-topic
  live in `<house>.env`; only the password stays a `--pass-file`. The
  `-` prefix on `ReadWritePaths` keeps the unit startable if the lib dir is
  missing (the service then fails on the DB path with a clear error instead
  of a mount-namespace failure).
- **Per-house OS user** (`User=loralarm-%i`, decided §9 Q6): each instance
  runs as `loralarm-<house>`, so a compromised instance cannot read another
  house's env file or DB — read isolation between instances is real, not
  just configuration. `add-house.sh` creates the user (system user, owner of
  that house's config/db files); the existing instance keeps the `loralarm`
  user, which no new instance shares.
- One house = one application is the default. A house with several ChirpStack
  applications (like the existing `LARM`/`SUBLARM` split) lists each one
  explicitly in a comma-separated `LORALARM_UP_TOPIC`. Never use a bare
  `application/+/…` for a house — the broker ACL (below) is the second layer.

### Broker and ChirpStack

One broker user per *new* house, with a Mosquitto ACL per user. (The existing
instance keeps `loralarm` untouched in the parallel path; its uplink scoping is
the env line from step P2, and `loralarm` is re-evaluated only if Phase 2 is ever
done. Check the preflight findings from P0 before granting the new user
anything — global `pattern` ACL lines would override the block below.)

```
user <house>       # one of these blocks per new house
topic read application/<cs-app-id>/device/+/event/#
topic write application/<cs-app-id>/device/+/command/down
topic readwrite loralarm/<house>/down/#
```

ChirpStack is natively multi-tenant: **one organisation per house**, its
application(s) and devices inside it. House admins may get ChirpStack
organisation logins without seeing anyone else's devices; the loralarm
service account only needs access via the broker, not the web UI.

### PWA / tunnel

Each *new* house gets its own hostname on the existing Cloudflare tunnel
(`stugen.example.org` → `localhost:8082`, the next house `:8083`, ...).
Cookies and VAPID are per hostname already; nothing in the PWA changes. The
existing house keeps today's tunnel hostname and port — the parallel path (§6)
never reconfigures its ingress.

## 5. Deployment scripts

| Script | Change |
|---|---|
| `install.sh` | Installs `loralarm@.service` (template) *in addition to* the existing `loralarm.service` on the current host (parallel path, §6); on a fresh host it installs both equally. No house dirs by default |
| new `add-house.sh <house> <cs-app-id> <web-port>` | Creates the OS user `loralarm-<house>`, `/etc/loralarm/<house>/` (owned by it), env skeleton from `loralarm.env.example`, lib dir, prints the manual checklist (broker user + ACL, ChirpStack org/app, tunnel hostname, fill secrets, `systemctl enable --now loralarm@<house>`) |
| `deploy.sh <host> [house]` | rsync unchanged (one shared code tree); with `<house>`, restart only `loralarm@<house>` after gating on `systemctl is-active` and the journal's "subscribed to" line — never touching the others unless asked; without, restart `loralarm` (existing) then the template instances one at a time with the same gate, stopping at the first failure (that is what makes "canary" real) |
| per-house `devices.json` delivery | Not covered by `deploy.sh` (it excludes `devices.json`). The master lives in `server/houses/<house>/devices.json` (secrets only as `${ENV}` — see `server/houses/README.md`, which also contains three worked example bundles: legacy `villa`, organisation `stugen`, minimal `hamn`); add a `push-config.sh <host> <house>` that copies it to the host and triggers the existing config reload |
| new `loralarm-health.timer` + check script | Required, not a nicety (§9 Q7): on the LXC, `systemctl is-active loralarm loralarm@*` plus `GET /api/health` per instance; any failure → operator Pushover + operator ntfy topic. Credentials in `/etc/loralarm/monitor.env` (operator's, no house secrets). Plus an external dead-man heartbeat — the timer dies with the LXC. Alerting *before* house #2's devices go live |
| `loralarm-service-deployment-guide.md` | Add a "Second house" section pointing here; the first-install flow becomes `install.sh` + `add-house.sh villa ...` |
| `loralarm.env.example` | Add `LORALARM_UP_TOPIC`, `LORALARM_WEB_PORT`, `LORALARM_MQTT_HOST` |

Single LXC versus one container per house: **one LXC** is the plan. The code
tree and venv are shared and disk/backup are per-house files anyway. RAM per
instance (stdlib core, one MQTT connection, FastAPI/uvicorn) is expected to be
small but **must be measured** (RSS of the running villa instance) before the
~10-house estimate in §8 is trusted.
Revisit per-house containers if CPU contention from per-request web traffic
(not uplinks) ever appears.

## 6. Rollout phases

Each phase is independently shippable; parity in the ARCHITECTURE.md sense
(no behaviour change for existing houses) must hold through phase 3.

### Chosen path: new house in parallel with the existing instance

The existing `loralarm.service` (client-id `loralarm-service`, port 8080,
`/etc/loralarm/devices.json`, `/var/lib/loralarm/loralarm.db`, broker user
`loralarm`) is **left as it is**: no rename, no data move, no new bind address.
Only the new house uses the template layout. Phase 2's conversion of house #1
becomes optional and later (renumbered below as "Phase 2 — optional").
Collisions checked: client-ids differ, `loralarm/down/+` does not match
`loralarm/<house>/down/+`, the new web port differs, and `loralarm.service` /
`loralarm@.service` are separate units.

Order matters; each step has an exit check, and the new house's devices are
registered in ChirpStack **last**:

| Step | Do | Exit check |
|---|---|---|
| P0 Preflight (read-only) | Pick the slug. Note the ChirpStack application ids of `LARM`/`SUBLARM` (existing) and the new one. Read the Mosquitto config on the lora box: is an `acl_file` in use, does it contain global `pattern` lines (those would also grant the new user everything), what may `loralarm` do (other clients may share it, so do not restrict it). Free web port. RSS of the running instance. | Written down; no changes made |
| P1 Code (Phase 1) | `--up-topic` / `LORALARM_UP_TOPIC`, comma-separated list allowed, empty rejected, unset = today's behaviour; tests | Test suite green; default path byte-identical |
| P2 Isolate the existing instance | Deploy P1 code; set `LORALARM_UP_TOPIC=application/<LARM>/device/+/event/up,application/<SUBLARM>/device/+/event/up` in `/etc/loralarm/loralarm.env`; restart `loralarm` once (low-activity window, same as any restart) | Journal "subscribed to …" shows both topics; every existing device still uplinks (all fPorts); nothing else changed |
| P3 Broker | Create broker user `<house>` and its ACL (read its application's `event/#`, write its `command/down`, readwrite `loralarm/<house>/down/#`); if the ACL layout allows, also add a deny-by-default for it | `mosquitto_sub -u <house>` receives only its own application; cannot read `LARM`/`SUBLARM` |
| P4 Host scaffolding | Add `loralarm@.service`, `add-house.sh`, the health monitor (`loralarm-health.timer` + check script + `/etc/loralarm/monitor.env`); `install.sh` installs the template *in addition* to the old unit; `deploy.sh` restarts `loralarm` and, when given a house, `loralarm@<house>` (never touches the other unless asked) | `systemctl list-unit-files 'loralarm*'` shows both + the health timer; old service untouched (`ActiveEnterTimestamp` unchanged) |
| P5 Start the new instance empty | `add-house.sh <house> <cs-app-id> <port>`, fill env (`LORALARM_UP_TOPIC`, MQTT user, Pushover/ntfy, tokens, own VAPID keypair), minimal `devices.json` (one test device), `enable --now loralarm@<house>`, tunnel hostname → `localhost:<port>` | Subscription line shows only its own topic; PWA login on the new hostname works; test alarm reaches only the new house's channels |
| P6 Register devices | In ChirpStack create organisation/application/device profiles/devices; add them to the house's `devices.json` | The acceptance gates listed under Phase 3 step 5 |

Rollback at any step: `systemctl disable --now loralarm@<house>`, remove the
broker user, revert the one env line in the old `loralarm.env` and restart
once. The old instance's data and config were never moved.

### Phase 1 — code: uplink topic filter

- Add `--up-topic` (argparse default from `LORALARM_UP_TOPIC`, else
  `application/+/device/+/event/up`; comma-separated list allowed, each
  entry stripped; empty value or empty entry rejected) through
  `mqttclient.build_client`. Update the other `TOPIC_UP` users: the alias at
  `service.py:51`, the `--mqtt` help text (`service.py:783`) and `replay.py`'s
  help text.
- Unit tests: default subscription unchanged; explicit topic subscribed and
  dispatched through the same callback (`topic_matches` already abstracts
  filters); empty value rejected.
- Manual check: subscribe with a per-application topic on the lora box,
  confirm every uplink of the house's devices still arrives (all fPorts).
- Zero-risk deploy: can go out to the existing instance *unset* — it must not
  change anything.

### Phase 2 — optional, later: convert house #1 to the template layout

Not needed for the parallel path above; only if a single uniform layout is
worth one more cutover. (Scaffolding — template unit, `add-house.sh`,
`deploy.sh` argument — is delivered in step P4.)

Layout moves; the following **are** behaviour changes and are listed so they
are done knowingly (each can be deferred by keeping today's value in the
house's env/unit until house #2 forces it):

| Changes | From → to | Effect |
|---|---|---|
| Web bind | `0.0.0.0:8080` → `127.0.0.1:<port>` | LAN clients using `http://<lxc>:8080` stop working; tunnel hostname must point at the new port |
| MQTT client-id | `loralarm-service` → `loralarm-villa` | New persistent session: uplinks during the cutover are not queued; the **old session stays on Mosquitto and queues every uplink** until `max_queued_messages` — remove it (connect once as `loralarm-service` with clean session, or restart the broker with the session cleared) |
| Downlink topic | `loralarm/down/+` → `loralarm/villa/down/+` | Any external publisher on the old topic must be updated |
| Broker user | `loralarm` → `villa` | ACL must exist before the switch |

Keep house #1's **tunnel hostname and VAPID keypair** unchanged: web-push
subscriptions are bound to the application server key, and changing either
invalidates every installed PWA's push registration.

Migration checklist (its own section in the deployment guide):

1. Prepare without touching the running service: `add-house.sh villa ...`,
   copy `devices.json`/env/pass into `/etc/loralarm/villa*`, broker user + ACL,
   verify with `mosquitto_sub -u villa`.
2. Low-activity window; `systemctl stop loralarm`.
3. Move `loralarm.db` **together with** `loralarm.db-wal` and
   `loralarm.db-shm` (if present) into `/var/lib/loralarm/villa/`; `chown`.
4. `daemon-reload`, `enable --now loralarm@villa`, disable (do not delete)
   `loralarm.service`.
5. Verify: subscription line in the journal, a test uplink, a PWA login, a
   test alarm to the real channels; clear the old broker session.

Rollback (keep for at least a week): `systemctl disable --now
loralarm@villa`, move the DB files back, `enable --now loralarm`. The old
`loralarm.service`, `/etc/loralarm/devices.json` and `loralarm.env` stay in
place until rollback is no longer needed. Note that any events recorded by
`loralarm@villa` since cutover are in the *new* DB and are lost on rollback
unless the DB is copied back.

### Phase 3 — house #2 go-live (the first real tenant)

The concrete run of the P0–P6 table above for the house named `stugen`
(checklist extends `add-house.sh` output, in order):

1. ChirpStack: new organisation, new application, devices registered;
   device profiles and codecs (`server/chirpstack/codecs/`) are
   *tenant-scoped* in ChirpStack v4 — recreate them in the new organisation;
   decide whether gateways are shared across tenants or assigned to one.
2. Broker: user + ACL for `stugen` (its application id only).
3. Host: `add-house.sh stugen <cs-app-id> 8082`, fill `stugen.env`
   (`LORALARM_UP_TOPIC=application/<cs-app-id>/device/+/event/up`, Pushover,
   web tokens, VAPID second keypair), write `stugen/devices.json` (only its
   devices; its own `defaults` and Swedish texts — `devices.example.json` is
   the per-house template now, not a kitchen-sink file).
4. Tunnel hostname → `localhost:8082`; PWA invite tokens to the new users.
5. Verify isolation — the acceptance gates for the whole plan:
   - villa's journal shows *no* stugen uplinks and *no* "device not in the
     config" lines for stugen devEUIs, and vice versa;
   - a stugen watchdog test alarm notifies only stugen channels; villa silent;
   - PWA: stugen user sees only stugen devices (their `web_users` live in
     `stugen/devices.json`); villa admin sees nothing of stugen even with
     `role: admin` — the point of the split;
   - `mosquitto_sub` as the stugen user cannot read villa's application topics.
6. First real deployment cycle: `deploy.sh <host> stugen` (canary) then the
   rest (gated as in §5: stop at the first instance that is not healthy).

### Phase 4 — ops niceties (optional)

- The instance health monitor is deliberately *not* here: it is built with
  the scaffolding (P4) and must be alerting before house #2's devices go
  live (§9 Q7) — instance watchdogs cannot report their own process being
  dead, and a dead instance means silent alarms for that house.
- Backup note in the guide: `/var/lib/loralarm/*/` and `/etc/loralarm/` are
  the complete per-house state; per-house restore is a directory copy.
- If houses multiply past ~5–10, a small status page (which instances are
  up, last event per house) before anything fancier.

## 7. Security and tenant-isolation review

- **Broker ACLs are the tenant boundary on the wire.** The client-id fix (§3)
  and per-house `--up-topic` reduce *accidental* cross-traffic, but only ACLs
  make isolation *enforceable*: each instance's MQTT user may read only its
  application's up events and may write only its application's command topic
  plus its own `loralarm/<house>/down/+`.
- **Secrets**: a house's env file and its users' tokens live only in
  `/etc/loralarm/<house>...`; `${ENV}` placeholders in that house's
  `devices.json` resolve against that house's env only. With per-house OS
  users (§9 Q6) this is a real read-isolation boundary between instances,
  not just configuration: a compromised `loralarm@<house>` process cannot
  read another house's env file or database. The existing instance's
  `loralarm` user owns none of the houses' files either. Fine for houses run
  by one trusted operator, and a boundary worth keeping even then.
- **ChirpStack UI**: house admins may be scoped to their organisation;
   the loralarm service never uses the ChirpStack API.
- **PWA**: separate hostnames → separate cookies, separate web-push VAPID
   claims, separate rate of compromise. If a house's invite token leaks,
   revoke that house's env line; other houses are untouched.
- **Data**: one SQLite file per house. House offboarding = stop the unit,
   archive `/etc/loralarm/<house>*` and `/var/lib/loralarm/<house>/`, delete
   ChirpStack org and broker user. No migration of anyone else's data.
- All existing systemd hardening carries into the template unit.
  `ReadWritePaths` narrows *writes* to the house's lib dir, and with per-house
  OS users the mode bits (640, `root:loralarm-<house>` on env/pass) close
  reading too.

## 8. Costs, limits, and when to stop scaling this way

- Per house, the operator carries: one file triplet, one broker user, one
   tunnel hostname, one systemd instance. Below roughly ten houses on one LXC
   this is cheaper than any shared alternative, because the failure domain,
   the backup unit and the trust boundary all coincide with the tenant.
- One shared code tree means every code deploy touches all houses;
   `deploy.sh <host> <house>` exists for canary ordering, not for pinning
   different versions per house (unsupported by design).
- Rethink (towards the multi-tenant `org` refactor, ARCHITECTURE.md §11
   style) opens when several are true: strangers sign up themselves; one
   shared PWA login domain is a product requirement; per-house branding /
   billing exists; ops overhead above is felt more sharply than one shared
   codebase's bugs-per-tenant risk. None of these apply to houses run by one
   trusted operator.

## 9. Decisions (2026-11-23) and the one remaining question

**Decided 2026-11-23:**
- Q1 one broker user per house. Q2 existing instance stays as is (parallel
  path, §6). Q3 ntfy unchanged for now. Q5 hostnames flexible. Q6 one OS user
  per house (`loralarm-<house>`; `add-house.sh` creates it; the existing
  instance keeps `loralarm`). Q8 secure cookies: the new houses run *without*
  `--web-insecure-cookie` (HTTPS tunnel only).
- Q7 two layers: each house's own watchdog → its own channels; an operator
  monitor on the LXC (`systemctl is-active` + `GET /api/health` per instance)
  → operator Pushover + operator ntfy topic, plus an external dead-man
  heartbeat. Built before house #2's devices go live.
- Q4 open (see below): a config-load warning for unknown action targets.
- Goal: maximum isolation per house, one admin for deploy/config/monitoring.

Original questions, kept for context:

1. **Broker users**: one per house (plan's assumption) — or keep one shared
   service user and rely on topics only? Plan says per house; the current
   `loralarm` user should disappear from the unit either way.
2. **House #1 renaming**: keep today's instance named after the house
   (`loralarm@villa`) as assumed here, or leave the existing single house on
   `loralarm.service` until #2 forces the conversion? Plan assumes rename in
   phase 2 for one consistent layout.
3. **ntfy**: topics are unguarded strings on the shared self-hosted instance;
   per-house topics are guessable. Acceptable now (LAN trust model), or add
   an ntfy access token per house right away? The service already supports it
   (`LORALARM_NTFY_TOKEN` in the house env); it requires ntfy auth + ACLs
   server-side and credentials in each subscribing client.
4. **The double-press relay action across houses** (`devices.example.json`
   "Button actions" targets any devEUI or configured name): a downlink to a
   *target* outside the house's devices would now fail at event time only
   (logged per event). Confirm cross-house action targets never happen, or
   add a config-load warning for unknown action targets (preferred).
5. **Tunnel hostnames**: naming scheme under which domain? (One wildcard
   cert per tunnel config, or per-host entries.)
6. **OS user per house**: keep one `loralarm` user for all instances
   (simple; configuration separation only, §7) or `User=loralarm-%i` with
   per-house file ownership (`add-house.sh` creates the user; real
   read-isolation between instances)? Needed only if any house is not run by
   the same trusted operator.
7. **Instance health timer timing**: keep in Phase 4 ("on pain") or move
   into Phase 2/3, since a dead instance means silent alarms for that house?
   Plan leans to *before house #2 goes live*, plus an external heartbeat
   (the timer dies with the LXC).
8. **`--web-insecure-cookie`**: once the PWA is reachable only through HTTPS
   tunnel hostnames, can the flag be dropped (secure cookies)? Check before
   Phase 2, since the bind to 127.0.0.1 removes the plain-HTTP LAN case.
