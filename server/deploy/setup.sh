#!/usr/bin/env bash
# setup.sh — automated full-stack install of the loralarm server on a fresh
# Ubuntu 24.04 / 26.04 or Debian 12/13 host or LXC container.
#
# Automates the website installation guide (site/content/installation*.md):
# packages, ChirpStack + Mosquitto + PostgreSQL, ntfy and the loralarm service
# with the git-clone layout under /opt/loralarm/loralarm.org.
#
# Run as root:        sudo bash server/deploy/setup.sh
# Idempotent:         safe to re-run; existing config and secrets are kept.
# Optional env vars:  SKIP_NTFY=1 to leave out ntfy,
#                     WEB_HOST=<ip> to bind the loralarm web app to another
#                     address (default 127.0.0.1: cloudflared on the same host;
#                     use the LAN address if the tunnel runs elsewhere),
#                     GATEWAY_REGION=<region> for the gateway bridge's MQTT
#                     topic prefix (default eu868; must match your device-
#                     profile region, e.g. us915_0 for US915),
#                     REPO_URL / INSTALL_DIR to override the defaults.
# Ports: ChirpStack UI 8081 (moved off its default 8080), loralarm web app 8080.
#
# Validated on a fresh Debian 13 (trixie) LXC, 2026-12-20: full install plus
# idempotent re-run with this version (8081 / WEB_HOST / ALTER ROLE included).
# Ubuntu 24.04/26.04 still untested.
# Steps that need human input (ChirpStack admin password, devices, tokens,
# gateway, HTTPS tunnel) are listed at the end.
set -euo pipefail

