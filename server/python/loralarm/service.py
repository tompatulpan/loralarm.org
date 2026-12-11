"""The long-running loralarm service (migration spec §7).

MQTT in -> alarm state machine -> ntfy/Pushover notifications + SQLite
events log. `replay.py` shares the same Engine offline; this module adds
what a service needs that replay does not: a watchdog tick that fires
stale alarms without an uplink, settings-frame logging, a persistent
event history and seeded/persisted device state across restarts.

    python3 -m loralarm --mqtt <lora-box> --config devices.json \
        --ntfy-url http://<lora-box>:8075

MQTT credentials: --pass (visible in ps/history, avoid), --pass-file, or the
LORALARM_MQTT_PASSWORD environment variable.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import signal
import sqlite3
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import mqttclient
from .actions import ActionSet, replaces_pulse
from .alarms import AlarmKind, AlarmState, Transition, format_duration
from .config import Config, DeviceConfig
from .downlink import (DEFAULT_DL_TOPIC, Downlink, DownlinkSender, desired_frames,
                       parse_command_message, wire_to_hz)
from .event import Uplink
from .events import EventLog, utc_now
from .gateways import (GATEWAY_REMIND_S, GATEWAY_STALE_S, GATEWAY_TOPICS, GatewayTracker,
                       gateway_id_from_topic)
from .notify import Notifier
from .profiles import GENERIC
from .registry import Registry
from .schedule import Window, local_time, parse_window, zone

log = logging.getLogger(__name__)

# exit with this code if the broker connection is lost for longer than this,
# so systemd (Restart=on-failure) brings the service back
MAX_DISCONNECTED_S = 180.0

TOPIC_UP = mqttclient.TOPIC_UP

# auto-downlink: a queued frame is only delivered after the device's next
# uplink, which still reports the old value — so the same value is not
# re-sent within DL_RESEND_S, and given up on after DL_MAX_ATTEMPTS
DL_RESEND_S = 3600.0
DL_MAX_ATTEMPTS = 5

# armed-state cache TTL: the web side invalidates it directly on PUT while it
# runs in-process; the TTL only bounds the staleness if the web layer is ever
# split into a second process (PWA design §12)
ARMED_TTL_S = 5.0


def seed_web_users(event_log: EventLog | None, config: Config) -> None:
    """Config is the source of truth for PWA accounts, at startup and on every
    reload: users missing from it are disabled and logged out. A failure here
    must never stop the alarm service, so it is only logged."""
    if event_log is None:
        return
    try:
        event_log.seed_users(config.web_users)
    except sqlite3.Error:
        log.exception("could not seed web users from the config; "
                      "web accounts are unchanged")
        return
    log.info("web users from config: %d enabled", len(config.web_users))


def _fmt_num(v) -> str:
    """The codec reports integers as JSON floats (95.0) — print them as 95."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    return str(int(f)) if f.is_integer() else f"{f:g}"


def _freq_str(wire: int, family: str, registry: Registry) -> str:
    """Human display for a frequency wire value: Hz first, wire code/index after."""
    hz = wire_to_hz(wire, family, registry)
    label = registry.get_profile(family).freq_label
    return f"{hz:g} Hz ({label} {wire})" if hz is not None else str(wire)


@dataclass
class _DlSent:
    data: bytes
    at: datetime
    sent_first: datetime | None = None
    attempts: int = 1
    gave_up_logged: bool = False

    def __post_init__(self) -> None:
        if self.sent_first is None:
            self.sent_first = self.at


