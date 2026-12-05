"""Gateway surveillance (gateways.py): a lost gateway is one alarm for the
admins — never a "no contact" alarm for every sensor behind it."""
from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from loralarm.alarms import AlarmKind, AlarmState
from loralarm.config import Config, GatewayConfig
from loralarm.definitions import builtin_registry
from loralarm.events import EventLog, utc_now
from loralarm.gateways import GatewayTracker, gateway_id_from_topic
from loralarm.service import Engine

from .common import DEV_EUI, OTHER_EUI, make_cfg, make_config, make_uplink, sensor_obj

GW = "a84041ffff1a2b3c"
GW2 = "a84041ffff1a2b3d"


@contextlib.contextmanager
def frozen_clock(clock: list[datetime]):
    """Pin the engine's and the tracker's clock to `clock[0]`. Both read utc_now
    at construction (the tracker measures a never-heard gateway from there) and
    on every tick, so an hour-long outage has to be simulated, not slept."""
    with mock.patch("loralarm.service.utc_now", lambda: clock[0]), \
            mock.patch("loralarm.gateways.utc_now", lambda: clock[0]):
        yield clock


class RecordingNotifier:
    def __init__(self):
        self.calls = []

    def notify(self, cfg, kind, active, detail, registry=None, event_id=None):
        self.calls.append((cfg, kind, active, detail))


def gateway_msg(gateway_id: str, topic: str = "gateway/{id}/event/stats") -> SimpleNamespace:
    return SimpleNamespace(topic=topic.format(id=gateway_id), payload=b"{}")


class GatewayIdFromTopicTest(unittest.TestCase):
    def test_chirpstack_v4_and_v3_topics_name_the_gateway(self):
        self.assertEqual(gateway_id_from_topic(f"gateway/{GW}/event/stats"), GW)
        self.assertEqual(gateway_id_from_topic(f"gateway/{GW}/stats"), GW)
        self.assertEqual(gateway_id_from_topic(f"gateway/{GW.upper()}/rx"), GW)

    def test_a_region_prefix_does_not_hide_the_gateway(self):
        # the real broker publishes eu868/gateway/<id>/event/stats
        self.assertEqual(gateway_id_from_topic(f"eu868/gateway/{GW}/event/stats"), GW)
        self.assertEqual(gateway_id_from_topic(f"eu868/gateway/{GW}/stats"), GW)

    def test_other_topics_have_no_gateway(self):
        for topic in ("", "gateway", "gateway/", "gateway/" + GW, "eu868/gateway/" + GW,
                      "application/x/device/y/event/up", "/gateway/" + GW + "/stats"):
            self.assertEqual(gateway_id_from_topic(topic), "", topic)


