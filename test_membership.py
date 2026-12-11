import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import bot
import membership as M

class MembershipTest(unittest.TestCase):
    def setUp(self):
        self.db = bot.db_connect(":memory:")
        bot.YM.init(bot)
        bot.IV.init(bot)
        bot.RM.init(bot)
        self.db.execute("INSERT INTO users(id,source,first_seen,last_seen) VALUES(1,'ad',10,10)")
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def test_repeated_join_leave_and_retention(self):
        M.observe(self.db,1,False,10,initial=True)
        self.assertTrue(M.observe(self.db,1,True,20,previous=False))
        self.assertFalse(M.observe(self.db,1,True,20,previous=False))
        M.observe(self.db,1,False,20+4*86400,previous=True)
        M.observe(self.db,1,True,20+5*86400,previous=False)
        self.assertEqual(M.retention(self.db,3,20+8*86400),(1,1,0))
        self.assertEqual(M.retention(self.db,7,20+8*86400),(0,1,0))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM events WHERE type='subscribed'").fetchone()[0],1)

    def test_already_and_unknown(self):
        M.observe(self.db,1,True,10,initial=True)
        M.observe(self.db,1,None,20)
        M.observe(self.db,1,False,25,previous=True)
        M.observe(self.db,1,True,30,previous=False)
        self.assertEqual(bot.get_user(self.db,1)["subscribed"],0)
        self.assertEqual(bot.get_user(self.db,1)["member"],1)

    def test_snapshot_no_fabricated_date(self):
        M.observe(self.db,1,False,10,initial=True)
        self.assertTrue(M.observe(self.db,1,True,20))
        self.assertIsNone(bot.get_user(self.db,1)["sub_at"])
        self.assertIsNone(self.db.execute("SELECT joined_at FROM membership").fetchone()[0])

    def test_pending_once(self):
        self.db.execute("INSERT INTO pending_full VALUES(1,1,'cook')")
        with patch.object(bot,"send") as send, patch.object(bot,"full_text",return_value="full"):
            bot.complete_pending(self.db,1)
            bot.complete_pending(self.db,1)
            self.assertEqual(send.call_count,1)

    def test_error_preserves_last_state(self):
        M.observe(self.db,1,True,10,initial=True)
        with patch.object(bot,"tg",side_effect=bot.TgError("timeout")):
            self.assertIsNone(bot.member(self.db,1,0))
        self.assertEqual(bot.get_user(self.db,1)["member"],1)

    def test_metrika_once(self):
        M.observe(self.db,1,False,10,initial=True)
        self.db.execute("INSERT INTO ym_users VALUES(1,'y:123456',10,0)")
        with patch.object(bot,"is_subscribed",return_value=True):
            bot.member(self.db,1,0)
            bot.member(self.db,1,0)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM ym_queue WHERE target='tg_subscribe'").fetchone()[0],1)

    def test_channel_event_keeps_referral_order(self):
        M.observe(self.db,1,False,10,initial=True)
        cm={"chat":{"username":bot.channel_username()},
            "old_chat_member":{"status":"left"},
            "new_chat_member":{"status":"member","user":{"id":1}},
            "date":30}
        def referral(con, cm):
            self.assertIsNone(bot.get_user(con,1)["sub_at"])
        with patch.object(bot.IV,"on_chat_member",side_effect=referral), patch.object(bot,"is_subscribed",return_value=True):
            bot.handle(self.db,{"update_id":1,"chat_member":cm})
        self.assertEqual(bot.get_user(self.db,1)["sub_at"],30)

    def test_paused_subscription_resumes_once(self):
        self.db.execute("INSERT INTO subs(user_id,query,active,paused_at) VALUES(1,'{}',1,42)")
        with patch.object(bot,"send_digest",return_value=0), patch.object(bot,"send") as send:
            bot.complete_pending(self.db,1)
            bot.complete_pending(self.db,1)
            self.assertEqual(send.call_count,1)
        self.assertIsNone(self.db.execute("SELECT paused_at FROM subs").fetchone()[0])

    def test_stats_sections(self):
        with patch.object(bot,"ADMIN_IDS",{99}), patch.object(bot,"send") as send:
            bot.on_stats(self.db,{"from":{"id":99},"chat":{"id":99},"text":"/stats"})
        self.assertTrue(send.called)

    def test_legacy_migration(self):
        with tempfile.TemporaryDirectory() as td:
            path=td+"/legacy.db"
            con=sqlite3.connect(path)
            con.execute("CREATE TABLE users(id INTEGER PRIMARY KEY, source TEXT, first_seen INTEGER, last_seen INTEGER, profession TEXT, region TEXT, exp TEXT, subscribed INTEGER DEFAULT 0, sub_at INTEGER)")
            con.execute("INSERT INTO users VALUES(1,'legacy',1,2,NULL,NULL,NULL,1,42)")
            con.commit()
            con.close()
            for _ in range(2):
                con=bot.db_connect(path)
                self.assertEqual(tuple(con.execute("SELECT subscribed, sub_at FROM users").fetchone()),(1,42))
                self.assertEqual(con.execute("SELECT COUNT(*) FROM membership").fetchone()[0],0)
                con.close()

if __name__=="__main__":
    unittest.main()
