"""Tests for config layering, env-var secret expansion and validation warnings."""
from __future__ import annotations

import os
import unittest
from unittest import mock

from loralarm.config import Config, DeviceConfig

from .common import DEV_EUI, OTHER_EUI, make_config


class LayeringTest(unittest.TestCase):
    def test_defaults_family_device_precedence(self):
        cfg = make_config(
            devices={DEV_EUI: {"name": "sensor3", "ntfy_topic": "sensor3"}},
            defaults={"ntfy_topic": "loralarm", "watchdog_hours": 24},
            families={"RAK4631": {"batt_full_v": 4.2, "ntfy_topic": "family-topic"}},
        )
        dc = cfg.for_event(DEV_EUI, "chirp-name", "RAK4631")
        self.assertEqual(dc.ntfy_topic, "sensor3")      # device wins
        self.assertEqual(dc.batt_full_v, 4.2)           # family wins over defaults
        self.assertEqual(dc.watchdog_hours, 24)         # defaults
        self.assertEqual(dc.name, "sensor3")            # config name wins over ChirpStack name

    def test_name_falls_back_to_chirpstack_device_name(self):
        cfg = make_config(devices={DEV_EUI: {}})
        dc = cfg.for_event(DEV_EUI, "sensor3-from-chirpstack", "RAK4631")
        self.assertEqual(dc.name, "sensor3-from-chirpstack")

    def test_device_keys_are_lowercased(self):
        cfg = Config({"devices": {DEV_EUI.upper(): {"name": "sensor3", "ntfy_topic": "abc"}}})
        dc = cfg.for_event(DEV_EUI, "", "")
        self.assertEqual(dc.ntfy_topic, "abc")

    def test_family_defaults_builtin(self):
        cfg = make_config()
        dc = cfg.for_event(OTHER_EUI, "sensor16", "RAK3172-BAT")
        self.assertEqual(dc.batt_full_v, 3.1)  # built-in FAMILY_DEFAULTS, not from JSON

    def test_configured_family_wins_over_the_event_string(self):
        # the devEUI entry is the source of truth: a ChirpStack device-profile
        # name on the event (renamed profile, wrong profile on the device)
        # must not override the configured family
        cfg = make_config(devices={DEV_EUI: {"name": "sensor3", "family": "RAK4631"}})
        dc = cfg.for_event(DEV_EUI, "sensor3", "RAK3172-BAT")
        self.assertEqual(dc.family, "RAK4631")
        self.assertEqual(dc.circuit_mode, "event")  # RAK4631 semantics, not RUI3

    def test_family_falls_back_to_the_event_string_when_unset(self):
        # an entry without "family" (or no entry at all) still routes by the
        # string the caller carries — the profile name on the uplink path
        cfg = make_config(devices={DEV_EUI: {"name": "sensor3"}})
        self.assertEqual(cfg.for_event(DEV_EUI, "sensor3", "RAK3172-BAT").family,
                         "RAK3172-BAT")

    def test_unknown_key_warns(self):
        with self.assertLogs("loralarm.config", level="WARNING") as cm:
            Config({"defaults": {"ntfy_topc": "typo"}})
        self.assertTrue(any("ntfy_topc" in line for line in cm.output))

    def test_wrong_type_warns(self):
        with self.assertLogs("loralarm.config", level="WARNING") as cm:
            cfg = make_config(devices={DEV_EUI: {"watchdog_hours": "a day"}})
            cfg.for_event(DEV_EUI, "", "")
        self.assertTrue(any("watchdog_hours" in line for line in cm.output))

    def test_negative_battery_hysteresis_warns_and_resets(self):
        cfg = make_config(devices={DEV_EUI: {"batt_alarm_hysteresis_v": -0.1}})
        with self.assertLogs("loralarm.config", level="WARNING") as cm:
            dc = cfg.for_event(DEV_EUI, "", "")
        self.assertEqual(dc.batt_alarm_hysteresis_v, 0.0)
        self.assertTrue(any("batt_alarm_hysteresis_v" in line for line in cm.output))

    def test_battery_warn_not_above_empty_warns_once(self):
        cfg = make_config(devices={DEV_EUI: {"batt_warn_v": 2.7, "batt_empty_v": 2.8}})
        with self.assertLogs("loralarm.config", level="WARNING") as cm:
            cfg.for_event(DEV_EUI, "", "")
            cfg.for_event(DEV_EUI, "", "")
        self.assertEqual(sum("batt_warn_v" in line for line in cm.output), 1)

    def test_wrong_type_falls_back_to_lower_layer(self):
        cfg = make_config(devices={DEV_EUI: {"temp_alarm_min_c": "cold", "watchdog_hours": True}},
                          families={"RAK4631": {"temp_alarm_min_c": 2.0}})
        with self.assertLogs("loralarm.config", level="WARNING"):
            dc = cfg.for_event(DEV_EUI, "", "RAK4631")
        self.assertEqual(dc.temp_alarm_min_c, 2.0)   # family value, not the bad string
        self.assertEqual(dc.watchdog_hours, DeviceConfig.watchdog_hours)  # bool is not a number

    def test_temp_alarm_defaults(self):
        dc = make_config(devices={DEV_EUI: {}}).for_event(DEV_EUI, "", "")
        self.assertEqual(dc.temp_alarm_min_c, 0.0)
        self.assertIsNone(dc.temp_alarm_max_c)
        self.assertEqual(dc.temp_alarm_hysteresis_c, 0.0)

    def test_batt_alarm_hysteresis_default_and_override(self):
        dc = make_config(devices={DEV_EUI: {}}).for_event(DEV_EUI, "", "")
        self.assertEqual(dc.batt_alarm_hysteresis_v, 0.0)  # today's clear-at-threshold
        dc = make_config(devices={DEV_EUI: {"batt_alarm_hysteresis_v": 0.1}}).for_event(DEV_EUI, "", "")
        self.assertEqual(dc.batt_alarm_hysteresis_v, 0.1)
        # fleet-wide placement: defaults covers devices that set nothing themselves
        cfg = make_config(devices={DEV_EUI: {}}, defaults={"batt_alarm_hysteresis_v": 0.1})
        self.assertEqual(cfg.for_event(DEV_EUI, "", "").batt_alarm_hysteresis_v, 0.1)

    def test_circuit_mode_by_family_and_partial_family_override(self):
        cfg = make_config(devices={DEV_EUI: {}},
                          families={"RAK4631": {"batt_warn_v": 3.6}})
        rak = cfg.for_event(DEV_EUI, "s", "RAK4631")
        self.assertEqual(rak.circuit_mode, "event")
        self.assertEqual(rak.batt_warn_v, 3.6)
        self.assertEqual(rak.tk_correction_c, 8.0)  # built-in family key survives
        self.assertEqual(cfg.for_event(DEV_EUI, "s", "RAK3172-BAT").circuit_mode, "level")

    def test_device_can_override_circuit_mode(self):
        cfg = make_config(devices={DEV_EUI: {"circuit_mode": "level"}})
        self.assertEqual(cfg.for_event(DEV_EUI, "s", "RAK4631").circuit_mode, "level")

    def test_motion_defaults_and_device_override(self):
        dc = make_config().for_event(DEV_EUI, "s", "RAK4631")
        self.assertEqual((dc.motion_mode, dc.motion_window_s, dc.motion_min_detections),
                         ("event", 30.0, 1))
        cfg = make_config(devices={DEV_EUI: {"motion_mode": "level",
                                             "motion_min_detections": 3,
                                             "motion_window_s": 30}})
        dc = cfg.for_event(DEV_EUI, "s", "RAK4631")
        self.assertEqual((dc.motion_mode, dc.motion_window_s, dc.motion_min_detections),
                         ("level", 30.0, 3))

    def test_wrong_type_motion_key_falls_back(self):
        cfg = make_config(devices={DEV_EUI: {"motion_min_detections": True}})
        with self.assertLogs("loralarm.config", level="WARNING"):
            dc = cfg.for_event(DEV_EUI, "", "")
        self.assertEqual(dc.motion_min_detections, DeviceConfig.motion_min_detections)  # bool rejected