class GatewayTrackerTest(unittest.TestCase):
    def test_a_heartbeat_keeps_the_gateway_alive_and_loss_fires_once(self):
        t0 = utc_now()
        tr = GatewayTracker(stale_s=60, now=t0)
        self.assertIsNone(tr.seen(GW, t0))
        self.assertEqual(tr.tick(t0 + timedelta(seconds=59)), [])
        self.assertFalse(tr.any_lost())
        lost = tr.tick(t0 + timedelta(seconds=61))
        self.assertEqual([(t.gateway_id, t.active) for t in lost], [(GW, True)])
        self.assertIn("ingen gateway-händelse", lost[0].detail)
        self.assertTrue(tr.any_lost())
        self.assertEqual(tr.lost(), {GW})
        # one transition per loss, not one per tick
        self.assertEqual(tr.tick(t0 + timedelta(seconds=600)), [])

    def test_the_next_heartbeat_reports_the_recovery(self):
        t0 = utc_now()
        tr = GatewayTracker(stale_s=60, now=t0)
        tr.seen(GW, t0)
        tr.tick(t0 + timedelta(seconds=61))
        back = tr.seen(GW, t0 + timedelta(minutes=10))
        self.assertEqual((back.gateway_id, back.active), (GW, False))
        self.assertIn("åter kontakt efter 00:10:00", back.detail)
        self.assertIsNone(tr.seen(GW, t0 + timedelta(minutes=11)))   # already alive
        self.assertFalse(tr.any_lost())

    def test_a_configured_gateway_that_never_reports_is_lost(self):
        t0 = utc_now()
        tr = GatewayTracker(stale_s=60, now=t0)
        tr.configure({GW: GatewayConfig(gateway_id=GW, name="Basenhet")})
        lost = tr.tick(t0 + timedelta(seconds=61))
        self.assertEqual([t.gateway_id for t in lost], [GW])
        self.assertIn("aldrig hörd", lost[0].detail)

    def test_an_unlisted_gateway_is_tracked_as_soon_as_it_reports(self):
        t0 = utc_now()
        tr = GatewayTracker(stale_s=60, now=t0)
        tr.configure({})
        tr.seen(GW, t0)
        self.assertEqual(tr.tick(t0 + timedelta(seconds=61))[0].gateway_id, GW)
        self.assertEqual(tr.snapshot(t0)[0]["name"], "")

    def test_a_gateway_keeps_its_own_threshold(self):
        t0 = utc_now()
        tr = GatewayTracker(stale_s=900, now=t0)
        tr.configure({GW: GatewayConfig(gateway_id=GW, stale_s=10)})
        tr.seen(GW2, t0)                                   # default threshold
        self.assertEqual([t.gateway_id for t in tr.tick(t0 + timedelta(seconds=11))], [GW])
        self.assertEqual(tr.tick(t0 + timedelta(seconds=901))[0].gateway_id, GW2)

    def test_snapshot_reports_the_silence_per_gateway(self):
        t0 = utc_now()
        tr = GatewayTracker(stale_s=60, now=t0)
        tr.configure({GW: GatewayConfig(gateway_id=GW, name="Basenhet")})
        tr.seen(GW2, t0)
        rows = tr.snapshot(t0 + timedelta(seconds=30))
        self.assertEqual([r["id"] for r in rows], [GW, GW2])
        self.assertEqual(rows[0]["name"], "Basenhet")
        self.assertIsNone(rows[0]["last_seen"])
        self.assertEqual(rows[1]["last_seen"], t0.isoformat())
        self.assertEqual([r["silent_s"] for r in rows], [30.0, 30.0])
        self.assertEqual([r["lost"] for r in rows], [False, False])

    def test_removing_a_configured_gateway_stops_watching_it(self):
        t0 = utc_now()
        tr = GatewayTracker(stale_s=60, now=t0)
        tr.configure({GW: GatewayConfig(gateway_id=GW), GW2: GatewayConfig(gateway_id=GW2)})
        tr.seen(GW, t0)
        tr.configure({GW2: GatewayConfig(gateway_id=GW2)})    # GW retired
        self.assertIsNone(tr.get(GW))
        self.assertEqual([t.gateway_id for t in tr.tick(t0 + timedelta(seconds=61))], [GW2])
        # a gateway that was never listed is kept: it exists on the air
        tr.seen("a84041ffff000001", t0)
        tr.configure({GW2: GatewayConfig(gateway_id=GW2)})
        self.assertIsNotNone(tr.get("a84041ffff000001"))

    def test_a_gateway_added_later_gets_its_own_clock(self):
        """A listing added hours after startup must not inherit the uptime: a
        typo'd id, or one the ACL does not deliver, would alarm at once."""
        t0 = utc_now()
        tr = GatewayTracker(stale_s=60, now=t0)
        added = t0 + timedelta(hours=5)
        with mock.patch("loralarm.gateways.utc_now", lambda: added):
            tr.configure({GW: GatewayConfig(gateway_id=GW, name="Basenhet")})
        self.assertEqual(tr.tick(added + timedelta(seconds=59)), [])
        lost = tr.tick(added + timedelta(seconds=61))
        self.assertEqual([t.gateway_id for t in lost], [GW])
        self.assertEqual(lost[0].since, added + timedelta(seconds=60))   # not t0 + 60

    def test_retiring_a_lost_gateway_returns_a_clear(self):
        t0 = utc_now()
        tr = GatewayTracker(stale_s=60, now=t0)
        tr.configure({GW: GatewayConfig(gateway_id=GW, name="Basenhet")})
        tr.tick(t0 + timedelta(seconds=61))                    # lost
        retired = tr.configure({})                             # removed from the config
        self.assertEqual([(t.gateway_id, t.active) for t in retired], [(GW, False)])
        self.assertIn("borttagen ur konfigurationen", retired[0].detail)
        self.assertIn("Basenhet", retired[0].detail)

    def test_a_still_lost_gateway_is_reported_again_per_interval(self):
        t0 = utc_now()
        tr = GatewayTracker(stale_s=60, now=t0, remind_s=3600)
        tr.seen(GW, t0)
        self.assertTrue(tr.tick(t0 + timedelta(seconds=61))[0].active)     # lost
        self.assertEqual(tr.tick(t0 + timedelta(minutes=30)), [])          # too early
        again = tr.tick(t0 + timedelta(seconds=61 + 3600))
        self.assertEqual([(t.gateway_id, t.active, t.reminder) for t in again],
                         [(GW, True, True)])
        self.assertIsNone(again[0].since)                      # not a new loss
        self.assertIn("fortfarande", again[0].detail)
        self.assertEqual(tr.tick(t0 + timedelta(seconds=61 + 3600 + 60)), [])
        self.assertEqual(len(tr.tick(t0 + timedelta(seconds=61 + 7200))), 1)

    def test_reminders_can_be_switched_off(self):
        t0 = utc_now()
        tr = GatewayTracker(stale_s=60, now=t0, remind_s=0)
        tr.seen(GW, t0)
        tr.tick(t0 + timedelta(seconds=61))
        self.assertEqual(tr.tick(t0 + timedelta(days=30)), [])

    def test_a_window_without_a_link_does_not_make_every_gateway_lost(self):
        """A broker outage of any length is not a gateway loss: nothing could
        arrive, so nothing may be declared lost (and then 'back' again)."""
        t0 = utc_now()
        tr = GatewayTracker(stale_s=60, now=t0)
        tr.configure({GW: GatewayConfig(gateway_id=GW), GW2: GatewayConfig(gateway_id=GW2)})
        tr.seen(GW, t0)
        tr.seen(GW2, t0)
        outage_start = t0 + timedelta(seconds=30)
        outage_end = t0 + timedelta(hours=2)
        self.assertEqual(tr.tick(outage_start), [])            # nothing yet
        # the engine skips tick() while the link is down; on return the window
        # is skipped in the count instead:
        tr.shift_blind_window(outage_start, outage_end)
        self.assertEqual(tr.tick(outage_end), [])
        self.assertEqual(tr.lost(), set())
        # the 30 s of silence observed before the outage still count: lost 30 s
        # after the link is back, not before
        self.assertEqual(tr.tick(outage_end + timedelta(seconds=29)), [])
        self.assertEqual([t.gateway_id for t in tr.tick(outage_end + timedelta(seconds=31))],
                         [GW, GW2])
        # last_seen stays the honest heartbeat time
        self.assertEqual(tr.get(GW).last_seen, t0)


