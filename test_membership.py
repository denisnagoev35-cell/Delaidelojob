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

    def callback(self, data, message=""):
        return {"id":"callback","from":{"id":1},"data":data,
                "message":{"chat":{"id":1},"message_id":5,"text":message}}

    def cm(self, old="left", new="member", ts=30):
        return {"chat":{"username":bot.channel_username()},
                "old_chat_member":{"status":old},
                "new_chat_member":{"status":new,"user":{"id":1}},
                "date":ts}

    def test_full_flow_without_confirmation(self):
        M.observe(self.db,1,False,10,initial=True)
        with patch.object(bot,"_answer"), patch.object(bot,"send") as send, patch.object(bot,"full_text",return_value="FULL"), patch.object(bot,"is_subscribed",return_value=False):
            bot.on_callback(self.db,self.callback("f:cook"))
            self.assertEqual(send.call_count,1)
            self.assertNotIn("f:cook",str(send.call_args))
            self.assertNotIn("Я подписался",str(send.call_args))
            bot.membership_update(self.db,self.cm(ts=2_000_000_000))
            bot.membership_update(self.db,self.cm(ts=2_000_000_000))
            self.assertEqual(sum(c.args[1]=="FULL" for c in send.call_args_list),1)

    def test_existing_member_immediate_access(self):
        with patch.object(bot,"_answer"), patch.object(bot,"send") as send, patch.object(bot,"full_text",return_value="FULL"), patch.object(bot,"is_subscribed",return_value=True):
            bot.on_callback(self.db,self.callback("f:cook"))
            self.assertEqual(send.call_args.args[1],"FULL")
            self.assertFalse(self.db.execute("SELECT * FROM pending_full").fetchall())

    def test_mail_flow_without_confirmation(self):
        M.observe(self.db,1,False,10,initial=True)
        bot.pb_set(self.db,1,{"done":True,"prof":"cook","place":"any","exp":"none","salary":0,"schedule":"any"})
        with patch.object(bot,"ADMIN_IDS",set()), patch.object(bot,"pb_show"), patch.object(bot,"send") as send, patch.object(bot,"is_subscribed",return_value=False):
            bot.sub_callback(self.db,1,1,5,"sb:on")
            self.assertEqual(send.call_count,1)
            self.assertIn("Твой запрос сохранён",send.call_args.args[1])
            self.assertNotIn("рассылка подключена",send.call_args.args[1].lower())
            self.assertIsNotNone(self.db.execute("SELECT paused_at FROM subs").fetchone()[0])
            self.assertNotIn("sb:back",str(send.call_args))
            bot.membership_update(self.db,self.cm(ts=2_000_000_000))
            count=send.call_count
            bot.membership_update(self.db,self.cm(ts=2_000_000_000))
            self.assertEqual(send.call_count,count)
            self.assertIsNone(self.db.execute("SELECT paused_at FROM subs").fetchone()[0])

    def test_mail_already_member_and_unknown(self):
        st={"done":True,"prof":"cook","place":"any","exp":"none","salary":0,"schedule":"any"}
        bot.pb_set(self.db,1,st)
        with patch.object(bot,"ADMIN_IDS",set()), patch.object(bot,"send") as send, patch.object(bot,"edit") as edit, patch.object(bot,"is_subscribed",return_value=None):
            bot.sub_callback(self.db,1,1,5,"sb:on")
            self.assertEqual(send.call_count,1)
            self.assertIn("не удалось проверить",send.call_args.args[1])
            self.assertEqual(bot.sub_state(self.db,1,st),"pending")
            self.assertNotIn("Ты подписан",edit.call_args.args[2])
        with patch.object(bot,"ADMIN_IDS",set()), patch.object(bot,"send") as send, patch.object(bot,"edit"), patch.object(bot,"is_subscribed",return_value=True):
            bot.sub_callback(self.db,1,1,5,"sb:on")
            bot.sub_callback(self.db,1,1,5,"sb:on")
            self.assertIn("Персональная рассылка подключена",send.call_args.args[1])
            self.assertEqual(bot.sub_state(self.db,1,st),"same")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM events WHERE type='sub_on'").fetchone()[0],1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM events WHERE type='sub_ready'").fetchone()[0],1)

    def test_retry_after_temporary_delivery_failure(self):
        self.db.execute("INSERT INTO pending_full VALUES(1,1,'cook')")
        self.db.execute("INSERT INTO subs(user_id,query,active,paused_at) VALUES(1,'{}',1,42)")
        with patch.object(bot,"full_text",return_value="FULL"), patch.object(bot,"send",side_effect=[bot.TgError("timeout"),bot.TgError("timeout")]):
            with self.assertRaises(bot.TgError):
                bot.complete_pending(self.db,1)
        self.assertTrue(self.db.execute("SELECT * FROM pending_full").fetchone())
        self.assertIsNotNone(self.db.execute("SELECT paused_at FROM subs").fetchone()[0])
        with patch.object(bot,"full_text",return_value="FULL"), patch.object(bot,"send") as send:
            bot.complete_pending(self.db,1)
            bot.complete_pending(self.db,1)
            self.assertEqual(send.call_count,2)

    def test_no_event_poll_fallback(self):
        M.observe(self.db,1,False,10,initial=True)
        self.db.execute("INSERT INTO pending_full VALUES(1,1,'cook')")
        with patch.object(bot,"_next_membership",0), patch.object(bot,"is_subscribed",return_value=True), patch.object(bot,"full_text",return_value="FULL"), patch.object(bot,"send") as send:
            bot.membership_tick(self.db)
            self.assertEqual(send.call_args.args[1],"FULL")

    def test_no_resume_after_user_optout(self):
        self.db.execute("INSERT INTO subs(user_id,query,active,paused_at) VALUES(1,'{}',0,42)")
        with patch.object(bot,"send") as send:
            bot.membership_update(self.db,self.cm())
            self.assertFalse(send.called)

    def test_legacy_pending_migration_only_latest_unserved(self):
        self.db.execute("DELETE FROM state WHERE key='membership_pending_migration_v2'")
        self.db.execute("INSERT INTO users(id,source,first_seen,last_seen) VALUES(2,'ad',10,10)")
        self.db.execute("INSERT INTO events VALUES(20,1,'need_sub','cook')")
        self.db.execute("INSERT INTO events VALUES(20,2,'need_sub','cook')")
        self.db.execute("INSERT INTO events VALUES(20,2,'full','cook')")
        M.migrate(self.db)
        M.migrate(self.db)
        self.assertEqual([r[0] for r in self.db.execute("SELECT user_id FROM pending_full")],[1])

    def test_reminder_no_confirmation(self):
        self.assertNotIn("f:cook",str(bot.RM.markup("cook")))
        self.assertIn("rm:off",str(bot.RM.markup("cook")))

    def test_stats_sections(self):
        with patch.object(bot,"ADMIN_IDS",{99}), patch.object(bot,"send") as send:
            bot.on_stats(self.db,{"from":{"id":99},"chat":{"id":99},"text":"/stats"})
        self.assertEqual(send.call_count,1)
        summary=send.call_args.args[1]
        for section in ("Подписки","Источники","Остались через 3 дн.","Остались через 7 дн.","Воронка зарплаты","Воронка подбора","Воронка анкет","Профессии","Вакансий","Метрика","Напоминания","Позови друга"):
            self.assertIn(section,summary)

    def test_anketa_funnel_orders_stages_and_filters_opening_cohort(self):
        events = [(10,1,"anketa_consent",""), (11,1,"anketa_pub",""), # historical
                  (20,2,"anketa_open",""), (21,2,"anketa_consent",""),
                  (22,2,"anketa_preview",""), (23,2,"anketa_created",""),
                  (24,2,"anketa_created",""), (30,3,"anketa_open",""),
                  (31,3,"anketa_consent",""), (40,4,"anketa_open",""),
                  (41,4,"anketa_preview",""), (50,5,"anketa_open","")]
        self.db.executemany("INSERT INTO events VALUES(?,?,?,?)",events)
        self.assertEqual(bot.anketa_funnel(self.db),"Открыли 4 → начали 2 → заполнили 1 → опубликовали 1")
        self.assertEqual(bot.anketa_funnel(self.db,30),"Открыли 3 → начали 1 → заполнили 0 → опубликовали 0")

    def test_channel_only_changes_do_not_create_bot_users(self):
        now = 1_800_000_000
        today = bot.stats_period("/stats день", now)[0]
        for uid, ts, old, new in [(2,today,"left","member"), (3,today+1,"left","member"),
                                  (4,today-1,"left","member"), (4,today,"member","left")]:
            cm = self.cm(old, new, ts)
            cm["new_chat_member"]["user"]["id"] = uid
            if uid == 3:
                cm["invite_link"] = {"invite_link":"sample"}
            for _ in range(2):
                bot.membership_update(self.db, cm)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM users").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM membership_events").fetchone()[0], 0)
        for period, count in (("день",2), ("неделя",3)):
            with patch.object(bot,"ADMIN_IDS",{99}), patch.object(bot.time,"time",return_value=now), patch.object(bot,"send") as send:
                bot.on_stats(self.db,{"from":{"id":99},"chat":{"id":99},"text":"/stats "+period})
            out = send.call_args.args[1]
            self.assertIn(f"Вступили: {count} · вышли: 1", out)
            self.assertIn(f"Прирост: +{count-1}", out)
            self.assertIn("Впервые запустили бота: 0", out)
            self.assertIn("Вступили из новых пользователей бота: 0", out)

    def test_channel_stats_rejoin_and_mixed_sources(self):
        now = 1_800_000_000
        for uid, ts, old, new in [(1,now-5,"left","member"),(1,now-4,"member","left"),
                                  (1,now-3,"left","member"),(2,now-2,"left","member")]:
            cm = self.cm(old, new, ts)
            cm["new_chat_member"]["user"]["id"] = uid
            bot.membership_update(self.db, cm)
        with patch.object(bot,"ADMIN_IDS",{99}), patch.object(bot.time,"time",return_value=now), patch.object(bot,"send") as send:
            bot.on_stats(self.db,{"from":{"id":99},"chat":{"id":99},"text":"/stats день"})
        out = send.call_args.args[1]
        self.assertIn("Вступили: 3 · вышли: 1", out)
        self.assertIn("Прирост: +2", out)
        self.assertIn("Впервые запустили бота: 0", out)

    def test_stats_daily_weekly_filters(self):
        now = 1_800_000_000
        today, _, _ = bot.stats_period("/stats день", now)
        week, _, _ = bot.stats_period("/stats неделя", now)
        self.assertEqual(week,now-7*86400)
        self.assertEqual((today+3*3600)%86400,0)
        for uid, ts, src in ((2,today,"today_src"),(3,today-1,"week_src"),(4,week-1,"old_src")):
            self.db.execute("INSERT INTO users(id,source,first_seen,last_seen) VALUES(?,?,?,?)",(uid,src,ts,ts))
            self.db.execute("INSERT INTO events VALUES(?,?,?,?)",(ts,uid,"result","cook"))
        for cmd, present, absent, count in (
             ("/stats день",["today_src"],["week_src","old_src"],1),
             ("/stats неделя",["today_src","week_src"],["old_src"],2)):
            with patch.object(bot,"ADMIN_IDS",{99}), patch.object(bot.time,"time",return_value=now), patch.object(bot,"send") as send:
                bot.on_stats(self.db,{"from":{"id":99},"chat":{"id":99},"text":cmd})
            out=send.call_args.args[1]
            self.assertIn(f"Впервые запустили бота: {count}",out)
            self.assertIn(f"результат {count}",out)
            for src in present:
                self.assertIn(src,out)
            for src in absent:
                self.assertNotIn(src,out)

    def test_period_sections_use_dates(self):
        now=1_800_000_000
        since=now-86400
        self.db.execute("INSERT INTO ym_queue(cid,target,ts) VALUES('old','tg_start',?),('new','tg_start',?)",(since-1,since))
        self.db.execute("INSERT INTO events VALUES(?,?,?,?)",(since,1,"remind","cook"))
        self.db.execute("INSERT INTO inv_links(owner,created) VALUES(1,?),(1,?)",(since-1,since))
        self.assertIn("запуски 1",bot.YM.stats_line(self.db,since))
        self.assertIn("отправлено 1",bot.RM.stats_line(self.db,since))
        self.assertIn("создано ссылок — 1",bot.IV.stats_line(self.db,since))

    def test_home_and_salary_navigation(self):
        with patch.object(bot,"_answer"), patch.object(bot,"send") as send, patch.object(bot,"edit") as edit, patch.object(bot,"podbor_allowed",return_value=True), patch.object(bot.AN,"allowed",return_value=True), patch.object(bot.AN,"enabled",return_value=False), patch.object(bot.IV,"enabled",return_value=False):
            bot.on_start(self.db,{"from":{"id":1},"chat":{"id":1},"text":"/start"})
            text, keyboard=send.call_args.args[1:]
            self.assertIn("Делай Дело JOB",text)
            self.assertIn("@delaidelojob",text)
            self.assertIn(bot.T.PRIVACY_URL,text)
            labels=[row[0]["text"] for row in keyboard["inline_keyboard"]]
            self.assertEqual(labels,["🔎 Подобрать вакансии","💰 Узнать свою зарплату","📝 Создать анкету соискателя","🏪 Я работодатель"])
            bot.on_callback(self.db,self.callback("salary:start"))
            self.assertIn("p:cook",str(edit.call_args))
            bot.on_callback(self.db,self.callback("home:start"))
            self.assertIn("salary:start",str(edit.call_args))

    def test_existing_profile_keeps_my_profile_label(self):
        self.db.execute("INSERT INTO anketa(user_id,data,active) VALUES(1,'{}',1)")
        with patch.object(bot,"podbor_allowed",return_value=True), patch.object(bot.AN,"allowed",return_value=True), patch.object(bot.IV,"enabled",return_value=False):
            menu=bot.home_kb(self.db,1)
            self.assertIn("Моя анкета",str(menu))
            self.assertNotIn("Создать анкету",str(menu))

    def test_anketa_offer_only_for_eligible_people_without_profile(self):
        st={"done":True,"prof":"cook","place":"msk","exp":"none","salary":0,"schedule":"any"}
        with patch.object(bot,"edit") as edit, patch.object(bot.AN,"allowed",return_value=True):
            bot.pb_show(self.db,1,1,5,st)
            self.assertIn("Создать анкету соискателя",str(edit.call_args.args[3]))
            self.db.execute("INSERT INTO anketa(user_id,data,active) VALUES(1,'{}',1)")
            bot.pb_show(self.db,1,1,5,st)
            self.assertNotIn("Создать анкету",str(edit.call_args))
        self.db.execute("DELETE FROM anketa")
        with patch.object(bot,"edit") as edit, patch.object(bot.AN,"allowed",return_value=False):
            bot.pb_show(self.db,1,1,5,st)
            self.assertNotIn("Создать анкету",str(edit.call_args))

    def test_salary_ads_keep_direct_professions(self):
        with patch.object(bot,"send") as send, patch.object(bot,"podbor_allowed",return_value=True), patch.object(bot.AN,"allowed",return_value=True), patch.object(bot.AN,"enabled",return_value=False), patch.object(bot.IV,"enabled",return_value=False):
            bot.on_start(self.db,{"from":{"id":1},"chat":{"id":1},"text":"/start tgton_a2"})
            self.assertIn("p:cook",str(send.call_args))
            self.assertIn("@delaidelojob",send.call_args.args[1])
            bot.on_start(self.db,{"from":{"id":1},"chat":{"id":1},"text":"/start tgton_a2-cook-none"})
            self.assertIn("e:cook:msk:none",str(send.call_args))
            bot.on_start(self.db,{"from":{"id":1},"chat":{"id":1},"text":"/start channel"})
            self.assertIn("salary:start",str(send.call_args))
            self.assertNotIn("p:cook",str(send.call_args))

    def test_home_keeps_feature_access_and_referral(self):
        with patch.object(bot,"podbor_allowed",return_value=False), patch.object(bot.AN,"allowed",return_value=False), patch.object(bot.IV,"enabled",return_value=True), patch.object(bot.IV,"allowed",return_value=True), patch.object(bot.IV,"menu_btn",return_value=("Invite","iv:open")):
            menu=bot.home_kb(self.db,1)
            self.assertNotIn("pb:start",str(menu))
            self.assertNotIn("an:start",str(menu))
            self.assertIn("iv:open",str(menu))
            self.assertIn("emp",str(menu))

    def test_invite_menu_now_announcement_after_24_hours(self):
        now = 1_800_000_000
        first = now - 24*60*60
        self.db.execute("UPDATE users SET first_seen=?,last_seen=? WHERE id=1",(first,first))
        self.db.execute("INSERT INTO state(key,value) VALUES('iv:v2',?)",(str(first-1),))
        self.db.commit()
        M.observe(self.db,1,False,first,initial=True)
        M.observe(self.db,1,True,first,previous=False)
        with patch.object(bot.IV,"MODE","on"), patch.object(bot.IV,"_con",None), patch.object(bot,"ADMIN_IDS",set()), patch.object(bot.AN,"allowed",return_value=False), patch.object(bot,"podbor_allowed",return_value=True), patch.object(bot,"member",return_value=True):
            with patch.object(bot.time,"time",return_value=now-1):
                self.assertIn("iv:open",str(bot.home_kb(self.db,1)))
                self.assertFalse(bot.IV.ann_due(self.db))
            with patch.object(bot.time,"time",return_value=now):
                self.assertIn("iv:open",str(bot.home_kb(self.db,1)))
                self.assertIn("iv:open",str(bot.professions_kb(1,self.db,back=True)))
                self.assertEqual([r["id"] for r in bot.IV.ann_due(self.db)],[1])
                with patch.object(bot,"msk_now",return_value=type("MSK",(),{"tm_hour":13})()), patch.object(bot,"send") as send:
                    bot.IV.ann_tick(self.db)
                    bot.IV.ann_tick(self.db)
                    self.assertEqual(send.call_count,1)
                self.assertIn("iv:open",str(bot.home_kb(self.db,1)))
                self.db.execute("UPDATE inv_ann SET status='no' WHERE user_id=1")
                self.assertIn(bot.IV.NEUTRAL,str(bot.home_kb(self.db,1)))
                self.assertNotIn("iv:open",str(bot.professions_kb(1,self.db,back=True)))

    def test_reminders_only_known_nonmembers_once(self):
        now=1_800_000_000
        for uid in range(2,7):
            self.db.execute("INSERT INTO users(id,source,first_seen,last_seen) VALUES(?,?,?,?)",(uid,"ad",now-2*86400,now-86400))
        self.db.execute("UPDATE users SET last_seen=? WHERE id=1",(now-86400,))
        self.db.execute("UPDATE users SET last_seen=? WHERE id=6",(now-10,))
        self.db.execute("UPDATE users SET subscribed=1 WHERE id=4")
        self.db.execute("INSERT INTO remind VALUES(5,'optout',?)",(now-100,))
        for uid in range(1,7):
            bot.RM.record_flow(self.db,uid,"salary_begin")
        def member(con,uid,max_age):
            return {1:False,2:True,3:None}[uid]
        with patch.object(bot.RM,"MODE","on"), patch.object(bot.RM,"_next",0), patch.object(bot.time,"time",return_value=now), patch.object(bot,"member",side_effect=member), patch.object(bot,"msk_now",return_value=type("MSK",(),{"tm_hour":13})()), patch.object(bot,"send") as send:
            bot.RM.tick(self.db)
            bot.RM._next=0
            bot.RM.tick(self.db)
            self.assertEqual(send.call_count,1)
            self.assertEqual(send.call_args.args[0],1)
        self.assertEqual(self.db.execute("SELECT status FROM remind WHERE user_id=2").fetchone()[0],"subscribed")
        self.assertIsNone(self.db.execute("SELECT status FROM remind WHERE user_id=3").fetchone())

    def test_reminder_skips_previous_member_even_if_left(self):
        now=1_800_000_000
        bot.RM.record_flow(self.db,1,"home")
        M.observe(self.db,1,True,10,initial=True)
        M.observe(self.db,1,False,20,previous=True)
        self.assertFalse(bot.RM.due(self.db,now))

    def test_reminder_scenarios_and_no_duplicate_mailing_offer(self):
        u=bot.get_user(self.db,1)
        with patch.object(bot,"podbor_allowed",return_value=True):
            bot.RM.record_flow(self.db,1,"salary_exp",prof="cook",region="msk")
            self.assertEqual(bot.RM.scenario(self.db,u),"salary_continue")
            bot.RM.record_flow(self.db,1,"salary_result",prof="cook")
            self.assertEqual(bot.RM.scenario(self.db,u),"salary_join")
            bot.RM.record_flow(self.db,1,"podbor")
            bot.pb_set(self.db,1,{"prof":"cook"})
            self.assertEqual(bot.RM.scenario(self.db,u),"podbor_continue")
            bot.pb_set(self.db,1,{"prof":"cook","done":True})
            self.assertEqual(bot.RM.scenario(self.db,u),"mail_offer")
            self.db.execute("INSERT INTO subs(user_id,query,active,paused_at) VALUES(1,'{}',1,42)")
            self.assertEqual(bot.RM.scenario(self.db,u),"mail_wait")
            self.assertNotIn("Включить рассылку",str(bot.RM.markup(kind="mail_wait")))
            self.db.execute("UPDATE subs SET paused_at=NULL WHERE user_id=1")
            self.assertIsNone(bot.RM.scenario(self.db,u))

    def test_reminder_resume_salary_and_vacancies(self):
        with patch.object(bot,"edit") as edit, patch.object(bot,"podbor_allowed",return_value=True):
            bot.RM.record_flow(self.db,1,"salary_exp",prof="cook",region="msk")
            bot.RM.callback(self.db,1,1,5,"rm:salary")
            self.assertIn("e:cook:msk:none",str(edit.call_args))
            bot.RM.record_flow(self.db,1,"podbor")
            bot.pb_set(self.db,1,{"prof":"cook","place":"msk","exp":"none"})
            bot.RM.callback(self.db,1,1,5,"rm:podbor")
            self.assertIn("pb:s:0",str(edit.call_args))

    def test_reminder_result_autodelivery_and_optout(self):
        now=1_800_000_000
        bot.RM.record_flow(self.db,1,"salary_result",prof="cook")
        with patch.object(bot.RM,"MODE","on"), patch.object(bot.RM,"_next",0), patch.object(bot.time,"time",return_value=now), patch.object(bot,"member",return_value=False), patch.object(bot,"msk_now",return_value=type("MSK",(),{"tm_hour":13})()), patch.object(bot,"send"), patch.object(bot.RM,"_count_week",return_value=7):
            bot.RM.tick(self.db)
        self.assertEqual(self.db.execute("SELECT profession FROM pending_full").fetchone()[0],"cook")
        self.assertIn("Полный разбор: отправлено 1 → вступили 0",bot.RM.stats_line(self.db))
        with patch.object(bot,"edit"):
            bot.RM.callback(self.db,1,1,5,"rm:off")
        self.assertIsNone(self.db.execute("SELECT profession FROM pending_full").fetchone())
        # A previously explicitly requested salary result must survive opt-out.
        self.db.execute("INSERT INTO pending_full VALUES(1,1,'cook')")
        with patch.object(bot,"edit"):
            bot.RM.callback(self.db,1,1,5,"rm:off")
        self.assertIsNotNone(self.db.execute("SELECT profession FROM pending_full").fetchone())

    def test_reminder_stats_categories_sum_to_total(self):
        self.db.execute("INSERT INTO users(id,source,first_seen,last_seen,subscribed,sub_at) VALUES(2,'ad',10,60,1,60)")
        self.db.execute("INSERT INTO users(id,source,first_seen,last_seen) VALUES(3,'ad',10,60)")
        self.db.execute("INSERT INTO remind VALUES(1,'sent',20),(2,'optout',70),(3,'sent',30)")
        self.db.execute("INSERT INTO events VALUES(20,1,'remind','cook'),(30,2,'remind','scenario:mail_offer'),(60,2,'subscribed','chat_member')")
        out=bot.RM.stats_line(self.db)
        self.assertIn("отправлено 3 → вступили после 1",out)
        self.assertIn("Зарплата: отправлено 1 → вступили 0",out)
        self.assertIn("Предложение рассылки: отправлено 1 → вступили 1",out)
        self.assertIn("Остальные: отправлено 1 → вступили 0",out)
        period=bot.RM.stats_line(self.db,25)
        self.assertIn("отправлено 2 → вступили после 1",period)
        self.assertNotIn("Зарплата:",period)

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
