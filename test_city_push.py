import unittest
from unittest.mock import patch
import bot as b
import zp

NOW = 1798558459
DAY = 86400


class CityPush(unittest.TestCase):
    def test_push_on_post_retry_and_daily(self):
        db = b.db_connect(":memory:")
        self.addCleanup(db.close)
        with patch.multiple(zp, MODE="on", GH_REPO="test", GH_TOKEN="test"), \
             patch("time.time", return_value=NOW) as clock, \
             patch.object(zp, "export_data", return_value={}), \
             patch.object(zp, "gh_push", side_effect=[True, RuntimeError(), True, True]) as push:
            zp.mark_pushed(db)
            zp.gh_tick(db)
            push.assert_not_called()
            b.save_post(db, {"message_id": 90, "text": "cook"})
            zp.gh_tick(db)
            zp.gh_tick(db)
            self.assertEqual(push.call_count, 1)
            b.save_post(db, {"message_id": 91, "text": "bar"})
            with self.assertRaises(RuntimeError):
                zp.gh_tick(db)
            zp.gh_tick(db)
            self.assertEqual(push.call_count, 2)
            clock.return_value += 900
            zp.gh_tick(db)
            self.assertEqual(push.call_count, 3)
            clock.return_value += DAY
            zp.gh_tick(db)
            self.assertEqual(push.call_count, 4)