class BlindWatchdogTest(unittest.TestCase):
    """AlarmState.watchdog itself: `blind` means an uplink cannot arrive."""

    def test_nothing_fires_and_nothing_clears_while_blind(self):
        cfg = make_cfg(watchdog_hours=1)
        st = AlarmState(last_seen=utc_now() - timedelta(hours=3))
        self.assertEqual(st.watchdog(cfg, utc_now(), blind=True), [])
        self.assertEqual(st.active, set())
        st.active.add(AlarmKind.STALE)                     # already reported
        self.assertEqual(st.watchdog(cfg, utc_now(), blind=True), [])
        self.assertIn(AlarmKind.STALE, st.active)          # kept, not cleared

    def test_the_blind_window_is_skipped_in_the_count_but_last_seen_stays_true(self):
        cfg = make_cfg(watchdog_hours=1)
        start = utc_now() - timedelta(hours=5)
        end = start + timedelta(hours=4, minutes=30)
        st = AlarmState(last_seen=start)
        self.assertTrue(st.shift_blind_window(start, end))
        self.assertEqual(st.last_seen, start)                  # the honest uplink time
        self.assertEqual(st.watchdog_reference(), end)         # 4.5 h do not count
        self.assertEqual(st.watchdog(cfg, end), [])            # fresh watchdog period
        self.assertNotIn(AlarmKind.STALE, st.active)
        self.assertEqual(st.watchdog(cfg, end + timedelta(hours=1, minutes=1))[0].kind,
                         AlarmKind.STALE)
        # a device that was never heard has nothing to skip
        self.assertFalse(AlarmState().shift_blind_window(start, end))

    def test_a_device_heard_inside_the_window_is_not_shifted(self):
        start = utc_now() - timedelta(hours=5)
        heard = start + timedelta(hours=2)                     # another gateway delivered
        st = AlarmState(last_seen=heard)
        self.assertFalse(st.shift_blind_window(start, start + timedelta(hours=4)))
        self.assertIsNone(st.silence_ref)
        self.assertEqual(st.watchdog_reference(), heard)

    def test_the_reference_never_moves_past_the_end_of_the_window(self):
        start = utc_now() - timedelta(hours=5)
        end = start + timedelta(hours=4)
        st = AlarmState(last_seen=start - timedelta(hours=10))  # silent long before
        st.shift_blind_window(start, end)
        self.assertLessEqual(st.watchdog_reference(), end)
        # 14 h silent, 4 h of them unexplained: 10 h count
        cfg = make_cfg(watchdog_hours=9)
        self.assertEqual(st.watchdog(cfg, end)[0].kind, AlarmKind.STALE)

    def test_an_uplink_resets_the_skipped_reference(self):
        start = utc_now() - timedelta(hours=5)
        st = AlarmState(last_seen=start)
        st.shift_blind_window(start, start + timedelta(hours=4))
        st.update(make_cfg(), make_uplink(obj=sensor_obj(), time=utc_now()),
                  builtin_registry())
        self.assertIsNone(st.silence_ref)
        self.assertEqual(st.watchdog_reference(), st.last_seen)


