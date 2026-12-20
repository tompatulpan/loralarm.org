"""Phase 1 data layer: PWA users (config-seeded, tokens hashed), sessions,
subscriptions, push endpoints and acks — all through EventLog."""
from __future__ import annotations

import unittest
from datetime import timedelta

from loralarm.config import Config
from loralarm.events import EventLog, hash_token, utc_now

from .common import DEV_EUI, OTHER_EUI


class UserSeedTest(unittest.TestCase):
    def test_seed_creates_users_with_hashed_tokens_and_config_wins(self):
        log = EventLog(None)
        log.seed_users([{"name": "alice", "token": "secret-1", "role": "admin"},
                        {"name": "bob", "token": "secret-2"}])
        u = log.user_by_token_hash(hash_token("secret-1"))
        self.assertEqual((u["name"], u["role"]), ("alice", "admin"))
        # raw token is nowhere in the DB
        raw = log._conn.execute("select count(*) from users where token_hash = 'secret-1'"
                                ).fetchone()[0]
        self.assertEqual(raw, 0)
        # re-seed without bob: he is disabled, alice's token still works
        log.seed_users([{"name": "alice", "token": "secret-1", "role": "admin"}])
        self.assertIsNone(log.user_by_token_hash(hash_token("secret-2")))
        bob = log._conn.execute("select disabled from users where name='bob'").fetchone()
        self.assertEqual(bob[0], 1)
        # rotating alice's token invalidates the old one
        log.seed_users([{"name": "alice", "token": "secret-3", "role": "user"}])
        self.assertIsNone(log.user_by_token_hash(hash_token("secret-1")))
        self.assertEqual(log.user_by_token_hash(hash_token("secret-3"))["role"], "user")

    def test_seed_empty_disables_everyone(self):
        log = EventLog(None)
        log.seed_users([{"name": "alice", "token": "x"}])
        log.seed_users([])
        self.assertIsNone(log.user_by_token_hash(hash_token("x")))

    def test_swapping_tokens_between_users_works(self):
        log = EventLog(None)
        log.seed_users([{"name": "a", "token": "x"}, {"name": "b", "token": "y"}])
        log.seed_users([{"name": "a", "token": "y"}, {"name": "b", "token": "x"}])
        self.assertEqual(log.user_by_token_hash(hash_token("y"))["name"], "a")
        self.assertEqual(log.user_by_token_hash(hash_token("x"))["name"], "b")

    def test_duplicate_token_rolls_back_and_raises(self):
        import sqlite3
        log = EventLog(None)
        log.seed_users([{"name": "a", "token": "x"}])
        with self.assertRaises(sqlite3.Error):
            log.seed_users([{"name": "a", "token": "x"}, {"name": "b", "token": "x"}])
        self.assertEqual(log.user_by_token_hash(hash_token("x"))["name"], "a")
        self.assertEqual(log._conn.execute("select count(*) from users").fetchone()[0], 1)

    def test_seed_web_users_never_raises_into_the_service(self):
        from loralarm.service import seed_web_users

        class Cfg:
            web_users = [{"name": "a", "token": "x"}, {"name": "b", "token": "x"}]
        seed_web_users(EventLog(None), Cfg())   # logged, not raised
        seed_web_users(None, Cfg())

    def test_config_rejects_bad_entries_without_logging_tokens(self):
        with self.assertLogs("loralarm.config", level="WARNING") as cm:
            cfg = Config({"web_users": [
                {"token": "SECRET-NO-NAME"},
                {"name": "a", "token": "tok-1", "role": "Admin"},
                {"name": "b", "token": "tok-2"},
                {"name": "b", "token": "tok-3"},          # duplicate name
                {"name": "c", "token": "tok-2"},          # duplicate token
            ]})
        self.assertEqual([u["name"] for u in cfg.web_users], ["b"])
        self.assertNotIn("SECRET-NO-NAME", "\n".join(cm.output))
        self.assertNotIn("tok-", "\n".join(cm.output))

    def test_rotated_token_and_disabled_user_lose_their_sessions(self):
        log = EventLog(None)
        log.seed_users([{"name": "a", "token": "x"}, {"name": "b", "token": "y"}])
        a = log.user_by_token_hash(hash_token("x"))["id"]
        b = log.user_by_token_hash(hash_token("y"))["id"]
        sa, sb = log.create_session(a), log.create_session(b)
        log.seed_users([{"name": "a", "token": "x2"}])    # a rotated, b removed
        log.seed_users([{"name": "a", "token": "x2"}, {"name": "b", "token": "y"}])  # b back
        self.assertIsNone(log.resolve_session(sa))
        self.assertIsNone(log.resolve_session(sb))         # not revived by re-adding

    def test_unchanged_reseed_keeps_sessions_and_session_ids_are_hashed(self):
        log = EventLog(None)
        log.seed_users([{"name": "a", "token": "x"}])
        a = log.user_by_token_hash(hash_token("x"))["id"]
        sid = log.create_session(a)
        log.seed_users([{"name": "a", "token": "x"}])
        self.assertEqual(log.resolve_session(sid)["name"], "a")
        stored = log._conn.execute("select id from sessions").fetchone()[0]
        self.assertNotEqual(stored, sid)
        self.assertEqual(stored, hash_token(sid))

    def test_config_parses_web_users(self):
        cfg = Config({"web_users": [{"name": "alice", "token": "t", "role": "admin"},
                                    {"name": "broken"}]})
        self.assertEqual(cfg.web_users,
                         [{"name": "alice", "token": "t", "role": "admin", "groups": []}])