REPO_URL=${REPO_URL:-https://github.com/tompatulpan/loralarm.org.git}
INSTALL_DIR=${INSTALL_DIR:-/opt/loralarm/loralarm.org}
CONF=/etc/loralarm
LIB=/var/lib/loralarm
SECRETS=$CONF/setup-secrets.env
SKIP_NTFY=${SKIP_NTFY:-0}
WEB_HOST=${WEB_HOST:-127.0.0.1}
CS_TOML=/etc/chirpstack/chirpstack.toml
CSGW_TOML=/etc/chirpstack-gateway-bridge/chirpstack-gateway-bridge.toml
GATEWAY_REGION=${GATEWAY_REGION:-eu868}

log()  { printf '\n== %s ==\n' "$*"; }
note() { printf '   %s\n' "$*"; }

# --- 0. preflight -----------------------------------------------------------
if [ "$(id -u)" -ne 0 ]; then
    echo "ERROR: run as root (sudo bash $0)" >&2
    exit 1
fi
if ! command -v apt-get >/dev/null; then
    echo "ERROR: apt-get not found - this script targets Ubuntu/Debian" >&2
    exit 1
fi
# shellcheck disable=SC1091
. /etc/os-release
log "Preflight: $PRETTY_NAME"

# --- 1. base packages ---------------------------------------------------------
log "Installing base packages"
apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y \
    curl git gpg ca-certificates openssl \
    python3 python3-venv tzdata \
    mosquitto mosquitto-clients \
    redis-server redis-tools \
    postgresql \
    sqlite3

# --- 2. ChirpStack apt repository ---------------------------------------------
log "Adding the ChirpStack repository"
mkdir -p /etc/apt/keyrings
if [ ! -f /etc/apt/keyrings/chirpstack.gpg ]; then
    curl -fsSL https://artifacts.chirpstack.io/packages/chirpstack.key \
        | gpg --dearmor > /etc/apt/keyrings/chirpstack.gpg
fi
if [ ! -f /etc/apt/sources.list.d/chirpstack.sources ]; then
    cat > /etc/apt/sources.list.d/chirpstack.sources <<'EOF'
Types: deb
URIs: https://artifacts.chirpstack.io/packages/4.x/deb
Suites: stable
Components: main
Signed-By: /etc/apt/keyrings/chirpstack.gpg
EOF
fi
apt-get update

# --- 3. PostgreSQL role and database -------------------------------------------
# Password is generated once and kept in $SECRETS (600 root:root); re-runs reuse it.
log "PostgreSQL role and database"
mkdir -p "$CONF"
if [ ! -f "$SECRETS" ]; then
    install -m 600 /dev/null "$SECRETS"
    echo "CHIRPSTACK_DB_PASSWORD=$(openssl rand -hex 16)" >> "$SECRETS"
    note "generated new database password in $SECRETS"
fi
# shellcheck disable=SC1090
. "$SECRETS"

# Query into a variable (not "| grep -q") so pipefail cannot trip on SIGPIPE.
pg_exists() { [ "$(runuser -u postgres -- psql -tAc "$1")" = "1" ]; }

if ! pg_exists "SELECT 1 FROM pg_roles WHERE rolname='chirpstack'"; then
    runuser -u postgres -- psql -v ON_ERROR_STOP=1 \
        -c "create role chirpstack with login password '$CHIRPSTACK_DB_PASSWORD';"
    note "created role chirpstack"
else
    # Keeps the role in sync with the secrets file (and so with the DSN below).
    runuser -u postgres -- psql -v ON_ERROR_STOP=1 \
        -c "alter role chirpstack with login password '$CHIRPSTACK_DB_PASSWORD';"
    note "role chirpstack already exists - password synced with $SECRETS"
fi
if ! pg_exists "SELECT 1 FROM pg_database WHERE datname='chirpstack'"; then
    runuser -u postgres -- psql -v ON_ERROR_STOP=1 \
        -c "create database chirpstack with owner chirpstack;"
    note "created database chirpstack"
else
    note "database chirpstack already exists"
fi
runuser -u postgres -- psql -d chirpstack -v ON_ERROR_STOP=1 \
    -c "create extension if not exists pg_trgm;"

# --- 4. ChirpStack configuration ------------------------------------------------
# Changes from the installation guide: the database DSN (with the generated
# password), the MQTT integration (JSON on localhost), the web UI port
# (8081, because the loralarm web app uses 8080) and - for the gateway
# bridge - the region-prefixed MQTT topic templates (GATEWAY_REGION, so the
# bridge publishes on the topics ChirpStack subscribes to). Edited
# idempotently; the originals are backed up once as *.bak-setup.
# Installed here, after the database exists, so the package never starts
# against a missing database.
log "Installing and configuring ChirpStack ($CS_TOML) and the gateway bridge"
DEBIAN_FRONTEND=noninteractive apt-get install -y \
    chirpstack chirpstack-gateway-bridge
if [ ! -f "$CS_TOML.bak-setup" ]; then
    cp "$CS_TOML" "$CS_TOML.bak-setup"
fi
if [ ! -f "$CSGW_TOML.bak-setup" ]; then
    cp "$CSGW_TOML" "$CSGW_TOML.bak-setup"
fi
python3 - "$CS_TOML" "$CHIRPSTACK_DB_PASSWORD" "$CSGW_TOML" "$GATEWAY_REGION" <<'PY'
import re
import sys

path, password = sys.argv[1], sys.argv[2]
with open(path) as f:
    lines = f.readlines()

def find_section(name):
    """Return (header_index, end_index) for the exact TOML table [name]."""
    header = re.compile(r"^\s*\[" + re.escape(name) + r"\]\s*(#.*)?$")
    any_header = re.compile(r"^\s*\[")
    for i, line in enumerate(lines):
        if header.match(line):
            end = len(lines)
            for j in range(i + 1, len(lines)):
                if any_header.match(lines[j]):
                    end = j
                    break
            return i, end
    return None, None

def set_key(section, key, value):
    """Replace or insert 'key = value' inside the given section,
    keeping the section's existing indentation style."""
    start, end = find_section(section)
    if start is None:
        if lines and lines[-1].strip():
            lines.append("\n")
        lines.append(f"[{section}]\n")
        lines.append(f"  {key} = {value}\n")
        return
    key_re = re.compile(r"^(\s*)" + re.escape(key) + r"\s*=")
    indent = "  "  # stock chirpstack.toml uses two-space indentation
    for i in range(start + 1, end):
        m = key_re.match(lines[i])
        if m:
            lines[i] = f"{m.group(1)}{key} = {value}\n"
            return
        stripped = lines[i].strip()
        if stripped and not stripped.startswith("#"):
            indent = lines[i][:len(lines[i]) - len(lines[i].lstrip())]
    lines.insert(end, f"{indent}{key} = {value}\n")

set_key("postgresql", "dsn",
        f'"postgres://chirpstack:{password}@localhost/chirpstack?sslmode=disable"')

# MQTT integration: enable it and point at the local Mosquitto with JSON.
start, end = find_section("integration")
if start is None:
    if lines and lines[-1].strip():
        lines.append("\n")
    lines.append("[integration]\n")
    lines.append('  enabled = ["mqtt"]\n')
else:
    enabled_re = re.compile(r"^(\s*enabled\s*=\s*)\[(.*)\](\s*(#.*)?)$")
    for i in range(start + 1, end):
        m = enabled_re.match(lines[i].rstrip("\n"))
        if m:
            inner = m.group(2)
            if '"mqtt"' not in inner:
                inner = inner.strip()
                new_inner = (inner.rstrip(",") + ', "mqtt"') if inner else '"mqtt"'
                lines[i] = f"{m.group(1)}[{new_inner}]{m.group(3)}\n"
            break
    else:
        indent = "  "
        for i in range(start + 1, end):
            stripped = lines[i].strip()
            if stripped and not stripped.startswith("#"):
                indent = lines[i][:len(lines[i]) - len(lines[i].lstrip())]
        lines.insert(end, f"{indent}enabled = [\"mqtt\"]\n")

set_key("integration.mqtt", "server", '"tcp://localhost:1883/"')
set_key("integration.mqtt", "json", "true")
set_key("api", "bind", '"0.0.0.0:8081"')

with open(path, "w") as f:
    f.writelines(lines)
print("   chirpstack.toml updated: postgresql dsn, integration.mqtt (json=true), api bind :8081")

# Gateway bridge: publish on the region-prefixed topics ChirpStack
# subscribes to (<region>/gateway/...). The stock templates have no prefix,
# so without this the gateway's frames never reach ChirpStack.
path = sys.argv[3]
region = sys.argv[4]
with open(path) as f:
    lines = f.readlines()
set_key("integration.mqtt", "event_topic_template",
        '"' + region + '/gateway/{{ .GatewayID }}/event/{{ .EventType }}"')
set_key("integration.mqtt", "command_topic_template",
        '"' + region + '/gateway/{{ .GatewayID }}/command/#"')
with open(path, "w") as f:
    f.writelines(lines)
print(f"   chirpstack-gateway-bridge.toml updated: MQTT topic prefix {region}/ (GATEWAY_REGION)")
PY

# --- 5. ntfy ---------------------------------------------------------------------
NTFY_URL="http://127.0.0.1:8075"   # fallback if auto-detection fails
if [ "$SKIP_NTFY" != "1" ]; then
    log "Installing ntfy"
    mkdir -p /etc/apt/keyrings
    if [ ! -f /etc/apt/keyrings/ntfy.gpg ]; then
        curl -fsSL https://archive.ntfy.sh/apt/keyring.gpg \
            > /etc/apt/keyrings/ntfy.gpg
    fi
    if [ ! -f /etc/apt/sources.list.d/ntfy.list ]; then
        echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/ntfy.gpg] https://archive.ntfy.sh/apt stable main" \
            > /etc/apt/sources.list.d/ntfy.list
    fi
    apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y ntfy
    systemctl enable --now ntfy
    # Detect the port ntfy actually listens on (/v1/health answers 200).
    # ntfy can take several seconds to bind after enable --now, so retry
    # for up to ~30 s before keeping the fallback.
    detected=""
    for attempt in $(seq 1 15); do
        for port in 80 8075 8080; do
            if curl -fsS -o /dev/null --max-time 3 "http://127.0.0.1:$port/v1/health"; then
                detected="http://127.0.0.1:$port"
                break 2
            fi
        done
        sleep 2
    done
    if [ -n "$detected" ]; then
        NTFY_URL=$detected
        note "ntfy reachable at $NTFY_URL (set base-url in /etc/ntfy/server.yml for your domain)"
    else
        note "WARNING: ntfy port auto-detection failed - keeping fallback $NTFY_URL; check 'ss -tlnp | grep ntfy' and adjust --ntfy-url in the unit by hand"
    fi
