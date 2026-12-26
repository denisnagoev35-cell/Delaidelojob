import json
import random
import time
import unittest
from unittest.mock import patch
import bot as b
import salary_compare as rc


class RateTests(unittest.TestCase):
    def test_edit_fallback_and_input_replay(self):
        with patch.object(b,"member",return_value=True), patch.object(b,"tg") as tg:
            tg.side_effect = [b.TgError("Bad Request: message to edit not found"), {"message_id":51}]
            rc.callback(b,self.db,1,1,"rc:start:cook:msk:1to3",41)
            self.assertEqual([x.args[0] for x in tg.call_args_list], ["editMessageText","sendMessage"])
            tg.side_effect = None
            tg.return_value = {"message_id":51}
            old = rc.sessions[1]["token"]
            rc.callback(b,self.db,1,1,"rc:"+old+":shift",51)
            rc.message(b,self.db,1,"4000",52)
            rc.message(b,self.db,1,"4000",52)
            rc.callback(b,self.db,1,1,"rc:"+old+":shift",51)
            self.assertEqual(tg.call_count,4)
            self.assertEqual(tg.call_args.kwargs["message_id"],51)
            tg.side_effect=b.TgError("timeout")
            with self.assertRaises(b.TgError):
                rc.message(b,self.db,1,"12",53)
            self.assertEqual(rc.sessions[1]["step"],"hours")
            self.assertEqual(tg.call_count,5)
            tg.side_effect=b.TgError("message is not modified")
            rc.message(b,self.db,1,"12",54)
            self.assertEqual(rc.sessions[1]["step"],"shifts")
            self.assertEqual(tg.call_count,6)

    def test_full_and_subscription_resume_edit_same_screen(self):
        with patch.object(b,"member",return_value=False) as member, patch.object(b,"edit") as edit, \
                patch.object(b,"send") as send, patch.object(b,"_answer"), patch.object(b,"full_text",return_value="FULL"):
            rc.callback(b,self.db,1,1,"rc:start:cook:msk:1to3",43)
            member.return_value=True
            rc.resume(b,self.db,1)
            self.assertEqual(rc.sessions[1]["screen_id"],43)
            b.on_callback(self.db,{"id":"q","from":{"id":1},"data":"f:cook",
                "message":{"message_id":43,"text":"Сравнение","chat":{"id":1},"reply_markup":edit.call_args.args[3]}})
            self.assertEqual(edit.call_args.args[:3],(1,43,"FULL"))
            send.assert_not_called()

    def test_delete_prompt_cancel_stale_and_confirm(self):
        def tap(action):
            b.on_callback(self.db, {"id":"q", "from":{"id":1}, "data":action,
                                    "message":{"chat":{"id":1}, "message_id":21}})

        def ask():
            rev = rc.last(self.db,1)["revision"]
            tap("rc:forget:" + rev)
            self.assertEqual(rc.last(self.db,1)["revision"],rev)
            self.assertFalse(rc.message(b,self.db,1,"3456"))
            buttons = edit.call_args.args[3]["inline_keyboard"][0]
            self.assertEqual([x["text"] for x in buttons],["Отмена","Да, удалить"])
            return [x["callback_data"] for x in buttons]

        rc.remember(self.db,1,dict(self.s,revision="a"*16))
        with patch.object(b,"_answer"), patch.object(b,"member",return_value=True), patch.object(b,"edit") as edit:
            cancel, confirm = ask()
            tap(cancel)
            self.assertIn("Изменить ставку",str(edit.call_args))
            tap(confirm)
            self.assertEqual(rc.last(self.db,1)["rate"],3000)
            _, confirm = ask()
            rc.remember(self.db,1,dict(self.s,revision="b"*16,rate=4000))
            tap(confirm)
            self.assertEqual(rc.last(self.db,1)["rate"],4000)
            _, confirm = ask()
            tap(confirm)
            self.assertIsNone(rc.last(self.db,1))
            self.assertIn(b.welcome(self.db,1),edit.call_args.args[2])
            self.assertEqual(edit.call_args.args[3],b.home_kb(self.db,1))

    def test_jobs_navigation(self):
        def tap(data):
            b.on_callback(self.db, {"id":"q", "from":{"id":1}, "data":data,
                                    "message":{"chat":{"id":1}, "message_id":21}})

        s = dict(self.s, revision="a"*16, saved=True)
        rc.remember(self.db, 1, s)
        with patch.object(b, "podbor_allowed", return_value=True), patch.object(b, "_answer"), \
                patch.object(b, "member", return_value=True) as member, patch.object(b, "send") as send, \
                patch.object(b, "edit") as edit, patch.object(rc, "matching_jobs") as jobs:
            for matches in ([], ["Вакансия"], ["Вакансия"]*5, None):
                jobs.return_value = matches
                tap("rc:jobs:" + s["revision"])
                rows = edit.call_args.args[3]["inline_keyboard"]
                self.assertEqual([[x["text"] for x in row] for row in rows],
                                 [[b.PODBOR_BTN[0]], ["⬅️ К расчёту", "🏠 В меню"]])
                self.assertEqual(rows[0][0]["callback_data"], "pb:quick:rate:cook:msk:1to3")
                back, home = [x["callback_data"] for x in rows[1]]
                rc.clear(1)
                tap(back)
                self.assertEqual(rc.sessions[1]["step"], "done")
                self.assertIn("3 000 ₽ за смену", edit.call_args.args[2])
                self.assertIn("Изменить ставку", str(edit.call_args))
                self.assertNotIn("Добавить мои данные", str(edit.call_args))
                send.assert_not_called()
                tap(home)
                edit.assert_called_with(1, 21, b.welcome(self.db, 1), b.home_kb(self.db, 1))
                self.assertNotIn(1, rc.sessions)
                self.assertEqual(rc.last(self.db, 1)["revision"], s["revision"])
            member.return_value = False
            tap(back)
            self.assertIn("Подпишись", edit.call_args.args[2])
            member.return_value = True
            rc.remember(self.db, 1, dict(s, revision="b"*16))
            tap(back)
            self.assertIn("заменён", edit.call_args.args[2])
            tap("rc:forget:" + "b"*16)
            tap(edit.call_args.args[3]["inline_keyboard"][0][1]["callback_data"])
            self.assertIsNone(rc.last(self.db,1))
            tap(back)
            self.assertIn("удалён", edit.call_args.args[2])

    def click(self, action):
        rc.callback(b, self.db, 1, 1, "rc:" + rc.sessions[1]["token"] + ":" + action)

    def test_restart_switch_back_keep_cancel_and_replace(self):
        rc.remember(self.db, 1, dict(self.s, revision="a"*16, saved=True))
        with patch.object(b, "member", return_value=True), patch.object(b, "send") as send:
            restart = "rc:new:cook:msk:1to3"
            rc.callback(b, self.db, 1, 1, restart)
            self.assertIn("Бариста", str(send.call_args))
            self.assertNotIn("courier", str(send.call_args))
            stale = rc.sessions[1]["token"]
            self.click("keep")
            self.assertEqual(rc.sessions[1]["step"], "unit")
            self.click("back")
            self.click("barista")
            rc.callback(b, self.db, 1, 1, f"rc:{stale}:cook")
            self.assertEqual(rc.sessions[1]["prof"], "barista")
            self.click("mo")
            self.click("cancel")
            self.assertEqual(rc.last(self.db, 1)["prof"], "cook")
            rc.callback(b, self.db, 1, 1, restart)
            for action in ("barista", "mo", "none", "back", "back", "msk", "lt1", "hour"):
                self.click(action)
            rc.message(b, self.db, 1, "350")
            for action in ("12", "15", "skip"):
                self.click(action)
            s = rc.last(self.db, 1)
            self.assertEqual([s[k] for k in rc.FIELDS], ["barista","msk","lt1","hour",350,12,15,None])
            self.assertFalse(s["saved"])

    def test_archive_empty_then_open_closed_expired_session_and_revoked(self):
        for i in range(1,7):
            self.put(i, 4800, age=10)
        self.put(7, 3000)
        rc.bootstrap(self.db)
        s = dict(self.s, step="done", revision="a"*16)
        rc.remember(self.db, 1, s)
        with patch.object(b, "podbor_allowed", return_value=True), patch.object(b, "send") as send, \
                patch.object(b, "member", return_value=True) as member, patch.object(b, "post_link", return_value="https://t.me/test/8"):
            rc.prompt(b, self.db, 1, s)
            for term in ("весь архив", "закрытые вакансии", "7 дней", "выше 3 000", "Проверить новые вакансии"):
                self.assertIn(term, str(send.call_args))
            self.assertNotIn("🔥", str(send.call_args))
            data = send.call_args.args[2]["inline_keyboard"][0][0]["callback_data"]
            self.put(8, 5100)
            rc.callback(b, self.db, 1, 1, data)
            self.assertIn("test/8", send.call_args.args[1])
            rc.prompt(b, self.db, 1, s)
            self.assertIn("🔥", str(send.call_args))
            self.db.execute("UPDATE posts SET closed=1 WHERE message_id=8")
            rc.callback(b, self.db, 1, 1, data)
            self.assertNotIn("test/8", send.call_args.args[1])
            self.assertIn("4 800 ₽ за смену — медиана", send.call_args.args[1])
            member.return_value = False
            rc.callback(b, self.db, 1, 1, data)
            self.assertIn("Подпишись", send.call_args.args[1])
            member.return_value = True
            rc.remember(self.db, 1, dict(s, revision="b"*16))
            rc.callback(b, self.db, 1, 1, data)
            self.assertIn("заменён", send.call_args.args[1])

    def test_search_failure_is_not_no_vacancies(self):
        with patch.object(b, "podbor_allowed", return_value=True), patch.object(b, "send") as send, \
                patch.object(rc.PB, "match", side_effect=RuntimeError), self.assertLogs(rc.log):
            rc.prompt(b, self.db, 1, dict(self.s, step="done", revision="a"*16))
            self.assertIn("Не удалось проверить", send.call_args.args[1])
            self.assertNotIn("не нашлось", send.call_args.args[1])

    def setUp(self):
        self.db = b.db_connect(":memory:")
        self.addCleanup(self.db.close)
        rc.sessions.clear()
        self.addCleanup(rc.sessions.clear)
        for mod in (b.PO, b.RM, b.IV, b.ZP, b.AN):
            mod.init(b)
        for obj, attr, value in [(rc, "MODE", "on"), (b.ZP, "MIN", 5)]:
            p = patch.object(obj, attr, value)
            p.start()
            self.addCleanup(p.stop)
        self.s = dict(prof="cook", reg="msk", exp="1to3", rate=3000, hours=12, shifts=20,
                      unit="shift", tips=500)
        b.touch_user(self.db, 1)

    def put(self, i, rate, age=0, unit="shift", body="⏰ 10:00–22:00", city="Москва"):
        date = int(time.time()) - age * 86400
        b.save_post(self.db, dict(message_id=i, date=date, text=f"Кафе номер {i}\n{body}"))
        self.db.execute("INSERT INTO vac(message_id,date,prof,city,title,unit,sal_min,sal_max,noexp,kind)"
                        " VALUES(?,?,?,?,?,?,?,?,0,'vacancy')",
                        (i, date, "cook", city, f"Повар {i}", unit, rate, rate))
        self.db.commit()

    def test_hours(self):
        for text, expected in [
            ("⏰ 2/2 11:30–00:00",12.5),("⏰ С 14:15 до 00:00",9.75),("смена с 9 до 21",12),
            ("смены по 12 часов",12),("за 10-часовую смену",10),("⏰ 12,5 ч",12.5),
            ("⏰ 10:00-20:00 или 12:00-22:00",10),("⏰ 16:00–24:00",8),
            ("⏰ 12:00–02:00/04:00",None), ("⏰ 10:00–22:00, пт до 02:00",None),
            ("⏰ 5/2 10–12 часов",None),("⏰ по 12 часов, 10:00–20:00",None),
            ("⏰ 11:00–02:00, пт 12:00–01:00", None), ("⏰ 24:80–00:00",None),
            ("звонить с 10:00 до 22:00",None),("📍 дом 10:00–20:00",None),
            ("⏰ 2/2, обед 12:00–13:00",None), ("⏰ график 5/2",None)]:
            with self.subTest(text=text):
                self.assertEqual(rc.duration(text), expected)

    def test_rate_per_role(self):
        text = ("🍸 Бармен — 4000 ₽ за смену\n🍽 Официант — 2000 ₽ за смену\n"
                "Бармен · ⏰ с 13:00 до 02:00\nОфициант · ⏰ 10:00–22:00, 13:00–00:00")
        b.save_post(self.db, dict(message_id=7,text=text))
        b.analyze_post(self.db,7,use_gpt=False)
        row = self.db.execute("SELECT v.*,p.text FROM vac v JOIN posts p USING(message_id)").fetchone()
        self.assertEqual(rc.offer_hours(b.PB.for_query(row, {"prof":"bar"})),13)
        self.assertIsNone(rc.offer_hours(b.PB.for_query(row, {"prof":"waiter"})))

    def test_first_run_and_index(self):
        self.put(1,4200,100)
        self.put(2,450,unit="hour")
        self.put(3,5000,body="⏰ 10–12 часов")
        self.put(4,90000,unit="month")
        self.put(5,3000,city="Химки")
        rc.bootstrap(self.db)
        first = rc.current(self.db)
        self.assertEqual(sorted(x[0] for x in first["groups"]["cook:msk:hour"]), [350,450])
        self.assertEqual(len(first["groups"]["cook:mo:hour"]), 1)
        self.put(6,6000)
        rc.bootstrap(self.db)
        draft = dict(kind="index", rate_snapshot=rc.prepare(self.db, "2026-12"))
        rc.activate(self.db, dict(draft,kind="vacancy"))
        self.assertEqual(first,rc.current(self.db))
        rc.activate(self.db,draft)
        self.assertEqual(sorted(x[0] for x in rc.current(self.db)["groups"]["cook:msk:hour"]),[350,450,500])
        self.assertEqual(rc.current(self.db)["windows"]["cook:msk:hour"],0)
        rc.activate(self.db,dict(draft,rate_snapshot=first | {"issue":"2026-11"}))
        self.assertEqual(rc.current(self.db)["issue"],"2026-12")

    def test_time_breakdown_for_all_units(self):
        for unit, rate in [("shift", 6000), ("month", 120000), ("hour", 500)]:
            s = dict(self.s, unit=unit, rate=rate, tips=None, hours=12)
            text, share = rc.report(s, None)
            for x in ("500 ₽ в час", "6 000 ₽ за смену", "120 000 ₽ в месяц", "240 ч в месяц"):
                self.assertIn(x, text)
                self.assertNotIn(x, share)
            self.assertIn("· " + rc.UNITS[unit].lower(), text)
            self.assertNotIn("За час в Москве", text)

    def test_article_example_and_hourly_benchmark(self):
        for i in range(5):
            self.put(i, 6000, body="⏰ 10:00–22:00")
        snap = rc.snapshot(self.db)
        s = dict(self.s, rate=6000, hours=14)
        original = s.copy()
        text, share = rc.report(s, snap)
        for part in ("429 ₽ в час", "280 ч в месяц", "120 000 ₽ в месяц",
                     "6 500 ₽ за смену", "медиана 500 ₽/ч", "ниже на 71 ₽/ч"):
            self.assertIn(part, text)
        self.assertIn("на уровне медианы", share)
        self.assertEqual(original, s)
        text, _ = rc.report(dict(s, rate=5000, hours=10), snap)
        self.assertIn("500 ₽ в час", text)
        self.assertIn("200 ч в месяц", text)
        self.assertNotIn("За час в Москве", rc.report(rc.converted(s, "hour"), snap)[0])

    def test_hourly_minimum_and_fractional_hours(self):
        for i in range(5):
            self.put(i, 4500, body="⏰ по договорённости")
        text, _ = rc.report(dict(self.s, hours=8.5, shifts=15), rc.snapshot(self.db))
        self.assertIn("127,5 ч в месяц", text)
        self.assertIn("Медиана по Москве", text)
        self.assertNotIn("За час в Москве", text)

    def test_tips_month_and_privacy(self):
        for i in range(5):
            self.put(i,4000+i*100)
        z=rc.snapshot(self.db)
        text, share=rc.report(self.s,z)
        for part in ["4 200", "28,6%", "1 200", "3 500", "5 из 5"]:
            self.assertIn(part,text)
        self.assertNotIn("3000",share)
        self.assertNotIn("3 000",share)
        converted=rc.converted(self.s,"hour")
        self.assertEqual(converted["rate"],250)
        hourly = rc.report(converted,z)[0]
        self.assertIn("350 ₽ в час",hourly)
        self.assertNotIn("пересчитана",hourly)
        self.assertEqual(rc.converted(dict(self.s,unit="month",rate=60000),"hour")["rate"],250)
        self.assertIn("В Московской области пока мало данных",rc.report(dict(self.s,reg="mo"),z)[0])

    def test_flow(self):
        def cb(data):
            b.on_callback(self.db,dict(id="1",data=data,message=dict(message_id=1,chat={"id":1}),**{"from":{"id":1}}))
        def msg(text):
            b.handle(self.db,{"message":{"chat":{"id":1,"type":"private"},"from":{"id":1},"text":text}})
        with patch.object(b,"member",return_value=True),patch.object(b,"tg"),patch.object(b,"send") as send,patch.object(b,"edit") as edit:
            cb("e:cook:msk:1to3")
            self.assertIn("rc:start:cook:msk:1to3",str(edit.call_args))
            cb("rc:start:cook:msk:1to3")
            unit = "rc:"+rc.sessions[1]["token"]+":shift"
            cb(unit)
            msg("-10")
            self.assertEqual(rc.sessions[1]["step"],"rate")
            msg("3 500 ₽")
            cb(unit)
            self.assertEqual(rc.sessions[1]["step"],"hours")
            msg("25")
            msg("10,5")
            msg("32")
            msg("20")
            token=rc.sessions[1]["token"]
            cb("rc:"+token+":skip")
            self.assertIn("3 500 ₽ за смену",edit.call_args.args[2])
            self.assertNotIn("Сравнить по твоему графику",str(edit.call_args))
            self.assertIsNone(self.db.execute("select 1 from sqlite_master where name='rate_answers'").fetchone())
            save = "rc:"+rc.sessions[1]["token"]+":save"
            cb(save)
            cb(save)
            self.assertEqual(self.db.execute("select count(*) from rate_answers").fetchone()[0],1)
            self.assertNotIn("3500",str([tuple(x) for x in self.db.execute("select * from events")]))
            send.assert_not_called()
            self.assertTrue(all(call.args[:2] == (1, 1) for call in edit.call_args_list))
            cb("home:start")
            self.assertNotIn(1,rc.sessions)

    def test_no_consent_or_cross_user(self):
        rc.sessions[1] = dict(self.s,step="hours",until=time.monotonic()-1)
        self.assertFalse(rc.message(b,self.db,2,"8"))
        self.assertFalse(rc.message(b,self.db,1,"8"))
        self.assertFalse(rc.sessions)

    def test_subscription_and_rejoin(self):
        with patch.object(b,"send") as send,patch.object(b,"member",return_value=False) as member:
            rc.callback(b,self.db,1,1,"rc:start:cook:msk:1to3")
            self.assertEqual(rc.sessions[1]["step"],"locked")
            self.assertIn(b.CHANNEL_INVITE,str(send.call_args))
            self.assertFalse(rc.message(b,self.db,1,"3500"))
            member.return_value=True
            b.complete_pending(self.db,1)
            self.assertEqual(rc.sessions[1]["step"],"unit")
            calls=send.call_count
            b.complete_pending(self.db,1)
            self.assertEqual(send.call_count,calls)
            s=rc.sessions[1]
            s.update(self.s,step="tips")
            member.return_value=False
            rc.message(b,self.db,1,"1500")
            self.assertNotIn("rate",rc.sessions[1])
            self.assertNotIn("Медиана",send.call_args.args[1])
            self.assertFalse(self.db.execute("select 1 from events where type='rate_result'").fetchone())
            member.return_value=None
            rc.callback(b,self.db,1,1,"rc:start:cook:msk:1to3")
            self.assertNotIn(1,rc.sessions)
            self.assertIn("не подтвердил",send.call_args.args[1])

    def test_old_buttons_no_access(self):
        with patch.object(b,"member",return_value=False),patch.object(b,"send"),patch.object(rc,"higher") as jobs:
            for action in ("jobs","save","hour"):
                rc.sessions[1]=dict(self.s,step="done",token="token",until=time.monotonic()+60)
                rc.callback(b,self.db,1,1,"rc:token:"+action)
                self.assertEqual(rc.sessions[1]["step"],"locked")
            jobs.assert_not_called()
            self.assertIsNone(self.db.execute("select 1 from sqlite_master where name='rate_answers'").fetchone())

    def test_fresh_only(self):
        self.put(1,4800)
        self.put(2,6000,age=10)
        self.put(3,7200,city="Химки")
        self.put(4,3000)
        with patch.object(b, "post_link", side_effect=lambda i:f"https://t.me/test/{i}"):
            text=rc.higher(b,self.db,dict(self.s,unit="hour",rate=300))
            self.assertIn("4 800 ₽/смена", text)
            self.assertNotIn("400 ₽/ч", text)
            for i in [2,3,4]:
                self.assertNotIn(f"test/{i}",text)

    def test_publication_not_preview(self):
        for i in range(6):
            self.put(i, 4100+100*i)
        rc.bootstrap(self.db)
        with patch.object(b.PO,"preview"),patch.object(b,"send"),patch.dict("sys.modules", {"cover_gen":None}):
            b.PO.zp_post(self.db,1,1)
        d = b.PO._get(self.db,1)
        self.assertIn("rate_snapshot", d)
        self.assertIsNone(rc.current(self.db)["issue"])
        with patch.object(b.PO,"_check_len",return_value=True),patch.object(b.PO,"guard",return_value=True), \
                patch.object(b.PO,"_cover_file"),patch.object(b.PO,"_markup"),patch.object(b.PO,"_after"), \
                patch.object(b.PO,"_to_channel",side_effect=[b.TgError("error"),{"message_id":50}]),patch.object(b,"send"):
            b.PO.publish(self.db,1,1,1,d)
            self.assertIsNone(rc.current(self.db)["issue"])
            b.PO.publish(self.db,1,1,1,d)
            self.assertEqual(rc.current(self.db)["issue"], b.PO._index_month()[0])
            self.assertIn("Повар",rc.stats(self.db))

    def test_queue_uses_values_from_draft(self):
        self.put(1,4200)
        d = dict(kind="index",rate_snapshot=rc.prepare(self.db,"2026-12"))
        self.put(2,4500)
        b.PO._queue_cols(self.db)
        self.db.execute("insert into post_queue(uid,at,text,draft) values(1,1,'index',?)",(json.dumps(d),))
        r=self.db.execute("select * from post_queue").fetchone()
        with patch.object(b.PO,"_after"),patch.object(b.PO,"_to_channel",return_value={"message_id":90}):
            b.PO._publish_q(self.db,r)
        self.assertEqual(rc.current(self.db),d["rate_snapshot"])

    def test_experience_and_region(self):
        group=[[300,1,False]]*5 + [[500,0,False]]*5
        z={"groups":{"cook:msk:hour":group}}
        for exp, expected in [("none",300),("1to3",500),("gt3",500)]:
            values, _ = rc.sample(z,dict(self.s,unit="hour",exp=exp))
            self.assertEqual([x[0] for x in values],[expected]*5)
        self.assertEqual(rc.sample(z,dict(self.s,unit="hour",reg="mo"))[0],[])

    def test_delivery_failure_then_retry(self):
        rc.sessions[1]=dict(self.s,step="tips",token="t",until=time.monotonic()+60)
        with patch.object(b,"member",return_value=True), patch.object(b,"send") as send:
            send.side_effect=b.TgError("timeout")
            with self.assertRaises(b.TgError):
                rc.message(b,self.db,1,"101",12)
            self.assertEqual(rc.sessions[1]["step"],"tips")
            self.assertFalse(self.db.execute("select 1 from events where type='rate_result'").fetchone())
            send.side_effect=None
            rc.message(b,self.db,1,"101",13)
            token=rc.sessions[1]["token"]
            send.side_effect=b.TgUncertain("lost confirmation")
            with self.assertRaises(b.TgUncertain):
                rc.callback(b,self.db,1,1,"rc:"+token+":save")
            send.side_effect=None
            rc.callback(b,self.db,1,1,"rc:"+token+":save")
            self.assertEqual(self.db.execute("select count(*) from rate_answers").fetchone()[0],1)

    def test_replay_and_cancel(self):
        rc.sessions[1]=dict(self.s,step="hours",token="old",until=time.monotonic()+60)
        with patch.object(b,"member",return_value=True), patch.object(b,"send",return_value={"message_id":21}):
            rc.message(b,self.db,1,"10",20)
            rc.message(b,self.db,1,"10",20)
            rc.callback(b,self.db,1,1,"rc:old:cancel")
            self.assertEqual(rc.sessions[1]["step"],"shifts")
            rc.callback(b,self.db,1,1,"rc:"+rc.sessions[1]["token"]+":cancel")
            self.assertNotIn(1,rc.sessions)

    def test_malformed_snapshot_and_repair(self):
        self.put(5,4000)
        fresh=rc.prepare(self.db,"2026-12")
        for bad in ["{","null","[]",'{"stamp":1,"groups":{}}',
                    json.dumps(fresh | {"groups":{"cook:msk:hour":[[float("nan"),1,False]]}})]:
            self.db.execute("insert or replace into state values(?,?)",(rc.KEY,bad))
            with self.assertLogs("salary_compare",level="ERROR"):
                self.assertIsNone(rc.current(self.db))
                self.assertIn("Пока нет",rc.stats(self.db))
                rc.activate(self.db,dict(kind="index",rate_snapshot=fresh))
            self.assertEqual(rc.current(self.db),fresh)
            rc.activate(self.db,dict(kind="index",rate_snapshot={"issue":"2027-01"}))
            self.assertEqual(rc.current(self.db),fresh)

    def test_ambiguous_intervals(self):
        for line in ["с 10 до 22 или до 23","10:00–22:00, пт до 23","10 часов 90 минут",
                     "11:00–22:00 или сутки","12:00–01:00/04:00","с 13 до 26"]:
            self.assertIsNone(rc.duration("⏰ "+line),line)

    def test_random_shift_lengths(self):
        rng=random.Random(1912)
        for _ in range(3000):
            start=rng.randrange(1440)
            length=rng.randrange(60,1440)
            end=(start+length)%1440
            sep=rng.choice(["–","-","—"," до "])
            line=f"⏰ с {start//60}:{start%60:02}{sep}{end//60}:{end%60:02}"
            self.assertAlmostEqual(rc.duration(line),length/60,msg=line)

    def test_random_personal_rates(self):
        rng=random.Random(1226)
        for _ in range(2000):
            unit=rng.choice(list(rc.UNITS))
            s=dict(self.s,rate=rng.randint(1,999999),unit=unit,hours=rng.randint(1,48)/2,shifts=rng.randint(1,31))
            for dest in rc.UNITS:
                self.assertAlmostEqual(rc.converted(rc.converted(s,dest),unit)["rate"],s["rate"])
            rows=[[s["rate"],0,False]]*5
            z=dict(stamp=1700000000,issue=None,groups={"cook:msk:"+unit:rows})
            text,_=rc.report(s,z)
            self.assertIn("на уровне медианы",text)
            self.assertIn("0 из 5",text)

    def test_bad_values_and_independent_users(self):
        with patch.object(b,"member",return_value=True),patch.object(b,"send"):
            for uid in (1,2):
                rc.sessions[uid]=dict(self.s,step="rate",token=str(uid),until=time.monotonic()+60)
            for bad in ["-3","1₽5","0","8/2","3 00","  ","3000\n4000","1e4","9"*4096,"🍷","💵"]:
                rc.message(b,self.db,1,bad)
                self.assertEqual(rc.sessions[1]["step"],"rate",bad)
            rc.message(b,self.db,1,"3\u202f500 ₽")
            self.assertEqual(rc.sessions[1]["rate"],3500)
            self.assertEqual(rc.sessions[2]["step"],"rate")
            rc.callback(b,self.db,2,2,"rc:"+rc.sessions[1]["token"]+":12")
            self.assertEqual(rc.sessions[1]["step"],"hours")

    def test_admin_only_and_read_only(self):
        self.put(1,4200)
        rc.bootstrap(self.db)
        m={"chat":{"type":"private","id":1},"from":{"id":1},"text":"/rate_stats"}
        with patch.object(b,"ADMIN_IDS",{1}),patch.object(b,"send") as send:
            count=self.db.total_changes
            b.handle(self.db,{"message":m})
            self.assertIn("Добровольных ответов",send.call_args.args[1])
            self.assertEqual(count,self.db.total_changes)
        with patch.object(b,"ADMIN_IDS",set()),patch.object(b,"send") as send,patch.object(rc,"stats") as stats:
            b.handle(self.db,{"message":m})
            stats.assert_not_called()

    def test_caption_matches_available_actions(self):
        body=b.result_text("cook","mo","1to3",self.db,1)
        self.assertIn("🔓 Полный разбор",body)
        self.assertIn("📊 Мне недоплачивают?",body)
        self.assertIn("Обе функции доступны подписчикам канала.",body)
        self.assertEqual(body.count("подписчик"),1)
        with patch.object(rc,"MODE","off"):
            old=b.result_text("cook","mo","1to3",self.db,1)
            self.assertNotIn("Мне недоплачивают?",old)
            self.assertIn("🔓 Полный разбор",old)
            self.assertIn("открыт для подписчиков канала",old)

    def test_windows_and_independent_units(self):
        for i,age in enumerate([1,4,10,20,40,70,105]):
            self.put(i,3000+i*100,age,body="⏰ 10:00–22:00" if i>=2 else "⏰ по договорённости")
            self.put(100+i,100000+i*100,age,unit="month")
            self.put(200+i,8000+i*100,age,city="Химки")
        z=rc.snapshot(self.db,"2026-12")
        self.assertEqual(z["windows"]["cook:msk:shift"],60)
        self.assertEqual(z["windows"]["cook:msk:hour"],0)
        self.assertEqual(z["windows"]["cook:msk:month"],60)
        self.assertEqual(len(z["groups"]["cook:msk:hour"]),5)
        self.put(10,350,55,unit="hour",body="⏰ гибкий график")
        z=rc.snapshot(self.db,"2026-12")
        self.assertEqual(z["windows"]["cook:msk:hour"],90)
        self.assertIn("90 дней",rc.report(dict(self.s,reg="msk",unit="hour"),z)[0])
        self.put(11,4000,2)
        z=rc.snapshot(self.db,"2026-12")
        self.assertEqual(z["windows"]["cook:msk:shift"],30)
        self.assertEqual(len(rc.sample(z,dict(self.s,reg="mo"))[0]),4)
        main, by_hour = rc.report(dict(self.s, reg="msk"), z)[0].split("🕐")
        self.assertIn("30 дней", main)
        self.assertNotIn("60 дней", main)
        self.assertIn("60 дней", by_hour)
        self.assertNotIn("30 дней", by_hour)
        self.assertNotEqual(rc.sample(z,self.s),rc.sample(z,dict(self.s,reg="mo")))
        self.assertTrue(rc.moscow_available(dict(self.s,reg="mo"),z))
        self.put(999,8600,1,city="Химки")
        z=rc.snapshot(self.db,"2026-12")
        self.assertFalse(rc.moscow_available(dict(self.s,reg="mo"),z))
        mo, shared = rc.report(dict(self.s,reg="mo"),z)
        self.assertIn("Медиана по Московской области — <b>8 200", mo)
        self.assertIn("30 дней",mo)
        self.assertIn("За час в Московской области",mo)
        self.assertIn("Московской области",shared)

    def test_personal_equivalents_do_not_change_job_filter(self):
        for i in range(5):
            self.put(i,4200,body="⏰ с 14:00 до 02:00")
        self.put(10,5000,body="⏰ 10:00–22:00 или 10:00–23:00")
        self.put(11,6500,city="Химки")
        self.put(12,300,unit="hour",body="⏰ по договорённости")
        rc.bootstrap(self.db)
        s=dict(self.s,unit="hour",reg="mo",rate=300,step="done",revision="a"*16)
        with patch.object(b,"send") as send:
            rc.prompt(b,self.db,1,s)
            text=str(send.call_args)
            self.assertIn("Сравнить с Москвой",text)
            self.assertNotIn("350 ₽ в час",text)
            rc.remember(self.db,1,s)
            rc.advance(b,self.db,1,s,"moscow")
            text = str(send.call_args)
            self.assertIn("350 ₽ в час",text)
            self.assertIn("5 из 6",text)
            self.assertEqual(rc.last(self.db,1)["reg"],"mo")
            self.assertIn("3 600 ₽ за смену", text)
            self.assertIn("72 000 ₽ в месяц", text)
            for term in ("Сравнить по твоему графику","пересчитан","₽/смена","₽/мес."):
                self.assertNotIn(term,text)
        with patch.object(b,"post_link",side_effect=lambda n:f"https://t.me/test/{n}"):
            jobs=rc.higher(b,self.db,s)
            self.assertIn("test/11",jobs)
            self.assertNotIn("test/10",jobs)

    def test_restore_edit_donate_delete_isolated(self):
        def tap(action):
            rc.callback(b,self.db,1,1,"rc:"+rc.sessions[1]["token"]+":"+action)
        with patch.object(b,"member",return_value=True) as member,patch.object(b,"send") as send:
            rc.callback(b,self.db,1,1,"rc:start:cook:mo:1to3")
            tap("shift")
            for v in ("4500","10","20","100"):
                rc.message(b,self.db,1,v)
            old=rc.last(self.db,1)
            self.assertIsNone(rc.last(self.db,2))
            self.assertIn("rc:last",str(b.home_kb(self.db,1)))
            self.assertIn("rc:last",str(b.professions_kb(1,self.db)))
            self.assertNotIn("4500",str(b.home_kb(self.db,1)))
            tap("save")
            rc.sessions.clear()
            rc.callback(b,self.db,1,1,"rc:last")
            tap("save")
            self.assertEqual(self.db.execute("select count(*) from rate_answers").fetchone()[0],1)
            tap("change")
            tap("back")
            self.assertEqual(rc.sessions[1]["rate"],4500)
            tap("change")
            rc.message(b,self.db,1,"5100")
            self.assertEqual(rc.last(self.db,1)["hours"],10)
            self.assertEqual(rc.last(self.db,1)["rate"],5100)
            rc.callback(b,self.db,1,1,"rc:forget:"+old["revision"])
            self.assertIsNotNone(rc.last(self.db,1))
            member.return_value=False
            rc.callback(b,self.db,1,1,"rc:last")
            self.assertNotIn("5 100",str(send.call_args))
            self.assertEqual(rc.sessions[1]["step"],"locked")
            member.return_value=True
            rc.resume(b,self.db,1)
            self.assertIn("5 100",send.call_args.args[1])
            rc.callback(b,self.db,1,1,"rc:forget:"+rc.last(self.db,1)["revision"])
            self.assertIsNotNone(rc.last(self.db,1))
            rc.callback(b,self.db,1,1,send.call_args.args[2]["inline_keyboard"][0][1]["callback_data"])
            self.assertIsNone(rc.last(self.db,1))
            self.assertNotIn(1,rc.sessions)
            self.assertEqual(self.db.execute("select count(*) from rate_answers").fetchone()[0],1)
