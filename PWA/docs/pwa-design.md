# LoRaLarm PWA — notification + status app (design brief)

Companion to the migration spec (`loralarm-migration-spec`). Working document for
implementing the PWA in VS Code with Mistral Vibe. The alarm service already fans out
alarm transitions to channels (ntfy, Pushover); this app becomes a **third channel**
plus the end-user frontend. The alarm *evaluation* logic does not change; the engine
gains a small number of hooks (see §5.1).

Reviewed against `server/python/loralarm/` (see §11 for the review log).

## 1. Goal

A PWA (installable web app) where each user selects which devices they want alarms
from, and receives native push notifications (Web Push / VAPID) on their phone. It also
shows the live fleet status (same data as the status page). Replaces ntfy/Pushover for
day-to-day use over time; Pushover stays as backstop until proven reliable.

**Non-goals:** user-configurable thresholds (device config stays in the service config
file), dashboards/history **including charts** (Grafana stays; the device view only
deep-links to it), admin UI (ChirpStack stays).

## 2. Architecture

```mermaid
flowchart TD
  MQ["Mosquitto"] --> PY["Alarm service (threaded: paho thread + main-thread watchdog, existing)"]
  PY -->|"alarm transition"| CH["Channel fan-out (Notifier)"]
  CH --> N["ntfy (automation channel)"]
  CH --> P["Pushover (backstop, keep until PWA proven)"]
  CH -->|"separate queue + worker"| W["Web Push (new)"]
  W -->|"outbound to FCM / APNs / Mozilla only"| PH["Phone service worker"]
  AP["PWA (static, served by FastAPI)"] --> SUB[("SQLite: users, device_mutes, push_endpoints, sessions")]
  AP --> API["/api/* (FastAPI in a uvicorn thread)"]
  AP --> ST["Status view: live banner + fleet table"]
  PH -->|"notification tap"| AP
  PH -->|"push ack"| API
  CF["Cloudflare Tunnel"] -->|"alarms.loralarm.org, HTTPS only"| AP
```

- **Threaded, not asyncio.** The existing service is threaded: `Engine.on_uplink` runs on
  the paho thread, `watchdog_tick` on the main thread, both under one `threading.Lock`;
  `Notifier` is stdlib-only with one worker thread. FastAPI therefore runs in a uvicorn
  **thread** and reads engine state through a lock-protected snapshot method
  (`Engine.snapshot()`), never by touching `Engine.devices` directly.
- **New dependencies** (today: `paho-mqtt` only): `fastapi`, `uvicorn`, `pywebpush`
  (blocking, pulls in `requests`/`cryptography`), `itsdangerous` or equivalent.
  Keep them optional (`requirements-web.txt`) so replay/tests/alarm-only deployments
  stay dependency-light.
- **Process isolation (decision needed, see §12).** One process is simplest, but a crash,
  memory blow-up or request flood in the public API would also stop alarm evaluation and
  the watchdog. Default recommendation: start in-process **with** hard limits (request
  size, per-user rate limit, no unbounded queries, API thread exceptions never propagate),
  and keep the web layer behind a narrow interface (`Engine.snapshot()`, `armed` store,
  `EventLog`) so it can be split into a second container sharing the SQLite file (WAL)
  without redesign.
- **Public path via Cloudflare Tunnel** (loralarm.org is already on Cloudflare Pages):
  `alarms.loralarm.org` → tunnel to blue-104. No open ports, TLS free. Service workers
  and push **require HTTPS**. Consider Cloudflare Access in front as a second layer;
  note that Cloudflare terminates TLS and can see fleet/alarm data (accept explicitly).
- **Alarms must not depend on the tunnel.** Web Push sending only needs *outbound*
  access to the push services. Tunnel down = no UI, **not** no alarms.
- **Data flows once:** the alarm state machine is unchanged; the fan-out gains a
  `webpush` branch (own queue/worker, §5.1) that queries subscriptions and pushes per
  device.

## 3. UX / subscription model