else
    note "SKIP_NTFY=1 - ntfy left out; set --ntfy-url in the unit by hand"
fi

# --- 6. core services -------------------------------------------------------------
log "Enabling Mosquitto, Redis, PostgreSQL and ChirpStack"
systemctl enable --now mosquitto redis-server postgresql chirpstack chirpstack-gateway-bridge
# enable --now does not restart a running service: pick up the config edited above.
systemctl restart chirpstack chirpstack-gateway-bridge

# --- 7. loralarm service user and code ---------------------------------------------
log "Setting up the loralarm service"
id -u loralarm >/dev/null 2>&1 || \
    useradd --system --home-dir /opt/loralarm --shell /usr/sbin/nologin loralarm
mkdir -p "$LIB" "$CONF"
chown loralarm:loralarm "$LIB"

if [ ! -d "$INSTALL_DIR/.git" ]; then
    git clone "$REPO_URL" "$INSTALL_DIR"
else
    note "$INSTALL_DIR already a git checkout - leaving it untouched (git pull to update)"
fi
chown -R loralarm:loralarm /opt/loralarm "$INSTALL_DIR"
runuser -u loralarm -- env HOME=/opt/loralarm \
    git config --global --add safe.directory "$INSTALL_DIR"

PYDIR=$INSTALL_DIR/server/python
runuser -u loralarm -- env HOME=/opt/loralarm python3 -m venv "$PYDIR/.venv"
runuser -u loralarm -- env HOME=/opt/loralarm "$PYDIR/.venv/bin/pip" install --quiet --upgrade pip
runuser -u loralarm -- env HOME=/opt/loralarm "$PYDIR/.venv/bin/pip" install --quiet \
    -r "$PYDIR/requirements.txt" -r "$PYDIR/requirements-web.txt"

