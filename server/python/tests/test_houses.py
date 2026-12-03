"""The house masters in ../../houses are copy-and-edit starting points for
per-house configuration (multi-instance plan, server/deploy/multi-instance-plan.md):
each must load without warnings and resolve to what its _readme promises.
Mirrors test_examples.py, which does the same for the per-type examples."""
from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest import mock

from loralarm.config import Config
from loralarm.downlink import desired_frames

HOUSES = Path(__file__).resolve().parent.parent.parent / "houses"

SHARED = {"LORALARM_PUSHOVER_USER": "u", "LORALARM_PUSHOVER_TOKEN": "t"}

HOUSE_ENV: dict[str, dict[str, str]] = {
    # existing instance: legacy flat layout, two ChirpStack applications
    "villa": {**SHARED,
              "LORALARM_CS_APP_LARM": "app-larm", "LORALARM_CS_APP_SUBLARM": "app-sublarm",
              "LORALARM_WEB_TOKEN_ANNA": "a" * 40, "LORALARM_WEB_TOKEN_BOSSE": "b" * 40},
    # template house: one ChirpStack application, org's own channels
    "stugen": {**SHARED,
               "LORALARM_CS_APP_STUGEN": "app-stugen",
               "LORALARM_WEB_TOKEN_STUGVARD": "s" * 40,
               "LORALARM_WEB_TOKEN_MARIT": "m" * 40,
               "LORALARM_WEB_TOKEN_PELLE": "p" * 40},
    # minimal house: ntfy-only, no PWA users
    "hamn": {**SHARED, "LORALARM_CS_APP_HAMN": "app-hamn"},
}


def load(house: str) -> Config:
    with mock.patch.dict(os.environ, HOUSE_ENV[house]):
        return Config.load(HOUSES / house / "devices.json")


class HousesLoadTest(unittest.TestCase):
    def test_every_house_master_loads_without_warnings(self):
        for house in HOUSE_ENV:
            with self.subTest(house=house), self.assertNoLogs("loralarm", level="WARNING"):
                load(house)

    def test_slugs_match_the_naming_rule(self):
        import re
        for house in HOUSE_ENV:                    # [a-z0-9]+ (plan §2, no -/_)
            self.assertRegex(house, re.compile(r"^[a-z0-9]+$"))


class VillaHouseTest(unittest.TestCase):
    """The legacy instance: two applications, in-house groups, custom profiles."""

    CO2 = "0a0b0c0d0e0f1011"

    def test_devices_groups_and_two_applications(self):
        conf = load("villa")
        self.assertEqual(len(conf.devices), 9)
        groups = {conf.for_event(e, "", v.get("family", "")).group
                  for e, v in conf.devices.items()}
        self.assertEqual(groups, {"hus", "garage"})     # groups stay in-house
        apps = {conf.for_event(e, "", v.get("family", "")).application_id
                for e, v in conf.devices.items()}
        self.assertEqual(apps, {"app-larm", "app-sublarm"})  # two CS applications

    def test_web_users_admin_and_scoped_user(self):
        conf = load("villa")
        self.assertEqual([(u["name"], u["role"]) for u in conf.web_users],
                         [("anna", "admin"), ("bosse", "user")])

    def test_custom_profiles_and_button_actions(self):
        conf = load("villa")
        cfg = conf.for_event(self.CO2, "", "CO2-1")
        self.assertEqual((cfg.kind, cfg.params), ("air", {"co2_scale": 2, "co2_max": 1000}))
        button = conf.for_event("24e124535d243458", "", "Smart Button [Milesight]")
        self.assertEqual([(a["value"], a["target"]) for a in button.actions],
                         [("double press", "relay1"), ("long press", "relay1")])

    def test_motion_settings_still_push_down_to_the_device(self):
        conf = load("villa")
        cfg = conf.for_event("ac1f09fffe1001aa", "", "RAK4631")
        self.assertEqual([(f.f_port, f.data) for f in desired_frames(cfg, conf.registry)],
                         [(5, b"008"), (6, b"047"), (7, b"001")])


class StugenHouseTest(unittest.TestCase):
    """A new template house: one application, the org's own texts, a night door."""

    DOOR = "a84041a5d77bb01"

    def test_own_texts_reach_every_device(self):
        conf = load("stugen")
        self.assertEqual(len(conf.devices), 5)
        for eui, v in conf.devices.items():
            cfg = conf.for_event(eui, "", v.get("family", ""))
            self.assertEqual(cfg.notify_title, "Stugföreningen {name}")
            self.assertEqual(cfg.application_id, "app-stugen")   # ONE application
            self.assertEqual((cfg.pushover_user, cfg.pushover_token), ("u", "t"))

    def test_scoped_users_frost_alarm_and_night_door(self):
        conf = load("stugen")
        self.assertEqual([(u["name"], u["role"]) for u in conf.web_users],
                         [("stugvard", "admin"), ("marit", "user"), ("pelle", "user")])
        frost = conf.for_event("ac1f09fffe77aa01", "", "RAK3172-BAT")
        self.assertEqual((frost.temp_alarm_min_c, frost.temp_alarm_hysteresis_c,
                          frost.watchdog_hours), (-2.0, 1.0, 6))
        door = conf.for_event(self.DOOR, "", "Dragino Switch LDS02")
        self.assertEqual((door.alarm_window, door.watchdog_hours), ("21:00-07:00", 12))


class HamnHouseTest(unittest.TestCase):
    """The minimal house: no web_users, no groups, one ntfy topic via defaults."""

    def test_minimal_house_has_no_pwa_users_and_no_groups(self):
        conf = load("hamn")
        self.assertEqual(len(conf.devices), 3)
        self.assertEqual(conf.web_users, [])
        for eui, v in conf.devices.items():
            cfg = conf.for_event(eui, "", v.get("family", ""))
            self.assertEqual((cfg.group, cfg.ntfy_topic), ("", "hamnpiren"))
            self.assertEqual(cfg.application_id, "app-hamn")

    def test_frost_alarm_and_hysteresis(self):
        conf = load("hamn")
        bod = conf.for_event("ac1f09fffe8e8003", "", "RAK3172-BAT")
        self.assertEqual((bod.name, bod.temp_alarm_min_c, bod.temp_alarm_hysteresis_c,
                          bod.watchdog_hours), ("servicebod", 1.0, 1.0, 6))


if __name__ == "__main__":
    unittest.main()