- **Users subscribe by device list, never by typing EUIs.** The app shows the fleet
  with toggles. devEUI is the join key under the hood. Fleet source: the ChirpStack
  registry cache **once it exists** (spec §7.2, README next-step #1 — still open);
  until then the fallback is config devices + `device_state` rows (`EventLog.known_devices()`).
- **Default follow state:** a new user follows **all** devices (opt out, not opt in),
  so a new device never alarms to nobody silently. Devices with zero followers show a
  warning in the app and a log line in the service.
- **Per-device arm/disarm (larm på/av):** every device has an `armed` state, global
  (not per-user). Off = **no notifications on any channel** (use case: service/bench
  work, vacation on a noisy sensor). Shown as a 🛡 chip on cards, full toggle on device
  detail. Exposed via `GET/PUT /api/devices/{eui}/armed`. Distinguish from the
  follow-toggle, which is per-user and only gates that user's push notifications.
  The settings view keeps both switches on the same row per device (`push` = this
  account, `larm` = everyone); arming is immediate, while switching larm off opens
  the snooze picker inline — that picker *is* the confirmation step, no dialog.
  Rules (this is the riskiest feature; it can silence frost/break-in alarms for everyone):
  - **Mechanism:** the engine keeps evaluating and logging transitions while disarmed;
    only notification fan-out is suppressed in `Engine._emit`. State and fire-once
    bookkeeping stay correct, no stale baseline on re-arm. Disarmed transitions are
    logged with `kind` as usual plus a `suppressed` marker in `detail`.
  - **Snooze, not permanent off:** disarm carries an expiry (preset 1 h / 8 h / 24 h, or
    "tills vidare" for anyone — roles do not change the options). Auto re-arm at expiry.
  - **On re-arm** with a condition still active: send a fresh notification.
  - **Watchdog** (`stale`) is still tracked while disarmed (shown in the UI, not notified).
  - **Everyone is told:** a push to all followers on disarm and on re-arm.
  - **Roles:** `role` per user in config; it only widens device visibility (`admin` sees
    every group). Every role may arm/disarm with the same options.
  - **Persistence:** SQLite (`device_armed`), **not** `devices.json` — config hot-reload
    must never reset or override it. Audit (who/when/expiry) in the events table:
    `kind="armed"`, user in `detail`, or add a `user` column.
  - Disarm needs a confirmation step in the UI.
- Notification permission prompt only after the user has picked devices
  (don't scare people with the prompt on first load).
- Minimal account model: invite-link per user (§5 Auth), session cookie, per-user device
  selection + push endpoints. Swedish UI.
- Notification tap deep-links to the device's status view; if the session has expired,
  redirect to login and keep the target.
- Status view: alarm banner (from service in-RAM state) + fleet table
  (last-seen, battery, alarm state). **No charts**; deep-link to Grafana for history.
  Stale ("ingen kontakt") counts as an active alarm and sorts with the problems.
- The alarm banners (active + recent pulse) can be **swept left to delete**:
  a red "Ta bort" is revealed and records a per-user dismissal
  (`POST /api/alarms/ack`). The badge — including the appbar count — stays
  gone across polls and reloads until the same kind of alarm fires again;
  the fleet cards keep showing the device's alarm state.

## 4. Data model (SQLite, same DB as the events table)

```sql
users            (id, name, token_hash, role, created_at, disabled)   -- invite token stored hashed
sessions         (id, user_id, created_at, expires_at, revoked)       -- server-side, revocable
device_mutes     (user_id, dev_eui)                                   -- devices a user muted (opt-out: default = follow all)
push_endpoints   (id, user_id, endpoint UNIQUE, p256dh, auth, ua, created_at,
                  last_success, fail_count)                           -- Web Push subscription
device_armed     (dev_eui PRIMARY KEY, armed, until, changed_by, changed_at)
webpush_log      (event_id, endpoint_id, status, http_code, ts)       -- endpoint_id, never the raw endpoint
push_ack         (event_id, endpoint_id, ts)                          -- written by the service worker ack
alarm_ack        (user_id, dev_eui, kind, acked_ts)                   -- per-user swipe-away dismissal of an alarm badge
```

- `EventLog` owns the single SQLite connection and lock; new tables go through that
  class (or share its lock). Enable WAL if the web side ever gets its own connection.
- Last reading per device (temp, battery V/%, RSSI/SNR, fCnt) is **not** kept by the
  engine today (`AlarmState` holds only `active`, `last_seen`, accel baseline). Add a
  small `last_reading` to `AlarmState`/`snapshot()` so the device view works without
  Influx. Fields the engine doesn't track are not shown.

## 5. Backend pieces

- **FastAPI routes** (same app as status page):
  - `GET /api/devices` — fleet (see §3 for the source) + last alarm state/reading
  - `GET/PUT /api/subscriptions` — the user's device set
  - `GET/PUT /api/devices/{eui}/armed` — arm state; PUT takes `armed` + `snooze` duration
  - `POST /api/push/subscribe`, `DELETE ...` — Web Push subscription register/remove
  - `POST /api/push/ack` — service-worker delivery receipt (§7)
  - `POST /api/alarms/ack` — per-user swipe-away dismissal of an alarm banner:
    hides the (device, kind) badge in `/api/state` (top of fleet + device view)
    until an alarm of that kind fires again; other users are not affected
  - `GET /api/state` — live banner, **plain polling** every 15–30 s. SSE is dropped:
    proxy buffering/idle timeouts through the tunnel make it unreliable.
  - `GET /api/gateways` — **admins only** (403 otherwise): the gateway surveillance
    of `server/python/loralarm/gateways.py` (`id`, `name`, `lost`, `last_seen`,
    `silent_s`). A lost gateway is never a device alarm: it is pushed to the admin
    accounts only and shown as an amber banner on the fleet view, and the device
    watchdog is paused while it lasts (see the service README).
  - static: `manifest.webmanifest`, `sw.js`, icons, the app itself
    — the server sends `no-cache` (ETag revalidation, cheap), but Cloudflare's
    Browser Cache TTL (4 h) overrides it for these extensions, so `index.html`
    must reference `app.js`/`styles.css`/`manifest.webmanifest` with a `?v=`
    query and the version bump on every change (index.html itself is served
    `cf-cache-status: DYNAMIC`, so a bumped `?v=` reaches every phone on the
    next open, edge cache included).
- **Web Push:** `pywebpush`, VAPID keypair (generate once with `python3 -m
  loralarm.vapid`, store in service config, gitignore the private key). On alarm
  transition: for each device, look up subscribed
  users → endpoints → send. Prune endpoints on 404/410; back off and retry on 429/5xx;
  track `fail_count`/`last_success` and drop endpoints that fail persistently.
- **Payload spec** (JSON, same Swedish text as `notify.message_text`):
  `{title, body, dev_eui, kind, active, event_id}`. Headers: `Urgency: high` for fire
  (Android Doze), lower for clear; a `TTL` of ~1 h (a fire push arriving 12 h later is
  noise); service worker `tag = dev_eui:kind` so a clear replaces its fire notification.
- **Fan-out change:** `Notifier._deliver` currently does ntfy then Pushover sequentially
  on one worker with retry backoff of 1/5/30 s per channel. Web Push **must not** share
  that worker: N slow endpoints would delay later ntfy/Pushover alarms. Give it its own
  queue + worker thread; enabled via config `channels: [ntfy, pushover, webpush]`.
- **Auth:** long random **invite token** (≥128 bit, stored hashed) is exchanged once for
  a **server-side session** (`sessions` table: revocable, expiring), set as
  `HttpOnly; Secure; SameSite=Lax` cookie. Every request resolves the session → user
  (disabled user = logged out immediately). Users are seeded from config (token + role)
  into SQLite; config is the single source of truth for who may exist. If short PINs are
  kept for convenience: per-user lockout after N failures, not per-IP.
  CSRF: all state-changing routes (esp. `PUT armed`) require a custom header/CSRF token
  and verify `Origin`.

### 5.1 Engine / Notifier changes required

Small, but not zero — the design is not "nothing changes":

1. `Engine._emit`: log the event **first** so its id exists, then call
   `notifier.notify(..., event_id)` (needed by `webpush_log`/`push_ack`). Skip fan-out
   when the device is disarmed (§3).
2. `Engine`: `armed` lookup (cached from SQLite, invalidated on PUT), snooze expiry
   check in the watchdog tick, re-arm notification.
3. `Engine.snapshot()`: lock-protected copy of devices/state/last reading for the API.
4. `AlarmState`: add `last_reading` and include it in `snapshot()`/`restore()`.
5. `Notifier`: webpush queue/worker, `channels` config, per-channel delivery logging.
6. `EventLog`: new tables, WAL, shared lock; optional `user` column.
7. ~~Pushover: critical kinds need priority 2~~ — REVISED (2026-11-12, supersedes
   this brief): Pushover stays 1 on fire / 0 on clear, **never** emergency 2
   (it re-sends every `retry` s until acknowledged in the app — unwanted for
   unattended alarms). See ARCHITECTURE.md §12.6.

## 6. Frontend pieces (PWA)

- Static HTML/JS (no framework needed; the status page already goes HTMX/plain-fetch).
  `manifest.webmanifest`: name, icons (192/512), display: standalone, theme color.
- **`sw.js`:** `push` event handler → **always** `showNotification(...)` (iOS revokes the
  subscription if a push shows nothing) with `tag`, `data: {dev_eui, event_id}`; also
  `fetch('/api/push/ack?id=…')` so delivery is measurable; `notificationclick` →
  focus/open the app at the device view (login redirect keeps the target).
- **Logout** deletes this device's push endpoint, so a second user on a shared phone
  does not inherit the first user's alarms.
- Subscribe flow: `Notification.requestPermission()` → `pushManager.subscribe(...)` →
  POST endpoint + keys to `/api/push/subscribe`.
- iOS requirement: PWA must be **installed to home screen** before push permission is
  available (iOS 16.4+). Show an in-app install hint for iOS users.
- Keep it small: two views (fleet/status, device detail), one settings view (device
  toggles + push state).

## 7. Delivery reliability (why Pushover stays for now)

| | ntfy | Pushover | Web Push in PWA |
|---|---|---|---|
| Android | app/PWA | great | works without install |
| iOS | app | great (APNs) | needs home-screen install; less battle-tested |
| Cost | done | done (one-time ~$5) | build + VAPID + tunnel |

Web Push cannot match Pushover for critical alarms: no emergency priority, no
retry-until-acknowledged, and it respects iOS Focus / Do Not Disturb.

Plan: run all three channels in parallel; compare delivery over a month of real
alarms; then decide per-channel retirement. **Metric:** a push-service 201 does not mean
the phone got it — count `push_ack` rows per `event_id` vs. sent. Retiring a channel =
removing it from `channels` in config, nothing else — **except** that Pushover stays
as the backstop for critical kinds (temp/frost, motion/tilt, circuit) indefinitely
(at priority 1, see §5.1 #7); only ntfy and non-critical kinds are candidates for
retirement.

## 8. Shortcut alternative (evaluate before building)

Self-hosted ntfy already ships a PWA with web push and per-topic subscriptions.
Publishing one topic per device (already the pattern) gives device-following UX for
free. Trade-offs: generic UI, iOS web-push limits identical, self-hosted web push
relays through ntfy.sh's gateway by default, no deep-link into our status page.
Decision: build the custom PWA for UX and control; keep ntfy for automation.

## 9. Implementation order

**Status (2026-11-13): steps 0–6 are code-complete and tested** (`tests/test_webapp.py`,
`test_webauth.py`, `test_webpush.py`, `test_armed.py` — need `requirements-web.txt`);
**the app has not run live yet** — no deployment (tunnel, blue-104), so step 7's
clock has not started. Shipped beyond this brief: group-based device visibility
(`web_users[].groups`, enforced by the API end to end), recent-alarm list
(event-mode pulse alarms shown once), silent clear notifications (`silent` in
`sw.js` instead of a lower `Urgency`), and an externally supplied
`vapid_public_key`.

0. ✅ Prerequisites: engine hooks from §5.1 (event-id-first `_emit`, `Engine.snapshot()`,
   `last_reading`, separate webpush worker skeleton); fleet source decided (§3).
1. ⏳ Go live on the **loralarm LXC (Proxmox)** — LAN first; Cloudflare Tunnel,
   HTTPS (optionally Access) afterwards. **This is the next step.** Also needs
   `requirements-web.txt` installed, a VAPID keypair (`python3 -m
   loralarm.vapid`, printed as env-file lines; `--check` verifies it), `tzdata`
   in slim images (§3 in the migration spec), and the
   service started with `--web --static ../../PWA/web`. Runbook for the
   container: [`server/deploy/README.md`](../../server/deploy/README.md).
   Public-go-live specifics: `cloudflared` (container or Proxmox host) →
   `127.0.0.1:8080`; remove `--web-insecure-cookie` from the unit so session
   cookies become `Secure` again; VAPID keys in `LORALARM_VAPID_PRIVATE_KEY` /
   `LORALARM_VAPID_PUBLIC_KEY` (commented in
   `server/deploy/loralarm.env.example`). Web Push sending only needs outbound
   HTTPS — tunnel down = no status page, never missing alarms.
2. ✅ FastAPI static serving + `/api/devices` + invite-token auth + sessions + CSRF.
3. ✅ Web Push: VAPID keys, `/api/push/subscribe`, fan-out branch, `sw.js` handler, ack.
4. ✅ Subscription UI: fleet list with toggles; per-user device_mutes (opt-out, so
   default = follow all).
5. ✅ Arm/disarm with snooze, roles, audit, notifications to followers (snooze
   presets 1/8/24 h or "tills vidare" for every role; re-arm works with the web side down).
6. ✅ Status views: banner + fleet table (status-page spec §9 applies to both surfaces).
7. ⏳ Delivery log + ack metric + 1 month parallel comparison with Pushover; then
   decision. The `webpush_log`/`push_ack` machinery is built; the month starts when
   the app is live.

## 10. Security notes

- Service must never be exposed raw: only via the tunnel with HTTPS; Mosquitto stays
  LAN-only; no inbound ports on the router.
- Push endpoints are secrets (anyone with them can push): store only, never log;
  `webpush_log` references `endpoint_id`, not the endpoint URL.
- VAPID private key in service config, not in git.
- Login: high-entropy invite tokens stored hashed; revocable server-side sessions;
  per-user lockout. Behind the tunnel the peer IP is Cloudflare's, so any per-IP
  limiting must use `CF-Connecting-IP`, trusted only from the tunnel.
- CSRF protection + `Origin` check on all state-changing routes.
- Disarm is a privileged, audited, time-limited action (§3).
- API hardening: request size limits, bounded queries, rate limits; API-thread failures
  must never affect the alarm path.

## 11. Review log (2026-11-11)

Findings from reviewing this brief and the mockup against the code, now folded into
the sections above: service is threaded not asyncio (§2); webpush needs its own worker
(§5); registry cache does not exist yet (§3); engine has no last-reading storage (§4);
`armed` needs mechanism/snooze/roles/persistence (§3); `_emit` logs the event after
notifying, so no event id for the delivery log (§5.1); PIN/cookie auth weaknesses (§5,
§10); SSE dropped (§5); delivery metric via ack (§7); Pushover priority 2 stays for
critical kinds (§7); mockup inconsistencies fixed (see mockup).

## 12. Open decisions

- One process vs. separate web container (§2) — default: in-process with limits, keep
  the seam clean.
- Fleet source until the ChirpStack registry cache lands (§3).
- Roles: `admin` only widens device visibility (sees every group). Arm/disarm and its
  snooze options are the same for every role.
- Cloudflare Access in front of the tunnel: yes/no.
- Whether the `events` table gets a `user` column or the audit lives in `detail`.

## 13. Mobile UI v2 proposal (2026-11-21)

Visual review of the shipped PWA (390 px viewport, statuspanelsvy) with proposed
changes: [`pwa-mockup-v2.html`](pwa-mockup-v2.html), exported PNGs in
[`mockups/`](mockups/). Status quo is kept in `mockups/status-current.png`. Not yet
implemented; the older `pwa-mockup.html` predates the shipped UI.
