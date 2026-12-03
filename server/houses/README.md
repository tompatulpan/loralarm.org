# server/houses — per-house configuration masters and examples

One loralarm instance per house/organisation needs one configuration per
house: a `devices.json` and an environment file. This folder holds the **repo
masters** for those files. The multi-instance plan
(`../deploy/multi-instance-plan.md`) refers to these as the `push-config.sh`
inputs: edit the master here, push it to the host, the running instance
hot-reloads — no restart for config changes.

Layout (one directory per house, named by the house slug, `[a-z0-9]+`):

```
server/houses/<house>/devices.json    config master — the only file the service reads
server/houses/<house>/env.example    template for the house's env on the host
```

## Where each master lands on the LXC

| House type | `devices.json` → | `env.example` → |
|---|---|---|
| Existing instance (legacy, `loralarm.service` — here: `villa/`) | `/etc/loralarm/devices.json` | `/etc/loralarm/loralarm.env` |
| Template instances (`loralarm@<house>.service`) | `/etc/loralarm/<house>/devices.json` | `/etc/loralarm/<house>.env` |

The legacy house is "just another house" in the repo; only its *host* paths
are flat because its unit predates the template layout
(plan §6, "Chosen path"). The MQTT password never travels through this
folder: it stays on the host (`/etc/loralarm/<house>.mqttpass`,
`--pass-file`).

## Rules

1. **Secrets only as `${ENV_VAR}` placeholders.** Values live in the house's
   env file on the host (640 `root:loralarm-<house>`), never in git. A master
   with placeholders only is safe to commit; that is the whole point of
   this folder. If a token value ever needs to be real in a file, the file
   must not be here — add it to `.gitignore` instead.
2. **One slug everywhere**: instance name, this directory, config directory,
   env file, broker user, MQTT client-id, web port, tunnel hostname
   (plan §2 "Naming rule").
3. **Only that house's devices** may appear in a house's `devices.json` —
   not because the service would enforce it, but because groups are a
   *within-house* mechanism and cross-house ownership is what the instance
   split exists to prevent.

## Web Push per house

Every house keeps its **own** VAPID keypair (plan §4): a push subscription is
bound to the public key of the instance it was made on. Sharing one pair would
let any house sign for the others, and one rotated key would break every phone
at once. Generate it on the host, with that house's user, and put the printed
`LORALARM_VAPID_*` lines in the house's env file (`env.example` shows them
commented):

```bash
cd /opt/loralarm/python
sudo -u loralarm-<house> /opt/loralarm/.venv/bin/python3 -m loralarm.vapid
sudo -u loralarm-<house> /opt/loralarm/.venv/bin/python3 -m loralarm.vapid \
    --check --env-file /etc/loralarm/<house>.env      # exit 0 = usable
```

A house without `web_users` (e.g. `hamn/`) has no PWA and needs no pair. The
villa's legacy flat env file (`/etc/loralarm/loralarm.env`) works the same way.

## The examples

| Bundle | Archetype | Shows |
|---|---|---|
| `villa/` | existing instance, family house (legacy parallel path) | two ChirpStack applications sharing one instance (`LORALARM_UP_TOPIC` list), groups (`hus`/`garage`), PWA users with roles, custom device *profiles* (CO₂ meter, relay), button actions that drive a relay, per-device ntfy topics |
| `stugen/` | new template house, small organisation (stugförening) | everything the template unit creates: one application, own defaults with the org's Swedish notification texts, admin + two scoped PWA users, alarm window on a shed door |
| `hamn/` | minimal house, device-only association (båtklubb) | three devices, no `web_users`, no groups, ntfy only — an instance does not need the PWA to be useful (drop `--web` from the unit for such a house) |

All three are loaded warning-free by `../python/tests/test_houses.py` with
dummy env values — the same guarantee `tests/test_examples.py` gives the
per-type starting points in `../python/examples/`. Copy a bundle as the
starting point for a real house, then make it yours: rewrite its `_readme`
statements so they stay promises the test can check.

Related: per-device-type starting points in `../python/examples/`, the full
config schema in `../python/devices.example.json`, deployment in
`../deploy/loralarm-service-deployment-guide.md`.