class Engine:
    """Transport-free alarm evaluation for the whole fleet.

    Uplinks in, console lines + transitions out, exactly what replay.py
    printed before - one code path for offline replay and live service.
    All entry points take one lock: on_uplink runs on the paho network
    thread, watchdog_tick on the main thread, and both mutate AlarmState.
    """

    def __init__(self, config: Config, event_log: EventLog | None = None,
                 notifier: Notifier | None = None, config_path: str | Path | None = None,
                 downlink_sender: DownlinkSender | None = None, dl_topic: str = "",
                 gateway_stale_s: float = GATEWAY_STALE_S,
                 gateway_remind_s: float = GATEWAY_REMIND_S,
                 gateway_watch: bool = True):
        self.config = config
        self.event_log = event_log
        self.notifier = notifier
        self.config_path = Path(config_path) if config_path else None
        self._config_mtime: float | None = None
        if self.config_path and self.config_path.exists():
            self._config_mtime = self.config_path.stat().st_mtime
        # dev_eui -> (config, state)
        self.devices: dict[str, tuple[Any, AlarmState]] = {}
        # dev_eui -> ChirpStack application id, learned from uplink events
        # (deviceInfo.applicationId); the downlink topic needs it
        self.app_ids: dict[str, str] = {}
        self.downlink_sender = downlink_sender
        self._actions = ActionSet()
        self.dl_topic = dl_topic
        # devices whose auto-downlink is disabled after a config/send error,
        # so one bad device does not spam the log on every uplink; cleared on
        # each successful config reload
        self._dl_bad: set[str] = set()
        # (dev_eui, fPort) -> last auto-sent value, to avoid re-queueing the
        # same frame on every uplink; cleared on config reload
        self._dl_sent: dict[tuple[str, int], _DlSent] = {}
        # devices already warned about for missing from the config (once each)
        self._warned_unconfigured: set[str] = set()
        self._warned_family_mismatch: set[str] = set()
        # (devEUI, alarm_window, timezone) already reported as invalid (once each)
        self._warned_windows: set[tuple[str, str, str]] = set()
        # dev_eui -> (monotonic fetch time, armed); in-process the cache is also
        # invalidated directly on PUT, the TTL only bounds a later split into a
        # second process (PWA design §12)
        self._armed_cache: dict[str, tuple[float, bool]] = {}
        # gateway surveillance (gateways.py): a lost gateway must not alarm every
        # user about "no contact" with every sensor behind it — the admins are
        # told about the gateway, and the device watchdog pauses meanwhile
        # gateway_watch=False (no gateway topic subscribed): nothing can ever be
        # heard, so the configured gateways must not be tracked — they would all
        # be declared lost and pause the device watchdog for good
        self._gateway_watch = gateway_watch
        self.gateways = GatewayTracker(gateway_stale_s, remind_s=gateway_remind_s)
        self.gateways.configure(config.gateways if gateway_watch else {})
        self._broker_connected = True
        self._blind_since: datetime | None = None   # start of the interval without uplinks
        self._lock = threading.Lock()

    @property
    def registry(self) -> Registry:
        """Rules and profiles of the *current* config (replaced on hot reload)."""
        return self.config.registry

    def _warn_if_unconfigured(self, cfg: DeviceConfig) -> None:
        """A device without a `devices` entry still alarms, but with the default
        ntfy topic and no Pushover — say so once instead of failing silently."""
        known = self.config.devices
        if cfg.dev_eui in known or cfg.name.lower() in known or cfg.dev_eui in self._warned_unconfigured:
            return
        self._warned_unconfigured.add(cfg.dev_eui)
        log.warning("device %s (%s) is not in the config: using defaults (ntfy topic %r, pushover %s); "
                    "add it under \"devices\" in the config to set its topic/pushover/limits",
                    cfg.name, cfg.dev_eui, cfg.ntfy_topic,
                    "on" if cfg.pushover_user and cfg.pushover_token else "off")

    def _warn_if_family_mismatch(self, cfg: DeviceConfig, profile_name: str) -> None:
        """The config entry wins over the ChirpStack device-profile name; if the
        two disagree, the profile most likely carries the wrong codec — say so
        once per device instead of decoding to nothing."""
        if (not profile_name or not cfg.family
                or profile_name.lower() == cfg.family.lower()
                or cfg.dev_eui in self._warned_family_mismatch):
            return
        known = self.registry.get_profile(profile_name)
        if known is not GENERIC and known is self.registry.get_profile(cfg.family):
            return  # same family under an alias (e.g. profile "rui3")
        self._warned_family_mismatch.add(cfg.dev_eui)
        log.warning("device %s (%s): configured family %r differs from the ChirpStack "
                    "device-profile name %r; the config wins — check that the profile "
                    "carries the codec of family %r",
                    cfg.name, cfg.dev_eui, cfg.family, profile_name, cfg.family)

    def _maybe_reload_config(self) -> None:
        """Reload the config file if it changed on disk (call with the lock held)."""
        if self.config_path is None:
            return
        try:
            mtime = self.config_path.stat().st_mtime
        except OSError:
            return
        if mtime == self._config_mtime:
            return
        # remember the mtime even on failure so a broken file is reported once,
        # not on every uplink; the previous good config stays active
        self._config_mtime = mtime
        try:
            self.config = Config.load(self.config_path, self.config.base_registry)
        except Exception as e:  # bad JSON, wrong shape, unreadable file
            log.error("config reload from %s failed (%s: %s); keeping previous config",
                      self.config_path, type(e).__name__, e)
            return
        log.info("reloaded config from %s", self.config_path)
        seed_web_users(self.event_log, self.config)
        for retired in self.gateways.configure(
                self.config.gateways if self._gateway_watch else {}):
            # a gateway retired while it was lost must not disappear silently;
            # it is not "back", so the admins are not told — it is logged
            self._emit_gateway(retired, utc_now(), notify=False)
        self._dl_bad.clear()
        self._warned_windows.clear()
        self._dl_sent.clear()
        self._push_changed_downlinks()

    def seed(self, now: datetime | None = None) -> None:
        """Create state for every configured device, seeded from the persisted
        snapshot / event history, so a device that was already silent before a
        restart still gets its watchdog alarm."""
        now = now or utc_now()
        with self._lock:
            # configured devices plus every device an earlier run has seen, so an
            # unconfigured sensor that went silent before a restart is still watched
            known = list(self.config.devices)
            if self.event_log:
                try:
                    known += [d for d in self.event_log.known_devices() if d not in self.config.devices]
                except sqlite3.Error:
                    log.exception("could not list saved devices")
            for dev_eui in known:
                if dev_eui in self.devices:
                    continue
                state = AlarmState()
                name = family = ""
                if self.event_log:
                    try:
                        snap = self.event_log.load_state(dev_eui)
                        if snap:
                            state.restore(snap, self.registry)
                            # identity from the last uplink, so alarms for a device that
                            # stays silent after a restart still read "Door1", not the devEUI
                            name = str(snap.get("name") or "")
                            family = str(snap.get("family") or "")
                    except (sqlite3.Error, ValueError, TypeError, KeyError, AttributeError):
                        log.exception("unreadable state snapshot for %s; starting fresh", dev_eui)
                        state = AlarmState()
                        name = family = ""
                    if not name or name == dev_eui:
                        try:
                            name = self.event_log.last_name(dev_eui)
                        except sqlite3.Error:
                            name = ""
                    if state.last_seen is None:
                        state.last_seen = self.event_log.last_seen(dev_eui)
                if state.last_seen is None:
                    state.last_seen = now
                cfg = self.config.for_event(dev_eui, name, family)
                self.devices[dev_eui] = (cfg, state)
                log.info("seeded %s (%s), last_seen=%s, active=%s",
                         dev_eui, cfg.name, state.last_seen,
                         sorted(k.value for k in state.active))

    def on_uplink(self, up: Uplink) -> None:
        with self._lock:
            self._maybe_reload_config()
            cfg = self.config.for_event(up.dev_eui, up.device_name, up.device_profile_name)
            self._warn_if_unconfigured(cfg)
            self._warn_if_family_mismatch(cfg, up.device_profile_name)
            _, state = self.devices.setdefault(up.dev_eui, (cfg, AlarmState()))
            self.devices[up.dev_eui] = (cfg, state)
            if up.application_id:
                self.app_ids[up.dev_eui] = up.application_id

            profile = self.registry.get_profile(cfg.family)
            enforce = profile.is_data_port(up.f_port) and bool(up.obj)
            if enforce:
                frame, transitions = state.update(cfg, up, self.registry)
            else:
                # settings frame (fPort 4-7) or codec failure: only refresh
                # last_seen, never evaluate and never clear active alarms
                state.touch(up)
                frame, transitions = None, []

            print(f"{up.time:%Y-%m-%d %H:%M:%S} {up.device_name:<10} {up.device_profile_name:<11} "
                  f"fPort={up.f_port} fCnt={up.f_cnt}"
                  + (f" rssi={frame.rssi} snr={frame.snr}" if frame is not None else ""),
                  flush=True)
            if frame is not None:
                v = frame.values
                print(f"    temp={v.get('temperature')} °C  batt={v.get('battery_voltage')} V "
                      f"({v.get('battery_pct')} %, {v.get('battery_status')})", flush=True)
            text = up.settings_text()
            if text is not None:
                print(f"    settings fPort {up.f_port}: {text!r}", flush=True)
                self._log_event(up.time, up.dev_eui, up.device_name,
                                f"settings_f{up.f_port}", False, text)
            if frame is not None and cfg.actions:
                transitions = self._run_actions(cfg, up, frame, transitions)
            for t in transitions:
                print(f"    >>> {self.registry.label_for(t.kind)}: {'LARM' if t.active else 'återställt'} — {t.detail}",
                      flush=True)
                self._emit(cfg, up.time, t, state)
            self._release_quiet_battery(cfg, up.time, state)
            state.suppressed.intersection_update(state.active)
            self._persist(up.dev_eui, state)
            # last: a downlink problem must never cost an alarm notification
            if enforce:
                self._confirm_downlinks(up.dev_eui, cfg, up.obj, utc_now())
                self._enforce_downlinks(up.dev_eui, cfg, up.obj)

    def _run_actions(self, cfg: DeviceConfig, up: Uplink, frame, transitions: list) -> list:
        """Execute the config's event actions (actions.py) for this frame and drop
        the pulse alarms they replace. Called with the lock held; an action that
        fails is logged and never costs the uplink its other alarms."""
        replaced: set[str] = set()
        for action in self._actions.for_device(cfg):
            if not action.hit(cfg, frame.values):
                continue
            if action.suppresses_alarm:
                replaced.add(action.field)
            if action.do != "downlink":
                continue
            source = f"action {action.field}={frame.values.get(action.field)!r}"
            try:
                dev_eui, target = self._resolve_locked(action.target)
                self._send_downlinks_locked(dev_eui, target, [action.frame], source=source)
            except Exception as e:
                log.error("%s (%s): %s -> downlink to %r failed: %s: %s", cfg.dev_eui, cfg.name,
                          source, action.target, type(e).__name__, e)
                print(f"    {source} -> downlink to {action.target!r} FAILED: {e}", flush=True)
                try:
                    self._log_event(up.time, cfg.dev_eui, cfg.name, "downlink", False,
                                    f"{source} -> {action.target}: {e}")
                except Exception:
                    log.exception("could not log the failed action downlink")
        if not replaced:
            return transitions
        return [t for t in transitions if not replaces_pulse(self.registry, t.kind, replaced)]

    def watchdog_tick(self) -> list[str]:
        """Check every known device for staleness; returns alarmed dev_euis."""
        alarmed: list[str] = []
        with self._lock:
            now = utc_now()
            self._maybe_reload_config()
            self._rearm_expired_snoozes(now)
            blind = self._track_uplink_sources(now)
            for dev_eui, (old_cfg, state) in list(self.devices.items()):
                # re-resolve so reloaded thresholds apply and seeded devices
                # pick up their family defaults once the profile is known
                cfg = self.config.for_event(dev_eui, old_cfg.name, old_cfg.family)
                self.devices[dev_eui] = (cfg, state)
                for t in state.watchdog(cfg, now, blind=blind):
                    print(f"{now:%Y-%m-%d %H:%M:%S} {cfg.name:<10} watchdog "
                          f">>> {self.registry.label_for(t.kind)}: {'LARM' if t.active else 'återställt'} — {t.detail}",
                          flush=True)
                    self._emit(cfg, now, t, state)
                    if t.active:
                        alarmed.append(dev_eui)
                # here too, not only on uplinks: a sensor whose battery died in
                # the night sends nothing more, and must still report why
                self._release_quiet_battery(cfg, now, state)
                state.suppressed.intersection_update(state.active)
                self._persist(dev_eui, state)
        return alarmed

    # ---- gateway surveillance (gateways.py): one alarm for the admins instead
    # of a lost-connection alarm for every sensor behind a dead gateway ----

    def set_broker_connected(self, connected: bool) -> None:
        """paho's on_connect/on_disconnect: with the broker link down no uplink
        can arrive either, so the device watchdog pauses just like it does for a
        lost gateway (see _track_uplink_sources). Called on the paho thread."""
        with self._lock:
            if connected == self._broker_connected:
                return
            self._broker_connected = bool(connected)
            if connected:
                # the window in which nothing could arrive is over now — not at
                # the next watchdog tick, up to 300 s later
                if not self.gateways.any_lost():
                    self._end_blind_window(utc_now())
                return
            # the blind interval starts now, not at the next tick: the watchdog
            # would otherwise count it as device silence
            if self._blind_since is None:
                self._blind_since = utc_now()
            log.warning("broker link down: no uplinks can arrive; the device watchdog "
                        "is paused until the link is back")

    def on_gateway_message(self, msg) -> None:
        """MQTT callback for the gateway heartbeat topics (`gateway/<id>/...`):
        every message proves that gateway is alive. Never raises — it runs on the
        paho network thread."""
        topic = getattr(msg, "topic", "")
        try:
            gw_id = gateway_id_from_topic(topic)
            if not gw_id:
                return
            with self._lock:
                now = utc_now()
                transition = self.gateways.seen(gw_id, now)
                if transition is not None:
                    self._emit_gateway(transition, now)
                    if self._broker_connected and not self.gateways.any_lost():
                        self._end_blind_window(now)     # the last lost gateway is back
        except Exception:
            log.exception("could not track the gateway heartbeat on %r", topic)

    def gateway_snapshot(self) -> list[dict[str, Any]]:
        """Lock-protected copy of the gateway state for the web API (admins)."""
        with self._lock:
            return self.gateways.snapshot()

    def _track_uplink_sources(self, now: datetime) -> bool:
        """Tick the gateway tracker, tell the admins about losses and recoveries,
        and return whether uplinks can arrive at all right now. Whatever happened
        while they could not is not the devices' fault: when it clears, every
        device's silence count skips that window. Call with the lock held (the
        notifier only enqueues)."""
        was_blind = self._blind_since is not None
        # no link = nothing can be heard, so nothing may be declared lost either:
        # a broker outage would otherwise report every gateway as lost and "back"
        if self._broker_connected:
            for t in self.gateways.tick(now):
                self._emit_gateway(t, now)
                if t.active and t.since is not None:
                    # the silence started when the heartbeat should have arrived,
                    # not when this tick noticed it
                    self._blind_since = t.since if self._blind_since is None \
                        else min(self._blind_since, t.since)
        blind = not self._broker_connected or self.gateways.any_lost()
        if blind:
            if not was_blind:
                self._blind_since = self._blind_since or now
                log.warning("no uplinks can arrive (%s); the device watchdog is paused",
                            self._blind_reason())
            return True
        self._end_blind_window(now)
        return False

    def _end_blind_window(self, now: datetime) -> None:
        """Uplinks can arrive again: the window [blind_since, now] must not count
        as device silence, and it must not count as gateway silence either — after
        a broker outage every gateway would otherwise be reported as lost on the
        first tick. Both keep their honest `last_seen`; only the silence
        references move. Call with the lock held."""
        start, self._blind_since = self._blind_since, None
        if start is None:
            return
        if now <= start:
            return                      # noticed and cleared within one tick
        for _dev_eui, (_cfg, state) in self.devices.items():
            state.shift_blind_window(start, now)
        self.gateways.shift_blind_window(start, now)
        log.info("uplinks can arrive again; the device watchdog resumed after %s",
                 format_duration(now - start))

    def _blind_reason(self) -> str:
        """Why no uplink can arrive right now, for a log line ('' = it can)."""
        parts = [f"gateway {gw_id} lost" for gw_id in sorted(self.gateways.lost())]
        if not self._broker_connected:
            parts.append("broker link down")
        return ", ".join(parts)

    def _gateway_cfg(self, gateway_id: str) -> DeviceConfig:
        """A pseudo device for the notification path of a gateway: `defaults` in
        the config gives it the admin channels (ntfy topic, Pushover) and it is
        marked admin-only, so the users behind the gateway are not paged."""
        gw = self.gateways.get(gateway_id)
        name = (gw.name if gw else "") or gateway_id
        cfg = self.config.for_event(gateway_id, name, "")
        cfg.name = name
        cfg.notify_admins_only = True
        return cfg

    def _emit_gateway(self, t, now: datetime, notify: bool = True) -> None:
        """Log a gateway's loss/recovery/reminder and notify the admins. Call with
        the lock held; each step is isolated, a DB or queue problem must not stop
        the rest. `notify=False` logs only (a gateway retired from the config is
        not "back")."""
        cfg = self._gateway_cfg(t.gateway_id)
        label = self.registry.label_for(AlarmKind.GATEWAY)
        print(f"{now:%Y-%m-%d %H:%M:%S} {cfg.name:<10} gateway "
              f">>> {label}: {'LARM' if t.active else 'återställt'} — {t.detail}", flush=True)
        event_id = self._log_event(now, t.gateway_id, cfg.name, AlarmKind.GATEWAY.value,
                                   t.active, t.detail)
        if self.notifier and notify:
            try:
                self.notifier.notify(cfg, AlarmKind.GATEWAY.value, t.active, t.detail,
                                     registry=self.registry, event_id=event_id)
            except Exception:
                log.exception("enqueue gateway notification failed for %s", t.gateway_id)

    # ---- downlinks (spec §7.4) ----

    _EUI_RE = re.compile(r"^[0-9a-f]{16}$")

    def resolve_device(self, identifier: str) -> tuple[str, DeviceConfig]:
        """devEUI + config for a devEUI or a device name, from live state first
        (so a name maps to the real devEUI), then from config devEUI keys."""
        with self._lock:
            return self._resolve_locked(identifier)

    def _resolve_locked(self, identifier: str) -> tuple[str, DeviceConfig]:
        """resolve_device without locking — call with the lock held."""
        ident = identifier.strip().lower()
        if ident in self.devices:
            dev_eui, (cfg, _state) = ident, self.devices[ident]
            return dev_eui, cfg
        for eui, (cfg, _state) in self.devices.items():
            if cfg.name.lower() == ident:
                return eui, cfg
        if self._EUI_RE.match(ident) and ident in self.config.devices:
            cfg = self.config.for_event(ident, "", "")
            return cfg.dev_eui, cfg
        for eui, entry in self.config.devices.items():     # configured but not seen yet
            if isinstance(entry, dict) and str(entry.get("name", "")).lower() == ident:
                cfg = self.config.for_event(eui, "", "")
                return cfg.dev_eui, cfg
        raise KeyError(f"unknown device {identifier!r}: never seen on MQTT and not a "
                       f"devEUI key or configured name in the config")

    def send_downlinks(self, identifier: str, frames: list, source: str = "") -> list[Downlink]:
        """Send downlink frames to one device (by devEUI or name) and log each
        to the events table (kind='downlink'). Returns the sent Downlinks."""
        dev_eui, cfg = self.resolve_device(identifier)
        with self._lock:
            return self._send_downlinks_locked(dev_eui, cfg, frames, source)

    def _send_downlinks_locked(self, dev_eui: str, cfg: DeviceConfig, frames: list,
                                source: str = "") -> list[Downlink]:
        """send_downlinks without resolving/locking — call with the lock held.
        Settings frames (ports 5-7) are remembered until the device reports the
        value back (see _confirm_downlinks) and for the auto-resend limit."""
        if self.downlink_sender is None:
            raise RuntimeError("downlink sender not configured (start the service with --dl-topic)")
        app_id = self.app_ids.get(dev_eui) or cfg.application_id
        if not app_id:
            raise ValueError(f"no ChirpStack application id known for {cfg.name} ({dev_eui}); "
                             f"set \"application_id\" in the config or wait for an uplink")
        now = utc_now()
        sent: list[Downlink] = []
        for frame in frames:
            dl = Downlink.from_frame(dev_eui, frame)
            self.downlink_sender.send(app_id, dl)
            sent.append(dl)
            spec = self.registry.get_profile(cfg.family).setting_for_port(dl.f_port)
            if spec is not None and spec.obj_field is not None:
                self._note_sent(dev_eui, dl, now)
            text = dl.data.decode("ascii", "replace")
            detail = f"fPort={dl.f_port} data={text!r} {dl.note}".strip()
            if source:
                detail = f"{source} {detail}".strip()
            self._log_event(now, dev_eui, cfg.name, "downlink", True, detail)
            print(f"{now:%Y-%m-%d %H:%M:%S} {cfg.name:<10} downlink >>> "
                  f"fPort={dl.f_port} data={text!r} {dl.note}".rstrip(), flush=True)
        return sent

    def _enforce_downlinks(self, dev_eui: str, cfg: DeviceConfig, obj: dict) -> None:
        """Auto-downlink: compare the ACC settings the device reports in the
        uplink object (acc_threshold / acc_frequency / acc_duration) with the
        desired `threshold` / `frequency` / `duration` from the config and send
        the mismatched ones. Call with the lock held, on sensor-data uplinks."""
        if self.downlink_sender is None or dev_eui in self._dl_bad:
            return
        try:
            frames = desired_frames(cfg, self.registry)
        except ValueError as e:
            self._dl_bad.add(dev_eui)
            log.error("device %s (%s): invalid downlink settings in config, auto-downlink "
                      "disabled until the next config reload: %s", dev_eui, cfg.name, e)
            return
        now = utc_now()
        profile = self.registry.get_profile(cfg.family)
        pending = []
        status = []  # console summary: what the device reports vs. the config
        for f in frames:
            key = (dev_eui, f.f_port)
            spec = profile.setting_for_port(f.f_port)
            name = spec.key
            want = int(f.data.decode("ascii"))
            reported = obj.get(spec.obj_field)
            if reported is None:
                status.append(f"{name}=? (not reported)")
                continue  # this frame didn't carry the field — don't guess
            try:
                rep_wire = int(reported)
            except (TypeError, ValueError):
                continue
            # frequency is shown in Hz (wire code/index in parens), the rest as ints
            if spec.kind == "frequency":
                rep_s = _freq_str(rep_wire, cfg.family, self.registry)
                want_s = _freq_str(want, cfg.family, self.registry)
            else:
                rep_s, want_s = _fmt_num(reported), _fmt_num(want)
            if rep_wire == want:
                self._dl_sent.pop(key, None)  # applied
                status.append(f"{name}={rep_s} ok")
                continue
            if self._resend_blocked(key, f.data, now, cfg):
                status.append(f"{name}={rep_s} want {want_s} (sent, waiting for device)")
                continue
            status.append(f"{name}={rep_s} want {want_s} -> sending")
            pending.append(f)
        if status:
            print(f"    acc settings: {', '.join(status)}", flush=True)
        if not pending:
            return
        try:
            self._send_downlinks_locked(dev_eui, cfg, pending, source="auto")
        except (RuntimeError, ValueError) as e:
            # e.g. no application id known yet — log once, not on every uplink
            self._dl_bad.add(dev_eui)
            log.error("auto-downlink for %s (%s) failed, disabled until the next "
                      "config reload: %s", dev_eui, cfg.name, e)
        except Exception:
            # e.g. broker publish failure: transient, retried on the next uplink
            log.exception("auto-downlink for %s (%s) failed", dev_eui, cfg.name)

    def _confirm_downlinks(self, dev_eui: str, cfg: DeviceConfig, obj: dict, ts: datetime) -> None:
        """Read-back: when the device's uplink reports the value of a downlink we
        sent, log it as applied. Call with the lock held, on sensor-data uplinks."""
        for spec in self.registry.get_profile(cfg.family).auto_settings():
            port = spec.port
            rec = self._dl_sent.get((dev_eui, port))
            if rec is None:
                continue
            reported = obj.get(spec.obj_field)
            try:
                if reported is None or int(reported) != int(rec.data.decode("ascii")):
                    continue
            except (TypeError, ValueError):
                continue
            del self._dl_sent[(dev_eui, port)]
            took = (ts - rec.sent_first).total_seconds()
            detail = (f"fPort={port} {spec.key} wire={_fmt_num(reported)} confirmed by device "
                      f"after {rec.attempts} send(s), {took:.0f} s")
            print(f"{ts:%Y-%m-%d %H:%M:%S} {cfg.name:<10} downlink OK  <<< {detail}", flush=True)
            self._log_event(ts, dev_eui, cfg.name, "downlink_ok", False, detail)

    def _note_sent(self, dev_eui: str, dl: Downlink, now: datetime) -> None:
        key = (dev_eui, dl.f_port)
        rec = self._dl_sent.get(key)
        if rec is not None and rec.data == dl.data:
            rec.attempts += 1
            rec.at = now
        else:
            self._dl_sent[key] = _DlSent(dl.data, now)

    def _resend_blocked(self, key: tuple[str, int], data: bytes, now: datetime,
                        cfg: DeviceConfig) -> bool:
        """True if this exact value was already auto-sent recently (the device
        has not had time to report it back) or too many times."""
        rec = self._dl_sent.get(key)
        if rec is None or rec.data != data:
            return False
        if rec.attempts >= DL_MAX_ATTEMPTS:
            if not rec.gave_up_logged:
                rec.gave_up_logged = True
                log.error("device %s (%s) still reports the wrong value for fPort %d after %d "
                          "auto-downlinks of %r; giving up until the next config reload",
                          key[0], cfg.name, key[1], rec.attempts, data.decode("ascii", "replace"))
            return True
        return (now - rec.at).total_seconds() < DL_RESEND_S

    def _push_changed_downlinks(self) -> None:
        """After a config reload: re-send the desired settings that changed
        (ChirpStack queues a downlink until the device's next uplink, so this
        is safe even for sleeping Class A devices). Call with the lock held."""
        if self.downlink_sender is None:
            return
        for dev_eui, (old_cfg, state) in list(self.devices.items()):
            new_cfg = self.config.for_event(dev_eui, old_cfg.name, old_cfg.family)
            self.devices[dev_eui] = (new_cfg, state)
            try:
                old = {(f.f_port, f.data) for f in desired_frames(old_cfg, self.registry)}
                new_frames = desired_frames(new_cfg, self.registry)
            except ValueError:
                continue  # invalid new values: keep the old ones until fixed
            changed = [f for f in new_frames if (f.f_port, f.data) not in old]
            if not changed:
                continue
            try:
                self._send_downlinks_locked(dev_eui, new_cfg, changed, source="config-reload")
            except (RuntimeError, ValueError) as e:
                log.warning("config-reload downlink for %s (%s) not sent: %s",
                            dev_eui, new_cfg.name, e)
            except Exception:
                # must not break the uplink/watchdog path that triggered the reload
                log.exception("config-reload downlink for %s (%s) failed", dev_eui, new_cfg.name)

    def on_dl_command(self, msg) -> None:
        """MQTT command handler: topic `<dl_topic minus /+>/<devEui-or-name>`,
        payload a JSON object, e.g. {"threshold": 16, "frequency": 50} or
        {"port": 6, "value": "002"}. This is the per-device DL entry point
        the status page will use."""
        prefix = self.dl_topic[:-2] if self.dl_topic.endswith("/+") else self.dl_topic
        identifier = msg.topic[len(prefix):].lstrip("/") if msg.topic.startswith(prefix) else msg.topic
        dev_eui = ""
        try:
            payload = json.loads(msg.payload)
            dev_eui, cfg = self.resolve_device(identifier)
            frames = parse_command_message(payload, cfg.family, registry=self.registry)
            sent = self.send_downlinks(dev_eui, frames, source=f"mqtt {msg.topic}")
            log.info("downlink command on %s: sent %d frame(s) to %s (%s)",
                     msg.topic, len(sent), cfg.name, dev_eui)
        except Exception as e:
            log.error("downlink command on %s failed: %s: %s", msg.topic, type(e).__name__, e)
            print(f"downlink command on {msg.topic} FAILED: {e}", flush=True)
            try:
                self._log_event(utc_now(), dev_eui or identifier.lower(), identifier, "downlink",
                                False, f"error on {msg.topic}: {e}")
            except Exception:
                log.exception("could not log the failed downlink command")

    def _parse_window(self, cfg: DeviceConfig, text: str, what: str) -> Window | None:
        """Parse a window setting; None = always notify (empty, or an invalid one,
        which is reported once per device — a typo must never silence alarms)."""
        text = (text or "").strip()
        if not text:
            return None
        try:
            window = parse_window(text)
            zone(cfg.timezone)
        except ValueError as e:
            key = (what, cfg.dev_eui, text, cfg.timezone)
            if key not in self._warned_windows:
                self._warned_windows.add(key)
                log.error("device %s (%s): %s; %s are sent at any time until it is fixed",
                          cfg.dev_eui, cfg.name, e, what)
            return None
        return window

    def _window(self, cfg: DeviceConfig) -> Window | None:
        """The device's alarm window (None = always notify)."""
        return self._parse_window(cfg, cfg.alarm_window, "alarms")

    def _windowed(self, cfg: DeviceConfig, kind: str) -> bool:
        """Does the alarm window apply to this alarm kind of this device?"""
        if cfg.alarm_window_kinds is not None:
            return kind in cfg.alarm_window_kinds
        rule = self.registry.rule_for(kind)
        return rule.windowed if rule is not None else True

    def _battery_group(self, kind: str) -> bool:
        """Is this alarm kind a member of the battery escalation group?"""
        rule = self.registry.rule_for(kind)
        return rule is not None and rule.group == "battery"

    def _quiet_window(self, cfg: DeviceConfig) -> Window | None:
        """The device's battery quiet window (None = always notify)."""
        return self._parse_window(cfg, cfg.battery_quiet_window, "battery alarms")

    def _quiet_battery(self, cfg: DeviceConfig, kind: str) -> bool:
        """Is this a battery alarm governed by the quiet window (rather than by
        alarm_window, which a battery kind listed in alarm_window_kinds uses)?"""
        return self._battery_group(kind) and not self._windowed(cfg, kind)

    def _in_battery_pause(self, cfg: DeviceConfig, ts: datetime) -> bool:
        """Is `ts` inside the device's battery quiet window?"""
        quiet = self._quiet_window(cfg)
        return quiet is not None and quiet.contains(local_time(ts, cfg.timezone))

    def _release_quiet_battery(self, cfg: DeviceConfig, ts: datetime, state: AlarmState) -> None:
        """Battery alarms are paused at night, not dropped: at the first uplink or
        watchdog tick outside the quiet window, a still-active alarm that was held
        back is notified, so a battery that went low overnight is never left
        unreported — also when the sensor has gone silent since. Only the level
        that reports now is sent (not one superseded within the group); its later
        clear is then sent as usual."""
        held = sorted((k for k in state.suppressed
                       if k in state.active and self._quiet_battery(cfg, str(k))),
                      key=lambda k: k.value)
        if not held or self._in_battery_pause(cfg, ts):
            return
        state.suppressed.difference_update(held)
        for kind in held:
            if kind in state.superseded:
                continue
            detail = state.last_detail.get(kind, "")
            print(f"{ts:%Y-%m-%d %H:%M:%S} {cfg.name:<10} "
                  f">>> {self.registry.label_for(kind)}: LARM — {detail}", flush=True)
            self._emit(cfg, ts, Transition(kind, True, detail), state,
                       note="skickat efter batteripausen")

    def _should_notify(self, cfg: DeviceConfig, ts: datetime, t, state: AlarmState) -> tuple[bool, str]:
        """(send, note): outside the device's alarm window a windowed alarm is not
        sent (the event is still logged, with the note). A clear follows its fire:
        it is dropped only if that fire was suppressed. Battery alarms (not windowed
        kinds) have their own nightly quiet window: a fire inside it is held back
        and sent after the window (_release_quiet_battery) if still active."""
        if not t.active:
            if t.kind in state.suppressed:
                state.suppressed.discard(t.kind)
                if self._quiet_battery(cfg, str(t.kind)):
                    return False, "ej skickat: batterilarm pausat nattetid"
                return False, "ej skickat: larmet var utanför larmtid"
            return True, ""
        if self._quiet_battery(cfg, str(t.kind)):
            # a battery kind not explicitly listed in alarm_window_kinds gets the
            # nightly quiet window instead of the alarm window
            if self._in_battery_pause(cfg, ts):
                state.suppressed.add(t.kind)
                return False, f"batterilarm pausat nattetid {self._quiet_window(cfg)}, ej skickat"
            # the user hears about this level, so the group's recovery notice
            # (sent once, by its first rule) must not be dropped with a held peer
            state.suppressed -= {k for k in state.suppressed if self._battery_group(str(k))}
            return True, ""
        window = self._window(cfg)
        if window is None or not self._windowed(cfg, str(t.kind)):
            return True, ""
        if window.contains(local_time(ts, cfg.timezone)):
            return True, ""
        state.suppressed.add(t.kind)
        return False, f"utanför larmtid {window}, ej skickat"

    # ---- arm/disarm (PWA): fan-out suppression only — evaluation and the event
    # log are untouched, so state and fire-once bookkeeping stay correct ----

    def is_armed(self, dev_eui: str) -> bool:
        """Armed state from SQLite, cached ARMED_TTL_S. Called with _lock held:
        the query is one PK lookup, deliberately short.

        A DB error answers with the last state read for the device (even one
        older than the TTL) instead of assuming armed: a device the user
        switched off must not start notifying because one lookup failed. Only
        a device never read successfully falls back to armed, so a broken DB
        can still silence a *disarmed* device, but never one we know nothing
        about — and the failed lookup is retried on the next transition."""
        hit = self._armed_cache.get(dev_eui)
        if hit and time.monotonic() - hit[0] < ARMED_TTL_S:
            return hit[1]
        armed = True
        if self.event_log:
            try:
                row = self.event_log.get_armed(dev_eui)
                if row:
                    armed = row["armed"]
            except sqlite3.Error:
                if hit is not None:
                    # keep the entry stale on purpose: the next call retries
                    log.exception("armed lookup failed for %s; keeping the last known "
                                  "state (%s)", dev_eui, "armed" if hit[1] else "disarmed")
                    return hit[1]
                log.exception("armed lookup failed for %s; assuming armed (fail safe)", dev_eui)
        self._armed_cache[dev_eui] = (time.monotonic(), armed)
        return armed

    def set_armed(self, dev_eui: str, armed: bool, until: datetime | None = None,
                  user: str = "") -> None:
        """Persist arm/disarm (SQLite, so a config hot-reload never resets it),
        audit it as kind="armed" and notify the followers. The state write runs
        before taking the engine lock; the audit-row insert runs under it."""
        if self.event_log:
            try:
                self.event_log.set_armed(dev_eui, armed, until, user)
            except sqlite3.Error:
                log.exception("could not persist armed state for %s", dev_eui)
        with self._lock:
            self._set_armed_locked(dev_eui, armed, until, user)

    def _set_armed_locked(self, dev_eui: str, armed: bool, until: datetime | None,
                          user: str) -> None:
        self._armed_cache.pop(dev_eui, None)
        old = self.devices.get(dev_eui)
        name = old[0].name if old else ""
        family = old[0].family if old else ""
        cfg = self.config.for_event(dev_eui, name, family)
        if old:
            self.devices[dev_eui] = (cfg, old[1])
        note = f"larm {'på' if armed else 'av'}"
        if not armed and until:
            u = until if until.tzinfo else until.replace(tzinfo=timezone.utc)
            note += f" tills {u.astimezone(timezone.utc):%Y-%m-%d %H:%M UTC}"
        print(f"{utc_now():%Y-%m-%d %H:%M:%S} {cfg.name:<10} 🛡️ {note}", flush=True)
        event_id = self._log_event(utc_now(), dev_eui, cfg.name, "armed", armed, note, user=user)
        if self.notifier:
            try:
                self.notifier.notify(cfg, "armed", armed, note,
                                     registry=self.registry, event_id=event_id)
            except Exception:
                log.exception("enqueue armed notification failed for %s", dev_eui)
        if armed and old and self.notifier:
            # re-arm with a condition still active: notify it again — the level
            # that reports now, not one only latched by its group. A battery
            # alarm inside its quiet window waits for the end of the window
            # (_release_quiet_battery): a snooze that expires at 3 AM must not
            # page about a battery either
            state = old[1]
            now = utc_now()
            deferred = False
            for kind in sorted(state.active - state.superseded, key=lambda k: k.value):
                if self._quiet_battery(cfg, kind.value) and self._in_battery_pause(cfg, now):
                    state.suppressed.add(kind)
                    deferred = True
                    continue
                try:
                    self.notifier.notify(cfg, kind.value, True,
                                         state.last_detail.get(kind, ""),
                                         registry=self.registry, event_id=None)
                except Exception:
                    log.exception("re-notify of %s failed for %s", kind.value, dev_eui)
            if deferred:
                self._persist(dev_eui, state)

    def _rearm_expired_snoozes(self, now: datetime) -> None:
        """Watchdog tick: re-arm devices whose snooze expired and emit the
        re-arm notification — this must work with the web side down."""
        if not self.event_log:
            return
        try:
            expired = self.event_log.expired_snoozes(now)
        except sqlite3.Error:
            log.exception("snooze lookup failed")
            return
        for dev_eui in expired:
            log.info("snooze expired for %s; re-arming", dev_eui)
            try:
                self.event_log.set_armed(dev_eui, True, None, "watchdog")
            except sqlite3.Error:
                # still expired next tick: retry then, without notifying twice
                log.exception("could not persist re-arm for %s", dev_eui)
                continue
            self._set_armed_locked(dev_eui, True, None, user="watchdog")

    def _emit(self, cfg, ts: datetime, t, state: AlarmState, note: str = "") -> None:
        # log first so the row id exists, then notify with it; each step
        # isolated: a DB failure must still notify, with event_id=None
        # (the notifier only enqueues, so it cannot block either).
        # A non-empty `note` on entry means the caller already decided to send.
        if note:
            send = True
        else:
            send, note = self._should_notify(cfg, ts, t, state)
        if send and not t.notify:
            # one recovery notice per group: this clear is logged only
            send = False
            note = "ej skickat: återställningen aviseras en gång"
        if send and not self.is_armed(cfg.dev_eui):
            # disarmed: suppress fan-out only; the event is still logged below
            send = False
            note = "ej skickat: larmet är avstängt"
        detail = f"{t.detail} ({note})" if note else t.detail
        if note:
            print(f"    ({note})", flush=True)
        event_id = self._log_event(ts, cfg.dev_eui, cfg.name, t.kind.value, t.active, detail)
        if self.notifier and send:
            try:
                self.notifier.notify(cfg, t.kind.value, t.active, t.detail,
                                      registry=self.registry, event_id=event_id)
            except Exception:
                log.exception("enqueue notification failed for %s %s", cfg.dev_eui, t.kind.value)

    def _log_event(self, ts: datetime, dev_eui: str, name: str,
                   kind: str, active: bool, detail: str, user: str = "") -> int | None:
        if self.event_log:
            try:
                return self.event_log.log(ts, dev_eui, name, kind, active, detail, user)
            except sqlite3.Error:
                log.exception("event log write failed for %s %s", dev_eui, kind)
        return None

    def snapshot(self) -> dict[str, Any]:
        """Lock-protected in-memory copy of the fleet for the web API. Fast:
        no I/O under the lock, so a slow DB commit or a web request can never
        delay alarm evaluation; mutating the result does not touch the engine.

        `active` lists the alarms that report: a severity only latched by its
        group (`superseded`) is left out, so the web shows "battery low", not
        also a stale "battery empty", once the battery is back in the low band."""
        with self._lock:
            return {dev_eui: {"name": cfg.name, "family": cfg.family,
                              "state": self._reported(state.snapshot())}
                    for dev_eui, (cfg, state) in self.devices.items()}

    @staticmethod
    def _reported(snap: dict[str, Any]) -> dict[str, Any]:
        snap["active"] = [k for k in snap["active"] if k not in snap["superseded"]]
        return snap

    def _persist(self, dev_eui: str, state: AlarmState) -> None:
        if self.event_log:
            try:
                snap = state.snapshot()
                cfg = self.devices[dev_eui][0]
                snap["name"], snap["family"] = cfg.name, cfg.family
                self.event_log.save_state(dev_eui, snap)
            except sqlite3.Error:
                log.exception("state persist failed for %s", dev_eui)

    def persist_all(self) -> None:
        with self._lock:
            for dev_eui, (_cfg, state) in self.devices.items():
                self._persist(dev_eui, state)


