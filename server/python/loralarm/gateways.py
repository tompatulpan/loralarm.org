"""Gateway surveillance: is the LoRa gateway behind the broker still there?

Every uplink reaches the service through a gateway. When a gateway dies its
sensors all fall silent, and the per-device watchdog (`alarms.AlarmState.
watchdog`, kind `stale`) would alarm every one of them — one at a time, hours
apart, to every user. That is an alarm storm describing a network fault, not a
sensor fault, so the gateways are tracked separately here:

    any message on a gateway topic (`gateway/<id>/event/stats` on ChirpStack
    v4, `gateway/<id>/stats` on v3, either one behind the bridge's region
    prefix such as `eu868/gateway/<id>/event/stats`) is a heartbeat. Silence longer than the
    gateway's `stale_s` is one alert to the admins ("gateway lost"), repeated
    as a reminder every `remind_s` while it lasts, and while any gateway is
    lost the device watchdog is paused (service.Engine): the silence is
    explained, so it is not reported per device.

Two clocks per gateway: `last_seen` is the honest heartbeat time (shown to the
admin), `silence_ref` is where the silence is measured from — it is moved
forward by a window in which *nothing* could arrive (a broker outage, see
`shift_blind_window`), so an outage is not mistaken for a lost gateway.

Only the heartbeat is kept, in memory: a restart re-learns every gateway from
its next stats message, and a gateway that is *configured* (config.py
`gateways`) alarms even if it never reported at all since it was added.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .alarms import format_duration
from .config import GatewayConfig
from .events import utc_now

# no heartbeat for this long = the gateway is gone (gateway bridges send stats
# every 30-60 s, so this is many missed heartbeats, not one hiccup)
GATEWAY_STALE_S = 300.0

# a gateway that stays lost is reported again this often: the device watchdog is
# paused for every sensor behind it, so "told once" would hide a silent hole
GATEWAY_REMIND_S = 12 * 3600.0

# where the gateway bridge reports its stats: ChirpStack v4 and v3, each with and
# without the bridge's region prefix (`eu868/gateway/<id>/event/stats`).
# Subscribing to all is harmless — the ones a bridge does not use never match.
GATEWAY_TOPICS = ("gateway/+/event/stats", "gateway/+/stats",
                  "+/gateway/+/event/stats", "+/gateway/+/stats")


def gateway_id_from_topic(topic: str) -> str:
    """The gateway id of a `[<prefix>/]gateway/<id>/...` topic ('' for any other
    topic): the level after the `gateway` level, wherever the bridge's region
    prefix puts it."""
    parts = (topic or "").split("/")
    if "gateway" not in parts:
        return ""
    i = parts.index("gateway")
    if len(parts) < i + 3 or not all(parts[:i]):
        return ""
    return parts[i + 1].strip().lower()


@dataclass
class Gateway:
    gateway_id: str
    name: str = ""
    stale_s: float = GATEWAY_STALE_S
    last_seen: datetime | None = None       # honest heartbeat time (admin display)
    silence_ref: datetime | None = None     # silence measured from here; None = last_seen/added_at
    added_at: datetime | None = None        # when it entered the tracking (not service start)
    lost: bool = False
    lost_at: datetime | None = None
    reminded_at: datetime | None = None
    configured: bool = False                # listed in the config's `gateways`


@dataclass
class GatewayTransition:
    """One change of a gateway's liveness; active=True means "lost".

    `since` is when the silence became suspicious (`reference + stale_s`), not
    when the tick noticed it: the engine measures the interval in which no
    uplink could arrive from there, so a 10-minute tick interval does not count
    as 10 minutes of device silence. It is None for a reminder.
    """
    gateway_id: str
    active: bool
    detail: str
    since: datetime | None = None
    reminder: bool = False


class GatewayTracker:
    """Heartbeat bookkeeping for the fleet's gateways.

    Thread-safe: the paho network thread calls `seen()` for every gateway
    message while the watchdog thread calls `tick()`; both mutate the same
    state, so every entry point takes the tracker's own lock (it is never held
    while calling out — the engine emits the transitions).
    """

    def __init__(self, stale_s: float = GATEWAY_STALE_S, now: datetime | None = None,
                 remind_s: float = GATEWAY_REMIND_S):
        self.stale_s = float(stale_s)
        self.remind_s = float(remind_s)
        # a gateway with no `added_at` and no heartbeat is measured from here
        self._started = now or utc_now()
        self._gateways: dict[str, Gateway] = {}
        self._lock = threading.Lock()

    def _reference(self, gw: Gateway) -> datetime:
        """Where this gateway's silence is measured from."""
        return gw.silence_ref or gw.last_seen or gw.added_at or self._started

    def configure(self, gateways: dict[str, GatewayConfig] | None) -> list[GatewayTransition]:
        """Apply the config's `gateways` section (also on a hot reload). Each new
        gateway starts its own clock at the moment it is added, so a listing
        added hours after startup does not inherit the service uptime.

        Returns a clear transition for every gateway that is *removed while
        lost*: retiring a gateway must not make a pending alarm disappear
        silently (the engine logs it; a lost gateway is not "back").
        """
        retired: list[GatewayTransition] = []
        with self._lock:
            listed = set(gateways or {})
            for gw_id in [g for g, gw in self._gateways.items()
                          if gw.configured and g not in listed]:
                gw = self._gateways.pop(gw_id)
                if gw.lost:
                    retired.append(GatewayTransition(
                        gw_id, False,
                        f"{gw.name or gw_id} borttagen ur konfigurationen — "
                        f"ingen gateway-händelse på "
                        f"{format_duration(utc_now() - self._reference(gw))}"))
            for gw_id, gw_cfg in (gateways or {}).items():
                gw = self._gateways.get(gw_id)
                if gw is None:
                    gw = self._gateways[gw_id] = Gateway(gateway_id=gw_id,
                                                         stale_s=self.stale_s,
                                                         added_at=utc_now())
                gw.configured = True
                gw.name = gw_cfg.name or gw.name
                gw.stale_s = gw_cfg.stale_s or self.stale_s
        return retired

    def get(self, gateway_id: str) -> Gateway | None:
        with self._lock:
            return self._gateways.get((gateway_id or "").strip().lower())

    def seen(self, gateway_id: str, ts: datetime | None = None) -> GatewayTransition | None:
        """Record a heartbeat (a gateway message arrived). Returns the "back
        again" transition when the gateway had been counted as lost."""
        gw_id = (gateway_id or "").strip().lower()
        if not gw_id:
            return None
        ts = ts or utc_now()
        with self._lock:
            gw = self._gateways.get(gw_id)
            if gw is None:
                # a gateway nobody configured: still real, track it from now on
                gw = self._gateways[gw_id] = Gateway(gateway_id=gw_id, stale_s=self.stale_s,
                                                     added_at=ts)
            gap = ts - gw.last_seen if gw.last_seen is not None else None
            gw.last_seen = ts
            gw.silence_ref = None
            if not gw.lost:
                return None
            gw.lost = False
            gw.lost_at = gw.reminded_at = None
            return GatewayTransition(
                gw_id, False,
                f"åter kontakt efter {format_duration(gap)}" if gap else "åter kontakt")

    def tick(self, now: datetime | None = None) -> list[GatewayTransition]:
        """Mark every gateway that has been silent for too long as lost, and
        repeat an alert for one that stays lost: one transition per gateway and
        period, never one per tick.

        Never call this while the broker link is down (`service.Engine` skips
        it): with no link nothing can arrive, so every gateway would look lost.
        """
        now = now or utc_now()
        out: list[GatewayTransition] = []
        with self._lock:
            for gw in self._gateways.values():
                reference = self._reference(gw)
                if gw.lost:
                    if self.remind_s > 0:
                        since = gw.reminded_at or gw.lost_at or reference
                        if now - since >= timedelta(seconds=self.remind_s):
                            gw.reminded_at = now
                            out.append(GatewayTransition(
                                gw.gateway_id, True,
                                f"fortfarande ingen gateway-händelse på "
                                f"{format_duration(now - reference)}", reminder=True))
                    continue
                stale_s = timedelta(seconds=gw.stale_s)
                if now - reference <= stale_s:
                    continue
                gw.lost = True
                gw.lost_at = now
                gw.reminded_at = None
                out.append(GatewayTransition(
                    gw.gateway_id, True,
                    f"ingen gateway-händelse på {format_duration(now - reference)}"
                    + (" (aldrig hörd sedan den lades till)" if gw.last_seen is None else ""),
                    since=reference + stale_s))
        return out

    def shift_blind_window(self, start: datetime, end: datetime) -> None:
        """A window in which nothing could arrive (the broker link was down) must
        not count as gateway silence: without this, reconnecting after an outage
        longer than `stale_s` reports every gateway as lost and then "back".

        `last_seen` stays the honest heartbeat time; only the silenced reference
        moves, and only for gateways not heard inside the window."""
        delta = end - start
        if delta <= timedelta(0):
            return
        with self._lock:
            for gw in self._gateways.values():
                reference = self._reference(gw)
                if reference > start:
                    continue          # heard inside the window: not silent at all
                gw.silence_ref = min(reference + delta, end)

    def lost(self) -> set[str]:
        with self._lock:
            return {gw.gateway_id for gw in self._gateways.values() if gw.lost}

    def any_lost(self) -> bool:
        """True while uplinks may not arrive: one lost gateway is enough, since
        a device may be behind exactly that one."""
        with self._lock:
            return any(gw.lost for gw in self._gateways.values())

    def snapshot(self, now: datetime | None = None) -> list[dict[str, Any]]:
        """For the admin's status page: newest state per gateway, no I/O.
        `silent_s` is the silence the alert is based on; `last_seen` is the last
        heartbeat that actually arrived."""
        now = now or utc_now()
        with self._lock:
            return [{
                "id": gw.gateway_id,
                "name": gw.name,
                "lost": gw.lost,
                "last_seen": gw.last_seen.isoformat() if gw.last_seen else None,
                "silent_s": round((now - self._reference(gw)).total_seconds(), 1),
                "stale_s": gw.stale_s,
            } for gw in sorted(self._gateways.values(), key=lambda g: g.gateway_id)]
