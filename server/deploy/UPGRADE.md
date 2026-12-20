# Installing and upgrading loralarm

The two ways a host can run the service, and the routine for each kind of
change. Everything here is practiced, not theoretical: the examples are the
2026-12-11 upgrade of the `lora2` host (192.0.2.204) to the battery quiet
window release.

## Which flow is my host?

Two supported layouts run the same code; the difference is where the code
lives and how updates arrive.

| | LXC flow (`README.md`) | Dedicated host (`loralarm-service-deployment-guide.md`) |
|---|---|---|
| Code location | `/opt/loralarm/python/` (rsynced) | `/opt/loralarm/loralarm.org/` (git clone) |
| Config | `/etc/loralarm/devices.json` | `server/python/devices.json` (untracked) |
| Code updates | `sh server/deploy/deploy.sh <host>` from the dev machine | `sudo -u loralarm git pull` on the host |
| Used by | fresh LXC installs | `lora2` |

To tell them apart: `ls /opt/loralarm` shows `loralarm.org` (a git clone) on
a dedicated host, `python/` and `web/` on an LXC.

## Install (once per host)

Dedicated host — full walkthrough in `loralarm-service-deployment-guide.md`:
service user → clone → venv + tests → MQTT user/password file →
`devices.json` master in the admin's home → secrets env file → smoke test →
systemd unit → Cloudflare tunnel → phone web push → acceptance checks.
The LXC flow (`README.md`) wraps the same steps in `install.sh`.

## The three change types

Which routine a change needs depends only on what changed:

| Change | Restart? | Section |
|---|---|---|
| `devices.json` (devices, topics, limits, quiet windows, web users) | no — hot-reloads | A |
| Code (any `git pull` / rsync), unit file, env/secrets, VAPID keys | yes | B |
| VAPID keypair | yes, and re-subscribe every phone | C |

The service checks `devices.json`'s mtime on every uplink/watchdog tick and
reloads it without a restart; code and env are read at startup only.

### A. Config-only change (no restart)

The master copy lives in the admin's home (`~/devices.json`); the checkout
copy is group-read-only for the service. `devices.json` is untracked and
gitignored, so neither a `git pull` nor a `deploy.sh` sync touches it.

```bash
# 1. sync the master from what is deployed (avoids losing live edits)
cp /opt/loralarm/loralarm.org/server/python/devices.json ~/devices.json

# 2. edit, then validate (a zero-byte or broken file fails the service)
nano ~/devices.json
python3 -m json.tool ~/devices.json > /dev/null && echo valid

# 3. install over the deployed copy, preserving ownership/permissions
sudo install -o loralarm -g loralarm -m 640 ~/devices.json \
    /opt/loralarm/loralarm.org/server/python/devices.json

# 4. confirm — the reload line appears on the next uplink/watchdog tick
sudo journalctl -u loralarm -f        # expect: "reloaded config from devices.json"
```

Worked example — the battery quiet window release adds a per-device or
`defaults` key that pauses battery alarms at night:

```json
"defaults": {
    ...
    "battery_quiet_window": "23:00-07:00"
}
```

Battery alarms inside the window are evaluated and logged but not sent; the
still-active level notifies at the first uplink after the window ends. No
catch-up replay of superseded levels.

### B. Code upgrade (restart)

On the dedicated host (lora2):

```bash
cd /opt/loralarm/loralarm.org
sudo -u loralarm git fetch
sudo -u loralarm git log --oneline HEAD..origin/main   # review what is incoming
sudo -u loralarm git pull

cd server/python
sudo -u loralarm .venv/bin/pip install -r requirements.txt -r requirements-web.txt
# optional but recommended before restarting:
sudo -u loralarm .venv/bin/python3 -m unittest discover -s tests -t .

sudo systemctl restart loralarm
sudo journalctl -u loralarm -n 20 --no-pager            # expect "subscribed to ..."
```

On an LXC host, the same effect from the dev machine:

```bash
sh server/deploy/deploy.sh <root@lxc>     # rsync code+frontend, pip, restart
```

Order when both change at once: upgrade the code first, then the config —
the old code merely warns `unknown key ... ignored (typo?)` about keys it
does not know, and the reload happens without a second restart anyway.

### C. Secrets / VAPID changes (restart, and care)

Env files are read at startup only: edit `/etc/loralarm.env` (or
`/etc/loralarm/loralarm.env` on an LXC), then `systemctl restart loralarm`.

VAPID keys are the exception to "just restart": generating a new pair
invalidates the push registration of every installed phone. On a live
instance keep the existing pair; a phone recovers only when someone
re-enables push on it. Verify a pair with
`python3 -m loralarm.vapid --check --env-file <env file>`.

## Upgrade worked example: lora2, battery quiet window

State before: HEAD five commits behind, service active, deployed
`devices.json` one `gateways` section ahead of the home master (drift from
an earlier hot-edit — reason to always start config work with the step A.1
sync).

1. Code (section B): fetch, review (`git log --oneline HEAD..origin/main`
   showed the 5 incoming commits), fast-forward pull 9db0db9..bd961f5,
   pip (no-op — requirements unchanged), restart. The journal showed the
   startup block (`web users from config: 6 enabled`, one `seeded` line per
   device) with no warnings; `systemctl is-active` = `active` and the web
   app answered 200 on the bound LAN address.
2. Config (section A): sync master, add `"battery_quiet_window":
   "23:00-07:00"` under `defaults`, `json.tool` validation, install. The
   next uplink (within a minute) logged `reloaded config from devices.json`
   and no `unknown key` warning; master and deployed copies were identical
   afterwards, `gateways` preserved.
3. Done: battery alarms between 23:00 and 07:00 are logged only; each
   device entry can override the window per device.

## Things that never travel with an upgrade

- `devices.json` — untracked/gitignored (and rsync `--exclude`d): a pull or
  code sync cannot touch it in either flow.
- The events DB — `/var/lib/loralarm/loralarm.db` in both flows, outside the
  checkout/sync roots.
- Secrets — the env file and `mqtt.pass`, both outside the repo.