# --- 8. config placeholders (secrets are filled in by hand) -------------------------
if [ ! -f "$CONF/devices.json" ]; then
    install -o loralarm -g loralarm -m 640 "$PYDIR/devices.example.json" "$CONF/devices.json"
    note "created $CONF/devices.json from devices.example.json - edit it for your devices"
fi
if [ ! -f "$CONF/mqtt.pass" ]; then
    install -o loralarm -g loralarm -m 600 /dev/null "$CONF/mqtt.pass"
    note "created empty $CONF/mqtt.pass - add the broker password when MQTT auth is enabled"
fi
if [ ! -f "$CONF/loralarm.env" ]; then
    install -o root -g loralarm -m 640 "$INSTALL_DIR/server/deploy/loralarm.env.example" "$CONF/loralarm.env"
    note "created $CONF/loralarm.env from the template - fill in tokens and keys"
fi

# --- 9. systemd unit (git-clone layout) ------------------------------------------------
log "Writing the systemd unit"
# Behind a same-host tunnel the browser sees HTTPS, so the cookie keeps its
# Secure flag; plain HTTP on a LAN address needs the insecure-cookie switch.
WEB_COOKIE_FLAG=""
if [ "$WEB_HOST" != "127.0.0.1" ]; then
    WEB_COOKIE_FLAG=" --web-insecure-cookie"
    note "WEB_HOST=$WEB_HOST: web app reachable on that address over plain HTTP - keep it off untrusted networks"
fi
cat > /etc/systemd/system/loralarm.service <<EOF
[Unit]
Description=LoRaLarm alarm service (MQTT -> alarms -> ntfy/Pushover + PWA)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=loralarm
Group=loralarm
WorkingDirectory=$PYDIR
EnvironmentFile=$CONF/loralarm.env

ExecStart=$PYDIR/.venv/bin/python3 -m loralarm \\
    --mqtt 127.0.0.1 \\
    --config $CONF/devices.json \\
    --pass-file $CONF/mqtt.pass \\
    --db $LIB/loralarm.db \\
    --ntfy-url $NTFY_URL \\
    --web --web-host $WEB_HOST --web-port 8080$WEB_COOKIE_FLAG \\
    --static $INSTALL_DIR/PWA/web

Restart=always
RestartSec=5

# Local security hardening (alarm path needs only: code, config, db, LAN sockets)
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=$LIB
ReadOnlyPaths=/opt/loralarm
ProtectKernelTunables=true
ProtectControlGroups=true
RestrictSUIDSGID=true

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable loralarm

# --- 10. summary ------------------------------------------------------------------------
log "Done - what remains manual"
SERVER_IP=$(hostname -I 2>/dev/null | awk '{print $1}')
cat <<EOF
  1. ChirpStack UI: http://${SERVER_IP:-<server-ip>}:8081 - log in admin/admin and CHANGE the
     password. Plain HTTP is fine on your own trusted LAN; use a VPN/tunnel or HTTPS on untrusted networks.
  2. ChirpStack: create tenant -> application -> device-profile -> device (OTAA)
     and paste the payload codec into the device profile. The profile name is
     the device "family" in devices.json - spell it exactly.
  3. $CONF/devices.json: replace the example devices with your own.
  4. $CONF/loralarm.env: fill in Pushover/ntfy tokens and web user tokens
     (LORALARM_WEB_TOKEN_*), keep it 640 root:loralarm. DB password is in $SECRETS.
  5. Web Push keys, once:  cd $PYDIR && sudo -u loralarm .venv/bin/python3 -m loralarm.vapid
     (paste the LORALARM_VAPID_* lines into loralarm.env)
  6. Gateway: point it at this server (UDP 1700 or MQTT) - preferably over a
     VPN tunnel, see the security section of the installation guide. The bridge's
     MQTT topic prefix is $GATEWAY_REGION - it must match your device-profile
     region (re-run with GATEWAY_REGION=<region> to change it).
  7. HTTPS for the PWA: Cloudflare Tunnel or a reverse proxy in front of port 8080
     (the web app listens on $WEB_HOST; set WEB_HOST=<lan-ip> and re-run if the
     tunnel runs on another host).
  8. Start the service when 3-5 are done (as root, or prefix with sudo if you
     use an admin user):
       systemctl start loralarm && journalctl -u loralarm -f
EOF