class GroupAccessTest(unittest.TestCase):
    def test_can_access_rules(self):
        from loralarm.events import can_access
        admin = {"role": "admin", "groups": []}
        member = {"role": "user", "groups": ["kund-a"]}
        other = {"role": "user", "groups": []}
        self.assertTrue(all(can_access(u, "") for u in (admin, member, other)))   # ungrouped: everyone
        self.assertTrue(can_access(admin, "kund-a") and can_access(admin, "kund-b"))
        self.assertTrue(can_access(member, "kund-a"))
        self.assertFalse(can_access(member, "kund-b"))
        self.assertFalse(can_access(other, "kund-a"))

    def test_groups_are_stored_and_follow_the_config(self):
        log = EventLog(None)
        log.seed_users([{"name": "alice", "token": "t", "groups": ["b", "a", "a"]}])
        u = log.user_by_token_hash(hash_token("t"))
        self.assertEqual(u["groups"], ["a", "b"])
        sid = log.create_session(u["id"])
        self.assertEqual(log.resolve_session(sid)["groups"], ["a", "b"])
        # an edit in the config applies to the live session immediately
        log.seed_users([{"name": "alice", "token": "t", "groups": ["c"]}])
        self.assertEqual(log.resolve_session(sid)["groups"], ["c"])

    def test_subscribers_respect_groups_and_mutes(self):
        log = EventLog(None)
        log.seed_users([{"name": "admin", "token": "a", "role": "admin"},
                        {"name": "member", "token": "b", "groups": ["kund-a"]},
                        {"name": "other", "token": "c"}])
        ids = {n: log.user_by_token_hash(hash_token(t))["id"]
               for n, t in (("admin", "a"), ("member", "b"), ("other", "c"))}
        self.assertEqual(sorted(log.subscribers(DEV_EUI, "")), sorted(ids.values()))
        self.assertEqual(sorted(log.subscribers(DEV_EUI, "kund-a")),
                         sorted([ids["admin"], ids["member"]]))
        self.assertEqual(sorted(log.subscribers(DEV_EUI, "kund-b")), [ids["admin"]])
        log.set_muted(ids["member"], [DEV_EUI])
        self.assertEqual(log.subscribers(DEV_EUI, "kund-a"), [ids["admin"]])

    def test_recent_can_be_limited_to_devices(self):
        log = EventLog(None)
        log.log(utc_now(), DEV_EUI, "a", "motion", True)
        log.log(utc_now(), OTHER_EUI, "b", "motion", True)
        self.assertEqual(len(log.recent()), 2)
        self.assertEqual([r[6] for r in log.recent(dev_euis=[OTHER_EUI])], [OTHER_EUI])
        self.assertEqual(log.recent(dev_euis=[]), [])

    def test_config_parses_groups_and_device_group(self):
        cfg = Config({"web_users": [{"name": "a", "token": "t", "groups": ["kund-a"]},
                                    {"name": "b", "token": "u", "groups": "kund-a"},
                                    {"name": "c", "token": "v"}],
                      "devices": {DEV_EUI: {"name": "x", "group": "kund-a"}}})
        self.assertEqual([u["groups"] for u in cfg.web_users], [["kund-a"], [], []])
        self.assertEqual(cfg.for_event(DEV_EUI, "", "").group, "kund-a")
        self.assertEqual(cfg.for_event(OTHER_EUI, "", "").group, "")

    def test_old_database_without_groups_column_is_migrated(self):
        import os, sqlite3, tempfile
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "old.db")
            con = sqlite3.connect(path)
            con.execute("CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL "
                        "UNIQUE, token_hash TEXT NOT NULL UNIQUE, role TEXT NOT NULL DEFAULT 'user', "
                        "created_at TEXT NOT NULL, disabled INTEGER NOT NULL DEFAULT 0)")
            con.execute("INSERT INTO users (name, token_hash, created_at) VALUES ('old', 'h', 'x')")
            con.commit()
            con.close()
            log = EventLog(path)
            self.assertEqual(log.user_by_token_hash("h")["groups"], [])
            log._conn.close()


