---
title: "Installation"
---

*Last updated 2026-12-20. The commands are written for Ubuntu Server 26.04 LTS and also work on 24.04 LTS. Tested in a VM – a mini-PC or a Raspberry Pi works just as well.*

## How the parts fit together

```
LoRa device → gateway → ChirpStack → Mosquitto → loralarm service → your phone
```

| Component | Role |
|---|---|
| [ChirpStack](https://www.chirpstack.io/) v4 | LoRaWAN network server: receives uplinks, decodes the payload and publishes it on MQTT |
| [Mosquitto](https://mosquitto.org/) | MQTT broker that ChirpStack and the loralarm service talk through |
| [loralarm service](https://github.com/tompatulpan/loralarm.org/tree/main/server/python) | Evaluates alarm rules, logs events to SQLite, sends notifications and handles downlinks |
| [ntfy](https://ntfy.sh/) | Push notifications to Android and desktop |
| [Pushover](https://pushover.net/) | Push notifications to iPhone – proprietary software (ntfy on iOS relies on ntfy.sh upstream and can be less reliable) |

Everything runs on the same machine. If you would rather not run your own network server, [The Things Stack](https://www.thethingsnetwork.org/) can replace steps 2–4. A hosted ChirpStack is a third option: providers such as [ChirpCloud](https://chirpcloud.co.uk/) run managed ChirpStack v4 with MQTT integration, so steps 2–4 move to the provider and the loralarm service (step 5) subscribes to their MQTT feed from your own machine. Check that the plan includes MQTT access with JSON payloads and allows downlinks.

This guide is a work in progress, not a complete hardened setup – treat the security notes below as general starting points, not a finished checklist.

## Automated setup (bash)

Most of the steps below can be run automatically on a fresh Ubuntu 24.04/26.04 or Debian 12/13 host or LXC container.

### Before you run the script (manual)

1. **A fresh machine** — Ubuntu 24.04/26.04 or Debian 12/13, with internet access (the script needs the apt repositories, GitHub and PyPI) and root or sudo access.
2. **Optional hardening** — on a machine you keep, create your own admin user with SSH keys first (step 1 below). Skip it on a throwaway LXC administered from the console; the script runs as root either way, and the service itself runs as the unprivileged `loralarm` user the script creates — not as your admin user and not as root.
3. **Three decisions** (defaults in parentheses):
   - `WEB_HOST` — where the web app listens (`127.0.0.1`, for a Cloudflare Tunnel on the same host). Run with `WEB_HOST=<lan-ip>` if the tunnel runs on another machine or you want direct LAN access. Plain HTTP is fine on your own trusted LAN — add HTTPS later with the tunnel in step 8 when you want push or access from outside; on untrusted networks, use the tunnel or a VPN from the start.
   - `GATEWAY_REGION` — the region prefix for the gateway bridge's MQTT topics (`eu868`). It must match your device profiles' region (e.g. `us915_0` for US915); the gateway's frames only reach ChirpStack when the prefixes match.
   - `SKIP_NTFY=1` — leave ntfy out (default: ntfy is installed).
4. **Have ready for the steps after the script** — your devices' DevEUI/AppKey, a Pushover account with keys, and the domain names for the HTTPS tunnel.

```bash
sudo apt update && sudo apt install -y git
sudo git clone https://github.com/tompatulpan/loralarm.org.git /opt/loralarm/loralarm.org
sudo bash /opt/loralarm/loralarm.org/server/deploy/setup.sh
```

The script is idempotent (safe to re-run) and takes care of: base packages, the ChirpStack and ntfy apt repositories, the PostgreSQL role and database with a generated password (kept in `/etc/loralarm/setup-secrets.env`, 600 root), the ChirpStack MQTT/JSON configuration, the gateway bridge's region-prefixed MQTT topics (`GATEWAY_REGION`, default `eu868` — must match your device-profile region), the `loralarm` user, the Python venv, config placeholders in `/etc/loralarm/` and a ready systemd unit. Two port choices to know about: the ChirpStack web UI is moved to port **8081** (the loralarm web app uses 8080), and the loralarm web app listens on `127.0.0.1` by default, which suits a Cloudflare Tunnel on the same host.

The parts that need your input cannot be automated — the script prints a checklist at the end: the ChirpStack admin password, application/device/profile and codec, your own `devices.json`, tokens and VAPID keys, the gateway and the HTTPS tunnel. The manual steps below remain the reference both for what the script does and for the parts it cannot do. Validated on a fresh Debian 13 LXC container with the current script (full install plus idempotent re-run, 2026-12-20; Ubuntu 24.04/26.04 still untested). If anything fails on your platform, the manual steps are the fallback.

## 1. The server

```bash
# as root
apt update && apt upgrade -y
adduser lora                  # pick your own user name
usermod -aG sudo lora
reboot
```

Then log in as the new user.

If you run `setup.sh` you can skip this step — the script runs directly as root on the fresh host. The user and reboot above are for the manual path below and for basic hardening (your own sudo user instead of root logins).

## 2. ChirpStack and Mosquitto

Short version of ChirpStack's [Debian/Ubuntu quickstart](https://www.chirpstack.io/docs/getting-started/debian-ubuntu.html):

```bash
sudo apt install mosquitto mosquitto-clients redis-server redis-tools postgresql gpg curl
```

```bash
sudo -u postgres psql
```

```sql
create role chirpstack with login password 'chirpstack';
create database chirpstack with owner chirpstack;
\c chirpstack
create extension pg_trgm;
\q
```

```bash
sudo mkdir -p /etc/apt/keyrings/
sudo sh -c 'curl -fsSL https://artifacts.chirpstack.io/packages/chirpstack.key \
    | gpg --dearmor > /etc/apt/keyrings/chirpstack.gpg'
```

`/etc/apt/sources.list.d/chirpstack.sources`:

```
Types: deb
URIs: https://artifacts.chirpstack.io/packages/4.x/deb
Suites: stable
Components: main
Signed-By: /etc/apt/keyrings/chirpstack.gpg
```

```bash
sudo apt update
sudo apt install chirpstack chirpstack-gateway-bridge
```

Point ChirpStack at Mosquitto. In v4 the section is called `[integration]` (singular). Also move the web UI off its default port 8080, which the loralarm web app uses (step 8):

```toml
# /etc/chirpstack/chirpstack.toml
[api]
  bind = "0.0.0.0:8081"

[integration]
  enabled = ["mqtt"]

  [integration.mqtt]
    server = "tcp://localhost:1883/"
    json = true
```

```bash
sudo systemctl enable --now mosquitto chirpstack
sudo systemctl restart chirpstack   # picks up the edited config if it was already running
sudo journalctl -u chirpstack -f
```

Open `http://<server-ip>:8081` and log in with `admin` / `admin` – change the password right away.

Use a strong password for the `chirpstack` database role as well (not `chirpstack` as in the example above), and reach the web UI through the VPN/tunnel or HTTPS rather than plain HTTP on an untrusted network.

If you change the database password you must also update `dsn` under `[postgresql]` in `/etc/chirpstack/chirpstack.toml` to `postgres://chirpstack:<password>@localhost/chirpstack?sslmode=disable` — otherwise ChirpStack cannot reach the database. (`setup.sh` does both automatically: generates a strong password into `/etc/loralarm/setup-secrets.env` and writes it into the DSN.)

## 3. Gateway

Two common setups:

**A. The gateway sends UDP to the server** (typical with stock firmware):

```toml
# /etc/chirpstack-gateway-bridge/chirpstack-gateway-bridge.toml
[backend]
  type = "semtech_udp"
  [backend.semtech_udp]
    udp_bind = "0.0.0.0:1700"

[integration.mqtt]
  event_topic_template = "eu868/gateway/{{ .GatewayID }}/event/{{ .EventType }}"
  command_topic_template = "eu868/gateway/{{ .GatewayID }}/command/#"
```

Configure the gateway to forward to the server's IP address on port 1700 (Semtech UDP packet forwarder). (`setup.sh` sets the topic templates above automatically from `GATEWAY_REGION`, default `eu868`.)

**B. The gateway runs the MQTT forwarder itself** (e.g. a gateway running ChirpStack Gateway OS): point it at the server's Mosquitto, using the same `eu868/gateway/#` topics. Mosquitto 2 only accepts local connections by default, so give the gateway its own authenticated listener, preferably on the VPN address (keep the local listener open for ChirpStack and the loralarm service):

```
# /etc/mosquitto/conf.d/gateway.conf
per_listener_settings true

listener 1883 localhost       # both IPv4 and IPv6 loopback (ChirpStack dials tcp://localhost:1883)
allow_anonymous true

listener 1883 10.8.0.1          # the server's VPN address
allow_anonymous false
password_file /etc/mosquitto/passwd
acl_file /etc/mosquitto/gateway.acl
```

```bash
sudo mosquitto_passwd -c /etc/mosquitto/passwd gateway
sudo systemctl restart mosquitto
```

Start WireGuard before Mosquitto — otherwise the VPN listener cannot bind its address.

Write the ACL for the `gateway` user from `server/deploy/mosquitto.acl.example` (the `user gateway` block at the end of the file).

Check that frames are arriving:

```bash
mosquitto_sub -t 'eu868/gateway/#' -v
```

### Security: protect the gateway link

The LoRaWAN payload is encrypted end to end between device and ChirpStack, but the link
from the gateway to the server is not: Semtech UDP (port 1700) and plain MQTT send
metadata and framed payloads in clear text. Recommended setup:

- **Run a VPN from the gateway to the server.** Many gateways can act as a VPN client
  (WireGuard or OpenVPN). Tunnel the gateway traffic to the server and forward UDP 1700
  or MQTT only inside the tunnel — then no gateway port needs to be open on the internet
  or trusted on the LAN.
- **Do not expose ChirpStack, Mosquitto or port 1700 directly to the internet.** If a VPN
  is not possible, use MQTT over TLS with username/password as a minimum, and firewall
  the ports so only the gateway and the service can reach them.
- **Restrict the command topics.** Downlinks can change device settings, so only the
  loralarm service (and you) may publish to `.../command/#` — see the ACL example in
  `server/deploy/mosquitto.acl.example`.
- **Harden the hosts:** SSH keys instead of passwords, automatic security updates, and
  change the default credentials on the gateway.

A VPN also gives you a private address plan for the gateways, which makes the firewall
rules and the ACLs above much simpler.

## 4. Application, device and codec

In ChirpStack, create *tenant* → *application* → *device-profile* → *device* (OTAA, with the DevEUI and AppKey from the device).

The device-profile name is what the loralarm service uses as the device `family` (step 5), so spell it exactly, e.g. `Dragino Switch LDS02`.

The codec turns the payload into measurements. Ready-made codecs for the tested devices live in [server/chirpstack/codecs](https://github.com/tompatulpan/loralarm.org/tree/main/server/chirpstack/codecs) – paste them into the device profile under *Codec*. See also [tested devices](/en/testadeenheter/).

```bash
# follow a device's uplinks live
mosquitto_sub -t 'application/+/device/+/event/up' -v
```

## 5. The loralarm service

```bash
sudo useradd -r -d /opt/loralarm -s /usr/sbin/nologin loralarm
sudo git clone https://github.com/tompatulpan/loralarm.org.git /opt/loralarm/loralarm.org
sudo chown -R loralarm:loralarm /opt/loralarm
sudo -H -u loralarm git config --global --add safe.directory /opt/loralarm/loralarm.org

cd /opt/loralarm/loralarm.org/server/python
sudo -u loralarm python3 -m venv .venv
sudo -u loralarm .venv/bin/pip install -r requirements.txt -r requirements-web.txt
```

The configuration is a single JSON file with one entry per device – start from `devices.example.json`:

```json
"devices": {
  "0102030405060708": {
    "name": "Front door",
    "family": "Dragino Switch LDS02",
    "ntfy_topic": "alarm-demo"
  }
}
```

Tokens and keys go in `/etc/loralarm/loralarm.env` (template: `server/deploy/loralarm.env.example`), never in git.

Keep `/etc/loralarm/loralarm.env` readable only by root and the `loralarm` group (`chmod 640`, owner `root:loralarm`). `mqtt.pass` only needs `600` owned by `loralarm` (that is how `setup.sh` creates it) — the service runs as `loralarm` and needs no root access.

```bash
sudo cp ../deploy/loralarm.service /etc/systemd/system/
# edit the unit first (see below) and create devices.json, mqtt.pass and the env file
sudo systemctl daemon-reload
sudo systemctl enable --now loralarm
journalctl -u loralarm -f     # "service running", then one line per uplink
```

If you ran `setup.sh` the unit is already written and enabled but not started — start it once `devices.json` and the tokens are filled in. For a manual install, edit `/etc/systemd/system/loralarm.service` before starting the service: the template assumes a different layout. Set `WorkingDirectory=/opt/loralarm/loralarm.org/server/python`, point `ExecStart` at `/opt/loralarm/loralarm.org/server/python/.venv/bin/python3`, change the address in `--mqtt` and `--ntfy-url` to your own server, set `--static` to `/opt/loralarm/loralarm.org/PWA/web`, set `--web-host` to `127.0.0.1` (or the LAN address, see step 8), drop `--web-insecure-cookie` unless you use plain HTTP on a LAN, and change `ReadOnlyPaths` to `/opt/loralarm`. Create `/etc/loralarm/devices.json` and `/etc/loralarm/mqtt.pass`, plus `/var/lib/loralarm` owned by `loralarm`.

More detail: [server/python/README.md](https://github.com/tompatulpan/loralarm.org/blob/main/server/python/README.md) and the deployment guide in `server/deploy/`.

## 6. ntfy

```bash
sudo mkdir -p /etc/apt/keyrings
sudo curl -L -o /etc/apt/keyrings/ntfy.gpg https://archive.ntfy.sh/apt/keyring.gpg
sudo apt install apt-transport-https
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/ntfy.gpg] https://archive.ntfy.sh/apt stable main" \
    | sudo tee /etc/apt/sources.list.d/ntfy.list
sudo apt update && sudo apt install ntfy
sudo systemctl enable --now ntfy
```

```yaml
# /etc/ntfy/server.yml
base-url: "https://ntfy.example.org"

# required for push on iOS: ntfy then relays via ntfy.sh
upstream-base-url: "https://ntfy.sh"
```

```bash
sudo systemctl restart ntfy
curl -d "Test from LoRaLarm" https://ntfy.example.org/alarm-demo
```

ntfy needs its own hostname (the PWA from step 8 uses another one), routed to ntfy's port in the tunnel config below.

Check which port ntfy listens on (`ss -tlnp | grep ntfy` — the Debian package defaults to port 80) and point the service's `--ntfy-url` at it; `setup.sh` detects the port automatically.

By default ntfy has no access control – anyone who can reach the server can publish to or subscribe to your topics. Enable authentication with ACLs (`auth-file` in `server.yml`), or keep ntfy reachable only through the VPN/tunnel.

The app and subscriptions: see [ntfy](/en/ntfy/).

## 7. Pushover

Create an account at [pushover.net](https://pushover.net/), register an application and put the keys in the environment file:

```
LORALARM_PUSHOVER_USER=<your user key>
LORALARM_PUSHOVER_TOKEN=<app token>
```

See [Pushover](/en/pushover/) for the phone app.

## 8. HTTPS and the PWA

The status page works over plain HTTP on your own LAN; browser push and install-to-home-screen need HTTPS. Add the tunnel when you want push or access from outside the LAN — the simplest path is a Cloudflare Tunnel to the service's port 8080. With cloudflared on the same host the service can stay on `127.0.0.1` (the `setup.sh` default); if the tunnel runs on another machine, bind the service to the server's LAN address with `--web-host <lan-ip>` (never `0.0.0.0`) and point the ingress at that address:

```yaml
# ~/.cloudflared/config.yml
tunnel: <tunnel-id>
credentials-file: /home/<user>/.cloudflared/<tunnel-id>.json

ingress:
  - hostname: alarm.example.org      # the PWA / status page
    service: http://127.0.0.1:8080
  - hostname: ntfy.example.org       # ntfy (check its port, step 6)
    service: http://127.0.0.1:80
  - service: http_status:404         # required catch-all, must be last
```

The ChirpStack UI (port 8081) is deliberately not routed here — add a third hostname pointing at `http://127.0.0.1:8081` if you want it behind the tunnel too.

Run the service with `--web --web-port 8080` (not 8081 – that is ChirpStack) and generate the push keys once:

```bash
cd /opt/loralarm/loralarm.org/server/python
sudo -u loralarm .venv/bin/python3 -m loralarm.vapid
# paste LORALARM_VAPID_* into /etc/loralarm/loralarm.env and restart the service
```

On iPhone: open the page in Safari → *Share* → *Add to Home Screen* → *Notifications* → enable push. A regular tab receives no push (iOS 16.4+).

Protect the status page too: create web users (`web_users` in `devices.json`, with tokens from `LORALARM_WEB_TOKEN_*` in the env file (one variable per user, see `loralarm.env.example`)) so the fleet status requires login – otherwise anyone who can reach the port can read it. Cloudflare Access in front of the tunnel is another option.

## Upgrading

```bash
cd /opt/loralarm/loralarm.org
sudo -H -u loralarm git pull --ff-only
sudo -u loralarm server/python/.venv/bin/pip install -r server/python/requirements.txt -r server/python/requirements-web.txt
sudo systemctl restart loralarm
```

`devices.json` and the database live outside git – never run `git clean -fdx` in this checkout.

Review what you pull (`git log` / `git diff`) or pin to a tagged release – an alarm system should not silently track `main`.

## Troubleshooting

- **No uplinks:** `journalctl -u chirpstack-gateway-bridge -u chirpstack -f` – do the gateway's server address and port match?
- **The service sends no alarms:** `journalctl -u loralarm` – the family name in `devices.json` must match a known family, otherwise nothing fires.
- **No notification:** `curl -d "test" https://ntfy.example.org/<topic>`; without `LORALARM_VAPID_*` every web push is dropped.
- **502 from the tunnel:** `ss -tlnp | grep 8080` – is the service listening (on the address cloudflared points at), and is port 8080 not taken by something else?

## Optional and legacy

- **Node-RED (legacy):** the first alarm flows were built in Node-RED and still work as a parallel path ([flows](https://codeberg.org/loralarm/node-red-applications)). The loralarm service does the same job today, so Node-RED is only needed if you want to build flows visually: `bash <(curl -sL https://raw.githubusercontent.com/node-red/linux-installers/master/deb/update-nodejs-and-nodered)` (Node-RED 5 with Node.js 24) – download and read the script first instead of piping curl straight to bash.
- **InfluxDB + Grafana:** the history dashboard is a work in progress and not finished – it will be documented here once it is.
- **Docker Compose instead of packages:** [ChirpStack's docker-compose](https://www.chirpstack.io/docs/getting-started/docker.html) brings up ChirpStack, Mosquitto, PostgreSQL and Redis in one go; upgrade with `docker compose pull`.