def _resolve_password(args) -> str | None:
    """--pass leaks to ps and shell history; prefer --pass-file / env var."""
    if args.password:
        log.warning("--pass on the command line is visible in ps and shell history; "
                    "use --pass-file or LORALARM_MQTT_PASSWORD instead")
        return args.password
    if args.pass_file:
        return Path(args.pass_file).read_text().strip()
    password = os.environ.get("LORALARM_MQTT_PASSWORD")
    if getattr(args, "user", None) and not password:
        log.warning("user %r set but no password: set LORALARM_MQTT_PASSWORD or pass "
                    "--pass-file (the broker will likely refuse the connection)", args.user)
    return password


def main() -> int:
    ap = argparse.ArgumentParser(description="loralarm service: live MQTT alarms, watchdog, notifications")
    ap.add_argument("--mqtt", required=True, metavar="HOST",
                    help="Mosquitto host (subscribes application/+/device/+/event/up)")
    ap.add_argument("--port", type=int, default=1883, help="MQTT port (default 1883)")
    ap.add_argument("--tls", action="store_true", help="use TLS for the MQTT connection")
    ap.add_argument("--client-id", default="loralarm-service",
                    help="fixed MQTT client id; with a persistent session the broker queues "
                         "QoS>=1 uplinks while the service is down (must be unique per broker)")
    ap.add_argument("--user", default=os.environ.get("LORALARM_MQTT_USER"),
                    help="Mosquitto username (or env LORALARM_MQTT_USER)")
    ap.add_argument("--pass", dest="password", default=None,
                    help="Mosquitto password (avoid: visible in ps/history)")
    ap.add_argument("--pass-file", default=None,
                    help="file with the Mosquitto password (first line)")
    ap.add_argument("--config", required=True,
                    help="per-device config JSON (e.g. devices.json; see devices.example.json)")
    ap.add_argument("--db", default="loralarm.db", help="SQLite events log (default ./loralarm.db)")
    ap.add_argument("--ntfy-url", default=os.environ.get("LORALARM_NTFY_URL"),
                    help="ntfy base URL, self-hosted recommended (or env LORALARM_NTFY_URL); "
                         "no default — the public ntfy.sh with a guessable topic is readable by anyone")
    ap.add_argument("--ntfy-token", default=os.environ.get("LORALARM_NTFY_TOKEN"),
                    help="Bearer token for a self-hosted ntfy that requires auth")
    ap.add_argument("--watchdog-interval", type=float, default=300.0,
                    help="seconds between watchdog checks (default 300)")
    ap.add_argument("--dl-topic", default=os.environ.get("LORALARM_DL_TOPIC", DEFAULT_DL_TOPIC),
                    help="MQTT topic for per-device downlink commands, subscribed as "
                         "'<topic>/<devEui-or-name>' with a JSON payload "
                         '({"threshold":16,"frequency":50} or {"port":6,"value":"002"}); '
                         "default loralarm/down/+; pass '' to disable downlinks")
    ap.add_argument("--gateway-topic",
                    default=os.environ.get("LORALARM_GATEWAY_TOPIC", ",".join(GATEWAY_TOPICS)),
                    help="MQTT topic(s) where the gateway bridge reports its stats, "
                         "comma-separated; every message counts as that gateway's heartbeat "
                         "(default %(default)s — ChirpStack v4 and v3; the id is the topic's "
                         "second level). Pass '' to disable gateway surveillance")
    ap.add_argument("--gateway-stale", type=float,
                    default=float(os.environ.get("LORALARM_GATEWAY_STALE", GATEWAY_STALE_S)),
                    help="seconds without a gateway heartbeat that count as a lost gateway "
                         "(default %(default)s, must be > 0); while a gateway is lost the "
                         "device watchdog pauses, so users are not alarmed about the silence")
    ap.add_argument("--gateway-remind", type=float,
                    default=float(os.environ.get("LORALARM_GATEWAY_REMIND", GATEWAY_REMIND_S)),
                    help="seconds between repeated alerts about a gateway that stays lost "
                         "(default %(default)s); 0 disables the reminder")
    ap.add_argument("--web", action="store_true",
                    help="enable the web layer: Web Push channel on its own worker plus the "
                         "FastAPI/PWA app in a uvicorn thread on --web-host:--web-port "
                         "(VAPID keys from LORALARM_VAPID_PRIVATE_KEY / LORALARM_VAPID_SUB; "
                         "fastapi/uvicorn/pywebpush from requirements-web.txt)")
    ap.add_argument("--web-host", default=os.environ.get("LORALARM_WEB_HOST", "127.0.0.1"),
                    help="web app bind address (default 127.0.0.1 — the Cloudflare tunnel "
                         "forwards to it; never bind 0.0.0.0)")
    ap.add_argument("--web-insecure-cookie", action="store_true",
                    help="local development only: do not mark the session cookie Secure "
                         "(browsers drop Secure cookies on plain http://localhost)")
    ap.add_argument("--web-port", type=int, default=int(os.environ.get("LORALARM_WEB_PORT", "8080")),
                    help="web app port (default 8080)")
    ap.add_argument("--static", default=os.environ.get("LORALARM_WEB_STATIC", ""),
                    help="directory with the PWA static files (index.html, sw.js, "
                         "manifest.webmanifest); API-only when empty")
    ap.add_argument("--dry-run", action="store_true",
                    help="log notifications instead of sending ntfy/Pushover")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if not args.ntfy_url:
        ap.error("--ntfy-url (or LORALARM_NTFY_URL) is required — "
                 "do not use the public ntfy.sh with guessable topics")
    # 0 or a negative threshold would make every gateway lost on the first tick
    if not args.gateway_stale > 0:
        ap.error(f"--gateway-stale must be > 0 seconds (got {args.gateway_stale})")
    if args.gateway_remind < 0:
        ap.error(f"--gateway-remind must not be negative (got {args.gateway_remind})")
    password = _resolve_password(args)

    try:
        import paho.mqtt.client as mqtt  # noqa: F401 — availability check
    except ImportError:
        print("paho-mqtt is not installed: pip install -r requirements.txt", file=sys.stderr)
        return 2

    config = Config.load(args.config)
    event_log = EventLog(args.db)
    seed_web_users(event_log, config)
    webpush = None
    if args.web:
        from .webpush import WebPushWorker
        vapid_sub = os.environ.get("LORALARM_VAPID_SUB", "mailto:admin@loralarm.org")
        webpush = WebPushWorker(
            event_log,
            vapid_private_key=os.environ.get("LORALARM_VAPID_PRIVATE_KEY"),
            vapid_claims={"sub": vapid_sub},
            dry_run=args.dry_run)
        webpush.start()
    notifier = Notifier(ntfy_url=args.ntfy_url, dry_run=args.dry_run,
                        ntfy_token=args.ntfy_token, webpush=webpush)
    dl_topic = args.dl_topic or ""
    gateway_topics = [t.strip() for t in (args.gateway_topic or "").split(",") if t.strip()]
    engine = Engine(config, event_log, notifier, config_path=args.config, dl_topic=dl_topic,
                    gateway_stale_s=args.gateway_stale, gateway_remind_s=args.gateway_remind,
                    gateway_watch=bool(gateway_topics))
    engine.seed()
    notifier.start()
    web_server = None
    if args.web:
        from .webapp import WebServer, create_app
        app = create_app(engine, event_log, webpush=webpush, static_dir=args.static or None,
                         cookie_secure=not args.web_insecure_cookie)
        web_server = WebServer(app, host=args.web_host, port=args.web_port)
        web_server.start()
        log.info("web app listening on %s:%d", args.web_host, args.web_port)

    subscriptions = [(topic, engine.on_gateway_message) for topic in gateway_topics]
    if dl_topic:
        subscriptions.append((dl_topic, engine.on_dl_command))
    if gateway_topics:
        log.info("gateway surveillance on %s: %d configured gateway(s), lost after %.0f s "
                 "without a heartbeat", ", ".join(gateway_topics),
                 len(config.gateways), args.gateway_stale)
    client = mqttclient.make_client(
        args.mqtt, args.port, args.user, password,
        on_uplink=lambda msg: engine.on_uplink(Uplink.from_json(msg.payload)),
        tls=args.tls,
        client_id=args.client_id, persistent=True,
        on_connect=lambda reason_code: engine.set_broker_connected(reason_code == 0),
        on_disconnect=lambda _reason_code: engine.set_broker_connected(False),
        extra_subscriptions=tuple(subscriptions),
    )
    if dl_topic:
        # the engine publishes downlinks through the same broker connection
        engine.downlink_sender = DownlinkSender(client)
    mqttclient.connect_loop(client, args.mqtt, args.port)
    client.loop_start()

    stop = threading.Event()

    def _stop_handler(_signum, _frame):
        log.info("signal received, shutting down")
        stop.set()

    signal.signal(signal.SIGTERM, _stop_handler)
    signal.signal(signal.SIGINT, _stop_handler)

    log.info("service running: watchdog every %.0f s, events -> %s",
             args.watchdog_interval, args.db)
    disconnected_since: float | None = None
    try:
        while not stop.wait(args.watchdog_interval):
            engine.watchdog_tick()
            if webpush is not None:
                # an iOS subscription outlives its app installation and keeps
                # answering 201: only the missing ack reveals it (report only)
                webpush.report_stale()
            if client.is_connected():
                disconnected_since = None
            else:
                # paho auto-reconnects, but if the broker stays down the
                # service is deaf: exit non-zero so systemd restarts it
                if disconnected_since is None:
                    disconnected_since = time.monotonic()
                    log.warning("broker connection lost; waiting up to %.0f s for reconnect",
                                MAX_DISCONNECTED_S)
                elif time.monotonic() - disconnected_since > MAX_DISCONNECTED_S:
                    log.critical("broker %s:%s unreachable for %.0f s — exiting for restart",
                                 args.mqtt, args.port, MAX_DISCONNECTED_S)
                    return 1
    finally:
        engine.persist_all()
        if web_server is not None:
            web_server.stop()
        if webpush is not None:
            webpush.close()
        notifier.close()
        client.loop_stop()
        client.disconnect()
    return 0
