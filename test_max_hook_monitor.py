import os
import sqlite3
import threading
import unittest
from contextlib import ExitStack, closing
from unittest.mock import Mock, call, patch

import bot
import max_dialogs as mx


URL = "https://example.org/maxhook"
EMPTY = {"subscriptions": []}
OK = {"subscriptions": [{"url": URL, "update_types": list(mx.HOOK_TYPES)}]}
GET = call("/subscriptions")


class Monitor(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.addCleanup(self.c.close)
        self.c.executescript("CREATE TABLE state(key TEXT PRIMARY KEY,value TEXT);" + mx.SCHEMA)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, MAX_WEBHOOK_URL=URL, MAX_WEBHOOK_SECRET="x"*32))
        stack.enter_context(patch.object(mx, "hook_ready", threading.Event()))
        mx.hook_ready.set()
        self.api = stack.enter_context(patch.object(mx, "call"))
        self.b = Mock(ADMIN_IDS={7}, TgUncertain=bot.TgUncertain)
        mx.put(self.c, "mode", "live")
        mx.put(self.c, "verified", mx.hook_id())

    def run_check(self, *responses):
        self.api.side_effect = responses
        return mx.hook_tick(self.b, self.c)

    def test_normal_no_noise(self):
        for response in [OK, {"subscriptions": [{"url": URL, "update_types": None}]}]:
            self.assertEqual(self.run_check(response), 1800)
        self.assertEqual(self.api.call_args_list, [GET, GET])
        self.b.send.assert_not_called()

    def test_missing_restored_once_and_checked(self):
        for _ in range(2):
            self.assertEqual(self.run_check(EMPTY, {"success": True}, OK), 1800)
            self.run_check(OK)
        post = call("/subscriptions", {"url": URL, "secret": "x"*32,
                                        "update_types": list(mx.HOOK_TYPES)})
        self.assertEqual(self.api.call_args_list, [GET, post, GET, GET]*2)
        self.assertEqual(self.b.send.call_count, 2)
        self.assertIn("восстановлена", self.b.send.call_args.args[1])

    def test_never_overwrite(self):
        for response in [{}, None, {"subscriptions": None}, {"subscriptions": [None]},
                         {"subscriptions": [], "success": False},
                         {"subscriptions": [{"url": "https://other.example/maxhook"}]},
                         {"subscriptions": [{"url": URL}, {"url": URL}]},
                         {"subscriptions": [{"url": URL, "update_types": ["bot_started"]}]},
                         TimeoutError("private")]:
            self.assertEqual(self.run_check(response), 300)
        self.assertTrue(all(x == GET for x in self.api.call_args_list))
        self.b.send.assert_called_once()
        self.assertNotIn("private", str(self.b.send.call_args))
        self.run_check(OK)
        self.run_check(OK)
        self.assertEqual(self.b.send.call_count, 2)

    def test_post_ambiguous_recheck_before_retry(self):
        self.assertEqual(self.run_check(EMPTY, TimeoutError()), 300)
        self.assertEqual(self.run_check(OK), 1800)
        self.assertEqual(self.api.call_count, 3)
        self.assertEqual(self.b.send.call_count, 2)

    def test_post_success_but_still_missing(self):
        self.assertEqual(self.run_check(EMPTY, {"success": True}, EMPTY), 300)
        self.assertTrue(self.b.send.call_args.args[1].startswith("⚠"))
        self.run_check(EMPTY, {"success": False}, EMPTY)
        self.b.send.assert_called_once()
        self.run_check(EMPTY, {"success": True}, OK)
        self.assertEqual(self.b.send.call_count, 2)

    def test_off_pilot_unverified_invalid_config(self):
        for mode in ("off", "pilot"):
            mx.put(self.c, "mode", mode)
            self.run_check()
        self.b.send.assert_not_called()
        mx.put(self.c, "mode", "live")
        mx.hook_ready.clear()
        self.run_check()
        mx.hook_ready.set()
        with patch.dict(os.environ, MAX_WEBHOOK_URL="http://bad/maxhook"):
            self.run_check()
        mx.put(self.c, "verified", "")
        self.run_check()
        self.api.assert_not_called()

    def test_disabled_during_get(self):
        def disable(path):
            mx.put(self.c, "mode", "off")
            return EMPTY
        self.api.side_effect = disable
        mx.hook_tick(self.b, self.c)
        self.api.assert_called_once_with("/subscriptions")
        self.b.send.assert_not_called()

    def test_notice_retry_per_admin(self):
        self.b.ADMIN_IDS = [7, 8]
        self.b.send.side_effect = [None, bot.TgError("offline"), None]
        self.assertEqual(self.run_check(EMPTY, {"success": True}, OK), 300)
        self.assertEqual(self.run_check(OK), 1800)
        self.run_check(OK)
        self.assertEqual([a.args[0] for a in self.b.send.call_args_list], [7, 8, 8])

    def test_no_duplicate_on_ambiguous_telegram_delivery(self):
        self.b.send.side_effect = bot.TgUncertain("timeout")
        self.run_check(TimeoutError())
        self.run_check(TimeoutError())
        self.b.send.assert_called_once()

    def test_repeat_event_across_repair(self):
        event = {"update_type": "bot_started", "user": {"user_id": 5}, "timestamp": 123}
        mx.ingest(self.c, [event])
        self.run_check(EMPTY, {"success": True}, OK)
        mx.ingest(self.c, [event])
        self.assertEqual(self.c.execute("SELECT count(*) FROM mx_inbox").fetchone()[0], 1)
        self.c.execute("INSERT INTO mx_seen SELECT id,ts FROM mx_inbox")
        self.c.execute("DELETE FROM mx_inbox")
        mx.ingest(self.c, [event])
        self.assertEqual(self.c.execute("SELECT count(*) FROM mx_inbox").fetchone()[0], 0)

    def test_restarted_monitor_does_not_repeat_notice(self):
        self.run_check(TimeoutError())
        with closing(sqlite3.connect(":memory:")) as restarted:
            self.c.backup(restarted)
            self.api.side_effect = [TimeoutError(), OK, OK]
            for _ in range(3):
                mx.hook_tick(self.b, restarted)
        self.assertEqual(self.b.send.call_count, 2)

    def test_startup_30_minutes_and_faster_retry(self):
        self.api.side_effect = [OK, TimeoutError(), OK]
        with patch.object(mx, "connect", return_value=self.c), \
             patch.object(mx.time, "monotonic", side_effect=[10,10,1809,1810,1810,2109,2110,2110]), \
             patch.object(mx.time, "sleep", side_effect=[None]*4+[KeyboardInterrupt()]):
            with self.assertRaises(KeyboardInterrupt):
                mx.monitor_hook(self.b)
        self.assertEqual(self.api.call_args_list, [GET]*3)
        self.assertEqual(self.b.send.call_count, 2)