class EngineGatewayTest(unittest.TestCase):
    def make_engine(self, gateways=None, *, stale_s=60.0, watchdog_hours=1, **engine_kwargs):
        log = EventLog(None)
        log.seed_users([{"name": "anna", "token": "admin-token-" + "a" * 32, "role": "admin"},
                        {"name": "bosse", "token": "user-token-" + "b" * 32, "role": "user"}])
        cfg = make_config(gateways=gateways, defaults={"watchdog_hours": watchdog_hours})
        return Engine(cfg, log, RecordingNotifier(), gateway_stale_s=stale_s,
                      **engine_kwargs), log

    def kinds(self, engine) -> list[tuple[str, bool]]:
        return [(c[1], c[2]) for c in engine.notifier.calls]

    def test_without_gateway_topics_the_configured_gateways_are_not_tracked(self):
        # --gateway-topic '' : nothing can be heard, so nothing may be lost
        clock = [utc_now() - timedelta(hours=10)]
        with frozen_clock(clock):
            engine, _log = self.make_engine(gateways={GW: {"name": "Basenhet"}},
                                            gateway_watch=False)
            engine.on_uplink(make_uplink(obj=sensor_obj(), time=clock[0]))
            clock[0] += timedelta(hours=3)
            engine.watchdog_tick()
        self.assertEqual(engine.gateway_snapshot(), [])
        self.assertEqual(self.kinds(engine), [("stale", True)])   # the device watchdog still runs

    def test_a_lost_gateway_alarms_the_admins_and_not_the_devices(self):
        clock = [utc_now() - timedelta(hours=10)]
        with frozen_clock(clock):
            engine, log = self.make_engine(gateways={GW: {"name": "Basenhet"}})
            engine.on_uplink(make_uplink(obj=sensor_obj(), time=clock[0]))
            clock[0] += timedelta(hours=3)      # gateway silent, device silent for 3 h
            self.assertEqual(engine.watchdog_tick(), [])     # users are not alarmed
        self.assertEqual(self.kinds(engine), [("gateway", True)])
        cfg, _kind, _active, detail = engine.notifier.calls[0]
        self.assertTrue(cfg.notify_admins_only)              # admin channel, not the users'
        self.assertEqual((cfg.name, cfg.ntfy_topic), ("Basenhet", "loralarm"))  # from `defaults`
        self.assertIn("ingen gateway-händelse", detail)
        # the gateway alarm is in the audit trail; a device alarm is not
        rows = log._conn.execute("select dev_eui, kind, active, device_name from events").fetchall()
        self.assertEqual(rows, [(GW, "gateway", 1, "Basenhet")])
        self.assertEqual(engine.devices[DEV_EUI][1].active, set())
        self.assertTrue(engine.gateway_snapshot()[0]["lost"])

    def test_silence_while_the_gateway_is_down_does_not_count_for_the_devices(self):
        clock = [utc_now() - timedelta(hours=10)]
        with frozen_clock(clock):
            engine, _log = self.make_engine(gateways={GW: {"name": "Basenhet"}})
            engine.on_uplink(make_uplink(obj=sensor_obj(), time=clock[0]))
            clock[0] += timedelta(minutes=2)
            engine.watchdog_tick()                            # the gateway is lost
            clock[0] += timedelta(hours=3)                    # 3 h: over watchdog_hours=1
            self.assertEqual(engine.watchdog_tick(), [])
            self.assertEqual(self.kinds(engine), [("gateway", True)])
            # the gateway is back: the 3 h without uplinks are not the device's fault
            engine.on_gateway_message(gateway_msg(GW))
            self.assertEqual(self.kinds(engine), [("gateway", True), ("gateway", False)])
            clock[0] += timedelta(seconds=30)
            engine.on_gateway_message(gateway_msg(GW))        # heartbeats keep arriving
            self.assertEqual(engine.watchdog_tick(), [])
            # ... and when it is silent for real again, the watchdog speaks up as before
            clock[0] += timedelta(hours=2)
            engine.on_gateway_message(gateway_msg(GW))
            engine.on_gateway_message(gateway_msg(GW))
            self.assertEqual(engine.watchdog_tick(), [DEV_EUI])
        self.assertEqual(self.kinds(engine)[-1], ("stale", True))
        self.assertEqual(engine.devices[DEV_EUI][1].active, {AlarmKind.STALE})

    def test_a_dead_broker_link_pauses_the_watchdog_too(self):
        clock = [utc_now() - timedelta(hours=10)]
        with frozen_clock(clock):
            engine, _log = self.make_engine()                 # no gateways configured
            engine.on_uplink(make_uplink(obj=sensor_obj(), time=clock[0]))
            engine.set_broker_connected(False)
            clock[0] += timedelta(hours=3)                    # 3 h: over watchdog_hours=1
            self.assertEqual(engine.watchdog_tick(), [])      # no uplink could arrive
            engine.set_broker_connected(True)
            clock[0] += timedelta(minutes=1)
            self.assertEqual(engine.watchdog_tick(), [])      # the gap does not count
            clock[0] += timedelta(hours=2)
            self.assertEqual(engine.watchdog_tick(), [DEV_EUI])
        self.assertEqual(self.kinds(engine), [("stale", True)])

    def test_without_gateway_surveillance_the_watchdog_is_unchanged(self):
        engine, _log = self.make_engine()
        clock = [utc_now() - timedelta(hours=10)]
        with frozen_clock(clock):
            engine.on_uplink(make_uplink(obj=sensor_obj(), time=clock[0]))
            clock[0] += timedelta(hours=3)
            self.assertEqual(engine.watchdog_tick(), [DEV_EUI])
        self.assertEqual(self.kinds(engine), [("stale", True)])
        self.assertEqual(engine.gateway_snapshot(), [])

    def test_a_stale_alarm_that_already_fired_is_kept_and_cleared_by_an_uplink(self):
        """Pausing the watchdog must neither clear nor repeat an alarm the users
        were already told about."""
        clock = [utc_now() - timedelta(hours=10)]
        with frozen_clock(clock):
            engine, _log = self.make_engine(gateways={GW: {"name": "Basenhet"}},
                                            watchdog_hours=1)
            engine.on_uplink(make_uplink(obj=sensor_obj(), time=clock[0]))
            clock[0] += timedelta(minutes=2)
            engine.watchdog_tick()                            # the gateway is lost
            clock[0] += timedelta(hours=3)
            self.assertEqual(engine.watchdog_tick(), [])
            state = engine.devices[DEV_EUI][1]
            state.active.add(AlarmKind.STALE)                 # e.g. fired before the loss
            self.assertEqual(engine.watchdog_tick(), [])      # neither cleared nor repeated
            self.assertIn(AlarmKind.STALE, state.active)
            clock[0] += timedelta(minutes=1)
            engine.on_uplink(make_uplink(obj=sensor_obj(), time=clock[0], f_cnt=2))
            engine.on_gateway_message(gateway_msg(GW))
            engine.watchdog_tick()
        self.assertNotIn(AlarmKind.STALE, state.active)
        self.assertIn(("stale", False), self.kinds(engine))

    def test_a_device_heard_during_the_window_is_not_shifted_into_the_future(self):
        """A second gateway may keep delivering while the first is lost. Such a
        device must keep its real uplink time — shifting it would push last_seen
        ahead of now and delay its watchdog by the length of the outage."""
        clock = [utc_now() - timedelta(hours=10)]
        with frozen_clock(clock):
            engine, _log = self.make_engine(gateways={GW: {"name": "Basenhet"},
                                                      GW2: {"name": "Garage"}})
            engine.on_uplink(make_uplink(obj=sensor_obj(), time=clock[0]))
            engine.on_gateway_message(gateway_msg(GW2))
            clock[0] += timedelta(minutes=2)
            engine.watchdog_tick()                      # GW lost, GW2 alive: blind
            clock[0] += timedelta(hours=3)
            engine.on_uplink(make_uplink(obj=sensor_obj(), time=clock[0], f_cnt=2))
            heard_at = clock[0]
            engine.on_gateway_message(gateway_msg(GW))  # GW back: the window ends
            engine.watchdog_tick()
        state = engine.devices[DEV_EUI][1]
        self.assertEqual(state.last_seen, heard_at)     # honest, not pushed ahead
        self.assertIsNone(state.silence_ref)
        self.assertLessEqual(state.watchdog_reference(), utc_now())

    def test_a_broker_outage_is_not_reported_as_lost_gateways(self):
        """Nothing can arrive without the link, so nothing may be declared lost —
        and after the outage the gateways keep their heartbeat reference."""
        clock = [utc_now() - timedelta(hours=10)]
        with frozen_clock(clock):
            engine, _log = self.make_engine(gateways={GW: {"name": "Basenhet"}})
            engine.on_uplink(make_uplink(obj=sensor_obj(), time=clock[0]))
            engine.on_gateway_message(gateway_msg(GW))
            engine.set_broker_connected(False)
            clock[0] += timedelta(hours=3)              # far over stale_s=60
            engine.watchdog_tick()
            self.assertEqual(self.kinds(engine), [])    # no "gateway lost" alert
            self.assertFalse(engine.gateway_snapshot()[0]["lost"])
            engine.set_broker_connected(True)           # the outage window is skipped
            clock[0] += timedelta(seconds=30)
            engine.watchdog_tick()
            self.assertFalse(engine.gateway_snapshot()[0]["lost"])
            self.assertEqual(self.kinds(engine), [])
            clock[0] += timedelta(seconds=31)           # genuinely silent from here
            engine.watchdog_tick()
        self.assertEqual(self.kinds(engine), [("gateway", True)])

    def test_retiring_a_lost_gateway_is_logged_but_not_announced(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "devices.json"
            live = {"devices": {DEV_EUI: {"name": "sensor3"}},
                    "gateways": {GW: {"name": "Basenhet"}}}
            path.write_text(json.dumps(live))
            log = EventLog(None)
            notifier = RecordingNotifier()
            engine = Engine(Config.load(path), log, notifier, config_path=path,
                            gateway_stale_s=0.0)
            engine.seed()
            engine.watchdog_tick()                       # lost -> announced
            self.assertEqual(self.kinds(engine), [("gateway", True)])

            path.write_text(json.dumps({"devices": {DEV_EUI: {"name": "sensor3"}}}))
            os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 10**9))
            engine.watchdog_tick()                       # reload: the gateway is retired
        rows = log._conn.execute(
            "select kind, active, detail from events order by id").fetchall()
        self.assertEqual([r[0] for r in rows], ["gateway", "gateway"])
        self.assertEqual(rows[1][1], 0)                  # logged as gone ...
        self.assertIn("borttagen", rows[1][2])
        self.assertIn("Basenhet", rows[1][2])
        self.assertEqual(self.kinds(engine), [("gateway", True)])   # ... not "back"
        self.assertEqual(engine.gateway_snapshot(), [])

    def test_gateway_messages_on_other_topics_and_bad_input_are_ignored(self):
        engine, _log = self.make_engine(gateways={GW: {"name": "Basenhet"}})
        engine.on_gateway_message(SimpleNamespace(topic="application/x/device/y/event/up"))
        engine.on_gateway_message(SimpleNamespace(payload=b"no topic at all"))
        engine.on_gateway_message(object())              # no .topic at all
        self.assertFalse(engine.gateway_snapshot()[0]["lost"])
        self.assertIsNone(engine.gateway_snapshot()[0]["last_seen"])
        self.assertEqual(self.kinds(engine), [])

    def test_a_heartbeat_behind_a_region_prefix_counts(self):
        # the real broker publishes eu868/gateway/<id>/event/stats
        engine, _log = self.make_engine(gateways={GW: {"name": "Basenhet"}})
        engine.on_gateway_message(gateway_msg(GW, "eu868/gateway/{id}/event/stats"))
        self.assertIsNotNone(engine.gateway_snapshot()[0]["last_seen"])

    def test_an_unconfigured_gateway_shows_up_once_it_reports(self):
        engine, _log = self.make_engine()
        engine.on_gateway_message(gateway_msg(GW2))
        rows = engine.gateway_snapshot()
        self.assertEqual([(r["id"], r["lost"]) for r in rows], [(GW2, False)])

    def test_a_config_reload_adds_and_renames_gateways(self):
        engine, _log = self.make_engine()
        self.assertEqual(engine.gateway_snapshot(), [])
        engine.gateways.configure({OTHER_EUI: GatewayConfig(gateway_id=OTHER_EUI,
                                                            name="Basenhet 2")})
        rows = engine.gateway_snapshot()
        self.assertEqual([(r["id"], r["name"]) for r in rows], [(OTHER_EUI, "Basenhet 2")])


class GatewayCliTest(unittest.TestCase):
    """The intervals are checked before anything connects: a threshold of 0 (or
    less) would make every gateway lost on the first tick."""

    def run_main(self, *extra: str) -> int:
        from loralarm import service
        argv = ["loralarm", "--mqtt", "broker.invalid", "--config", "unused.json",
                "--ntfy-url", "http://ntfy.invalid", *extra]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch("builtins.print"), \
                mock.patch("sys.stderr"):
            return service.main()

    def test_a_non_positive_threshold_is_rejected(self):
        for bad in ("0", "-1", "nan"):
            with self.assertRaises(SystemExit) as ctx:
                self.run_main("--gateway-stale", bad)
            self.assertEqual(ctx.exception.code, 2, bad)

    def test_a_negative_reminder_interval_is_rejected(self):
        with self.assertRaises(SystemExit) as ctx:
            self.run_main("--gateway-remind", "-60")
        self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