class GatewaySectionTest(unittest.TestCase):
    """`gateways`: the gateways the service watches (gateways.py). Only ids,
    names and an optional threshold — nothing that can break the alarm path."""

    def test_gateways_are_parsed_and_ids_lowercased(self):
        cfg = Config({"gateways": {"A84041FFFF1A2B3C": {"name": "Basenhet", "stale_s": 60}}})
        self.assertEqual(list(cfg.gateways), ["a84041ffff1a2b3c"])
        gw = cfg.gateways["a84041ffff1a2b3c"]
        self.assertEqual((gw.gateway_id, gw.name, gw.stale_s), ("a84041ffff1a2b3c", "Basenhet", 60))

    def test_an_empty_entry_is_a_watched_gateway_with_defaults(self):
        gw = Config({"gateways": {"a84041ffff1a2b3c": {}}}).gateways["a84041ffff1a2b3c"]
        self.assertEqual((gw.name, gw.stale_s), ("", 0.0))   # 0 = the service default

    def test_bad_entries_warn_and_are_skipped(self):
        with self.assertLogs("loralarm.config", level="WARNING") as cm:
            cfg = Config({"gateways": {"a84041ffff1a2b3c": "Basenhet",
                                       "a84041ffff1a2b3d": {"name": "Ok", "stale": 60,
                                                            "stale_s": True}}})
        self.assertEqual(list(cfg.gateways), ["a84041ffff1a2b3d"])
        self.assertEqual(cfg.gateways["a84041ffff1a2b3d"].name, "Ok")
        self.assertEqual(cfg.gateways["a84041ffff1a2b3d"].stale_s, 0.0)  # bool is not a number
        text = "\n".join(cm.output)
        self.assertIn("stale", text)          # unknown key
        self.assertIn("stale_s", text)        # wrong type
        self.assertIn("expected an object", text)

    def test_a_non_positive_threshold_is_ignored(self):
        """stale_s <= 0 would make the gateway lost on the first tick."""
        with self.assertLogs("loralarm.config", level="WARNING") as cm:
            cfg = Config({"gateways": {"a84041ffff1a2b3c": {"stale_s": 0},
                                       "a84041ffff1a2b3d": {"stale_s": -5}}})
        self.assertEqual([g.stale_s for g in cfg.gateways.values()], [0.0, 0.0])
        self.assertEqual(sum("stale_s" in line for line in cm.output), 2)

    def test_no_section_means_no_watched_gateways(self):
        self.assertEqual(Config({"devices": {}}).gateways, {})

    def test_a_wrong_section_is_ignored(self):
        with self.assertLogs("loralarm.config", level="WARNING") as cm:
            cfg = Config({"gateways": ["a84041ffff1a2b3c"]})
        self.assertEqual(cfg.gateways, {})
        self.assertIn("expected an object", "\n".join(cm.output))

    def test_notify_admins_only_defaults_off_and_is_settable(self):
        self.assertFalse(make_config().for_event(DEV_EUI, "", "").notify_admins_only)
        cfg = make_config(devices={DEV_EUI: {"notify_admins_only": True}})
        self.assertTrue(cfg.for_event(DEV_EUI, "", "").notify_admins_only)
        with self.assertLogs("loralarm.config", level="WARNING"):
            bad = make_config(devices={DEV_EUI: {"notify_admins_only": "yes"}})
            self.assertFalse(bad.for_event(DEV_EUI, "", "").notify_admins_only)


class EnvExpansionTest(unittest.TestCase):
    def test_env_var_expanded(self):
        with mock.patch.dict(os.environ, {"LORALARM_TEST_TOKEN": "s3cret"}):
            cfg = Config({"devices": {DEV_EUI: {"pushover_token": "${LORALARM_TEST_TOKEN}"}}})
            dc = cfg.for_event(DEV_EUI, "", "")
        self.assertEqual(dc.pushover_token, "s3cret")

    def test_unset_env_var_warns_and_expands_empty(self):
        os.environ.pop("LORALARM_UNSET_VAR", None)
        with self.assertLogs("loralarm.config", level="WARNING"):
            cfg = Config({"devices": {DEV_EUI: {"pushover_token": "${LORALARM_UNSET_VAR}"}}})
            dc = cfg.for_event(DEV_EUI, "", "")
        self.assertEqual(dc.pushover_token, "")


if __name__ == "__main__":
    unittest.main()
