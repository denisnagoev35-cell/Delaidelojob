import time
import unittest
from unittest.mock import patch
import bot as b


class DirectCampaignTests(unittest.TestCase):
    def setUp(self):
        self.db = b.db_connect(":memory:")
        self.addCleanup(self.db.close)
        for module in (b.AN, b.IV, b.RM, b.PO, b.ZP, b.YM):
            module.init(b)

    def test_links(self):
        for prefix, src in [("", "ya_direct"), ("old_", "ya_old"), ("master_", "ya_master")]:
            self.assertTrue(b.salary_source(src))
            for suffix, cid in [("yc_123456", "y:123456"), ("ya_654321", "654321"), ("ya_direct", None)]:
                self.assertEqual(b.YM.parse(prefix+suffix), (src, cid))
        for raw in ["master_yc_0", "vk_ads_bot", "tgton_a7", "old_news", "salary_calc"]:
            self.assertEqual(b.YM.parse(raw), (raw, None))

    def test_start_and_stats(self):
        now = int(time.time())
        with patch.object(b, "send"), patch.object(b, "member", return_value=False), patch.object(b, "tg"):
            for uid, tag in [(1,"old_yc_123456"), (2,"master_ya_234567"), (3,"ya_direct")]:
                b.on_start(self.db, {"from":{"id":uid},"chat":{"id":uid},"text":"/start "+tag+"-waiter-1to3"})
                user = b.get_user(self.db, uid)
                self.assertEqual((user["profession"],user["exp"]), ("waiter","1to3"))
            b.YM.on_subscribed(self.db, 2)
        self.assertEqual(set(map(tuple,self.db.execute("SELECT cid,target FROM ym_queue"))),
                         {("y:123456","tg_start"),("234567","tg_start"),("234567","tg_subscribe")})
        b.touch_user(self.db,1,"ya_master")
        self.assertEqual(b.get_user(self.db,1)["source"],"ya_old")
        self.db.execute("UPDATE users SET first_seen=?", (now-9*86400,))
        self.db.execute("INSERT INTO membership(user_id,joined_at,observed_at) VALUES(2,?,?)",
                        (now-8*86400,now))
        with patch.object(b,"ADMIN_IDS",{99}), patch.object(b,"send") as send:
            b.on_stats(self.db, {"from":{"id":99},"chat":{"id":99},"text":"/stats"})
            report = "\n".join(c.args[1] for c in send.call_args_list)
            self.assertIn("Директ · Бот приманка: 1 / 0",report)
            self.assertIn("Директ · Мастер: 1 / 1",report)
            self.assertIn("Директ · без разбивки: 1 / 0",report)
            self.assertIn("3 дн. 1/1 · 7 дн. 1/1",report)
            self.assertNotIn("234567",report)
