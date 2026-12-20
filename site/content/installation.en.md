---
title: "Installation"
---

*Last updated 2026-12-06. The commands are written for Ubuntu Server 26.04 LTS and also work on 24.04 LTS. Tested in a VM – a mini-PC or a Raspberry Pi works just as well.*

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

Everything runs on the same machine. If you would rather not run your own network server, [The Things Stack](https://www.thethingsnetwork.org/) can replace steps 2–4.

## 1. The server

```bash
# as root
apt update && apt upgrade -y
adduser lora                  # pick your own user name
usermod -aG sudo lora
reboot
```

Then log in as the new user.

## 2. ChirpStack and Mosquitto

Short version of ChirpStack's [Debian/Ubuntu quickstart](https://www.chirpstack.io/docs/getting-started/debian-ubuntu.html):

```bash
sudo apt install mosquitto mosquitto-clients redis-server redis-tools postgresql gpg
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
sudo sh -c 'wget -q -O - https://artifacts.chirpstack.io/packages/chirpstack.key \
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

Point ChirpStack at Mosquitto. In v4 the section is called `[integration]` (singular):

```toml
# /etc/chirpstack/chirpstack.toml
[integration]
  enabled = ["mqtt"]

  [integration.mqtt]
    server = "tcp://localhost:1883/"
    json = true
```

```bash
sudo systemctl enable --now mosquitto chirpstack
sudo journalctl -u chirpstack -f
```

Open `http://<server-ip>:8080` and log in with `admin` / `admin` – change the password right away.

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

Configure the gateway to forward to the server's IP address on port 1700 (Semtech UDP packet forwarder).

**B. The gateway runs the MQTT forwarder itself** (e.g. a gateway running ChirpStack Gateway OS): point it at the server's Mosquitto, using the same `eu868/gateway/#` topics.

Check that frames are arriving:

```bash
mosquitto_sub -t 'eu868/gateway/#' -v
```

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
sudo useradd -r -s /usr/sbin/nologin loralarm
sudo git clone https://github.com/tompatulpan/loralarm.org.git /opt/loralarm/loralarm.org
sudo chown -R loralarm:loralarm /opt/loralarm/loralarm.org
sudo -u loralarm git config --global --add safe.directory /opt/loralarm/loralarm.org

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

```bash
sudo cp server/deploy/loralarm.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now loralarm
journalctl -u loralarm -f     # "service running", then one line per uplink
```

Before enabling the service, edit `/etc/systemd/system/loralarm.service`: the template assumes a different layout. Set `WorkingDirectory=/opt/loralarm/loralarm.org/server/python`, point `ExecStart` at `/opt/loralarm/loralarm.org/server/python/.venv/bin/python3`, change the address in `--mqtt` and `--ntfy-url` to your own server, set `--static` to `/opt/loralarm/loralarm.org/PWA/web`, and change `ReadOnlyPaths` to `/opt/loralarm`. Create `/etc/loralarm/devices.json` and `/etc/loralarm/mqtt.pass`, plus `/var/lib/loralarm` owned by `loralarm`.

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
base-url: "https://alarm.example.org"

# required for push on iOS: ntfy then relays via ntfy.sh
upstream-base-url: "https://ntfy.sh"
```

```bash
sudo systemctl restart ntfy
curl -d "Test from LoRaLarm" https://alarm.example.org/alarm-demo
```

The app and subscriptions: see [ntfy](/en/ntfy/).

## 7. Pushover

Create an account at [pushover.net](https://pushover.net/), register an application and put the keys in the environment file:

```
LORALARM_PUSHOVER_USER=<your user key>
LORALARM_PUSHOVER_TOKEN=<app token>
```

See [Pushover](/en/pushover/) for the phone app.

## 8. HTTPS and the PWA

The status page and browser push need HTTPS. The simplest path is a Cloudflare Tunnel to the service's port 8080:

```yaml
# ~/.cloudflared/config.yml
ingress:
  - hostname: alarm.example.org
    service: http://192.0.2.10:8080
```

Run the service with `--web --web-port 8080` and generate the push keys once:

```bash
cd /opt/loralarm/loralarm.org/server/python
sudo -u loralarm .venv/bin/python3 -m loralarm.vapid
# paste LORALARM_VAPID_* into /etc/loralarm/loralarm.env and restart the service
```

On iPhone: open the page in Safari → *Share* → *Add to Home Screen* → *Notifications* → enable push. A regular tab receives no push (iOS 16.4+).

## Upgrading

```bash
cd /opt/loralarm/loralarm.org
sudo -u loralarm git pull --ff-only
sudo -u loralarm .venv/bin/pip install -r server/python/requirements.txt -r server/python/requirements-web.txt
sudo systemctl restart loralarm
```

`devices.json` and the database live outside git – never run `git clean -fdx` in this checkout.

## Troubleshooting

- **No uplinks:** `journalctl -u chirpstack-gateway-bridge -u chirpstack -f` – do the gateway's server address and port match?
- **The service sends no alarms:** `journalctl -u loralarm` – the family name in `devices.json` must match a known family, otherwise nothing fires.
- **No notification:** `curl -d "test" https://alarm.example.org/<topic>`; without `LORALARM_VAPID_*` every web push is dropped.
- **502 from the tunnel:** `ss -tlnp | grep 8080` – is the service listening, and does cloudflared point at the right IP?

## Optional and legacy

- **Node-RED (legacy):** the first alarm flows were built in Node-RED and still work as a parallel path ([flows](https://codeberg.org/loralarm/node-red-applications)). The loralarm service does the same job today, so Node-RED is only needed if you want to build flows visually: `bash <(curl -sL https://raw.githubusercontent.com/node-red/linux-installers/master/deb/update-nodejs-and-nodered)` (Node-RED 5 with Node.js 24).
- **InfluxDB + Grafana:** the history dashboard is a work in progress and not finished – it will be documented here once it is.
- **Docker Compose instead of packages:** [ChirpStack's docker-compose](https://www.chirpstack.io/docs/getting-started/docker.html) brings up ChirpStack, Mosquitto, PostgreSQL and Redis in one go; upgrade with `docker compose pull`.