class SessionTest(unittest.TestCase):
    def test_session_lifecycle(self):
        log = EventLog(None)
        log.seed_users([{"name": "alice", "token": "t"}])
        uid = log.user_by_token_hash(hash_token("t"))["id"]
        sid = log.create_session(uid, ttl_hours=1)
        self.assertEqual(log.resolve_session(sid)["name"], "alice")
        log.revoke_session(sid)
        self.assertIsNone(log.resolve_session(sid))
        # revoking all of a user's sessions logs them out everywhere
        s2 = log.create_session(uid)
        log.revoke_user_sessions(uid)
        self.assertIsNone(log.resolve_session(s2))

    def test_expired_session_is_invalid(self):
        log = EventLog(None)
        log.seed_users([{"name": "alice", "token": "t"}])
        uid = log.user_by_token_hash(hash_token("t"))["id"]
        sid = log.create_session(uid, ttl_hours=1)
        # age the session beyond expiry directly in the DB
        log._conn.execute("update sessions set expires_at = ?",
                          ((utc_now() - timedelta(hours=1)).isoformat(),))
        log._conn.commit()
        self.assertIsNone(log.resolve_session(sid))

    def test_disabled_user_is_logged_out_immediately(self):
        log = EventLog(None)
        log.seed_users([{"name": "alice", "token": "t"}])
        uid = log.user_by_token_hash(hash_token("t"))["id"]
        sid = log.create_session(uid)
        log.seed_users([])   # alice removed from config -> disabled
        self.assertIsNone(log.resolve_session(sid))


class SubsEndpointAckTest(unittest.TestCase):
    def test_default_is_follow_all_and_mutes_opt_out(self):
        log = EventLog(None)
        log.seed_users([{"name": "alice", "token": "t"}, {"name": "bob", "token": "u"}])
        alice = log.user_by_token_hash(hash_token("t"))["id"]
        bob = log.user_by_token_hash(hash_token("u"))["id"]
        # nothing chosen: everyone gets every device, including new ones
        self.assertEqual(sorted(log.subscribers(DEV_EUI)), sorted([alice, bob]))
        self.assertEqual(log.get_muted(alice), [])
        log.set_muted(alice, [DEV_EUI])
        self.assertEqual(log.get_muted(alice), [DEV_EUI])
        self.assertEqual(log.subscribers(DEV_EUI), [bob])
        self.assertEqual(sorted(log.subscribers(OTHER_EUI)), sorted([alice, bob]))
        # clearing the mutes goes back to following everything
        log.set_muted(alice, [])
        self.assertEqual(sorted(log.subscribers(DEV_EUI)), sorted([alice, bob]))

    def test_disabled_users_are_not_subscribers(self):
        log = EventLog(None)
        log.seed_users([{"name": "alice", "token": "t"}])
        log.seed_users([])
        self.assertEqual(log.subscribers(DEV_EUI), [])

    def test_endpoint_upsert_and_remove(self):
        log = EventLog(None)
        log.seed_users([{"name": "alice", "token": "t"}])
        uid = log.user_by_token_hash(hash_token("t"))["id"]
        e1 = log.add_endpoint(uid, "https://push.example/aaa", "p", "a", "ua")
        # same endpoint again: refresh keys, same row
        e2 = log.add_endpoint(uid, "https://push.example/aaa", "p2", "a2")
        self.assertEqual(e1, e2)
        self.assertEqual(log.endpoints_for_users([uid])[0]["p256dh"], "p2")
        self.assertTrue(log.remove_endpoint("https://push.example/aaa"))
        self.assertEqual(log.endpoints_for_users([uid]), [])
        self.assertFalse(log.remove_endpoint("https://push.example/aaa"))

    def test_push_ack_idempotent_and_owner_checked(self):
        log = EventLog(None)
        log.seed_users([{"name": "alice", "token": "t"}, {"name": "bob", "token": "u"}])
        alice = log.user_by_token_hash(hash_token("t"))["id"]
        bob = log.user_by_token_hash(hash_token("u"))["id"]
        ep = log.add_endpoint(alice, "https://push.example/aaa", "p", "a")
        self.assertTrue(log.log_push_ack(alice, 7, ep))
        self.assertTrue(log.log_push_ack(alice, 7, ep))
        self.assertEqual(log._conn.execute("select count(*) from push_ack").fetchone()[0], 1)
        # bob cannot ack on alice's endpoint
        self.assertFalse(log.log_push_ack(bob, 8, ep))
        self.assertEqual(log._conn.execute("select count(*) from push_ack").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
