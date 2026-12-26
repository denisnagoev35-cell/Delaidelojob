import unittest
from unittest.mock import patch
from xml.etree import ElementTree
import datetime as dt
import bot as b
import weekly as w

END = int(dt.datetime(2026,12,26,tzinfo=w.PB.MSK).timestamp())
DAY=86400


class Weekly(unittest.TestCase):
    def setUp(self):
        self.db=b.db_connect(":memory:")
        self.addCleanup(self.db.close)
        clock=patch("time.time",return_value=END+600)
        clock.start()
        self.addCleanup(clock.stop)
        minimum=patch.object(w.ZP,"MIN",5)
        minimum.start()
        self.addCleanup(minimum.stop)

    def put(self,i,age,pay=4000,unit="shift",closed=0,body=None,cities=None):
        when=END-age
        text=body or f"Повар в кафе номер {i}"
        self.db.execute("INSERT INTO posts(message_id,date,text,closed) VALUES(?,?,?,?)",(i,when,text,closed))
        b.PB.store(self.db,i,when,text,dict(profs=["cook"],cities=cities or ["Москва"],sal_min=pay,
                                          unit=unit,kind="vacancy"),"rules")
        self.db.commit()

    def test_calendar_and_counts(self):
        self.put(1,14*DAY)
        self.put(2,14*DAY+1)
        self.put(3,7*DAY,closed=1)
        self.put(4,1,body="Повар в кафе номер 3",closed=1)
        self.put(5,0)
        self.put(6,7*DAY+1)
        self.put(7,DAY,body="Повар\n⭐ Подмена 23.12")
        self.put(8,DAY,cities=["Москва","Химки"])
        text=w.report(self.db)
        self.assertIn("12.12–18.12 → 19.12–25.12",text)
        self.assertIn("Повар · 2 → 3\n  за смену · 2 → 2",text)
        self.assertIn("Повар · 0 → 1",text)
        self.assertNotIn("₽",text)

    def test_threshold_and_median(self):
        for i in range(5):
            self.put(i+1,DAY,pay=5000 if i else 9000)
            self.put(i+10,9*DAY,pay=4000)
        self.put(20,DAY,pay=300,unit="hour")
        self.assertIn("за смену · 5 → 5 · 5 000 ₽\n",w.report(self.db))
        self.assertNotIn("+1 000",w.report(self.db))
        self.db.execute("DELETE FROM vac WHERE message_id=10")
        self.assertIn("за смену · 4 → 5 · 5 000 ₽\n",w.report(self.db))
        self.db.execute("DELETE FROM vac WHERE message_id=1")
        self.assertNotIn("₽",w.report(self.db))

    def test_admin_only_readonly(self):
        self.db.execute("PRAGMA query_only=ON")
        with patch.object(b,"ADMIN_IDS",{1}),patch.object(b,"send") as send:
            for uid,kind in ((2,"private"),(1,"group"),(1,"private")):
                b.handle(self.db,{"message":{"text":"/weekly@bot","from":{"id":uid},"chat":{"id":uid,"type":kind}}})
            send.assert_called_once()
            self.assertEqual(send.call_args.args[0],1)
            ElementTree.fromstring("<root>"+send.call_args.args[1]+"</root>")

    def test_comparisons_and_zero_volume(self):
        for i in range(10):
            self.put(i+1,DAY,pay=5000)
            self.put(i+11,8*DAY,pay=4000)
        data=w.snapshot(self.db,END)
        self.assertIn("+1 000 ₽",w.report(self.db))
        text,kb=w.card(b,data,"cook","msk")
        self.assertIn("Обзор за неделю · Повар · Москва",text)
        self.assertIn("На 1 000 ₽ выше",text)
        self.assertIsNone(w.card(b,data,"cook","mo"))
        self.assertEqual(len(kb["inline_keyboard"]),2)
        self.assertNotIn("недоплачивают",str(kb))
        self.assertNotIn("подбор",str(kb))
        self.assertIn("Посмотреть вакансии за неделю",str(kb))
        self.assertNotIn("открыт",(text+str(kb)+w.report(self.db)).lower())
        self.db.execute("UPDATE posts SET closed=1")
        text,kb=w.card(b,w.snapshot(self.db,END),"cook","msk")
        self.assertNotIn("закрыт",text.lower())
        self.assertNotIn("wk:jobs",str(kb))

    def test_rate_must_belong_to_counted_post(self):
        self.put(5,DAY)
        orig=w.PR.fixed_rates
        def wrong(rows,prof):
            for r in orig(rows,prof):
                yield dict(r,prof="hostess")
        with patch.object(w.PR,"fixed_rates",side_effect=wrong):
            data=w.snapshot(self.db,END)
            self.assertFalse(data[4]["msk","hostess","shift",1])
            self.assertIn("№5",w.audit(b,self.db))

    def test_audit_candidates_are_not_merged(self):
        self.put(10,8*DAY,body="Кафе у реки Повар 5000 за смену @chef_one")
        self.put(15,DAY,body="Кафе у реки Повар 5500 за смену @chef_one",pay=5500)
        self.db.execute("INSERT INTO posts(message_id,date,text,closed) VALUES(20,?,'новости',0)",(END,))
        self.db.execute("PRAGMA query_only=ON")
        text=w.audit(b,self.db)
        self.assertIn("без записи вакансии — 1",text)
        self.assertIn("Итого без повторов — 2",text)
        self.assertIn("Возможные поднятия — 1",text)
        self.assertIn("№10",text)
        self.assertIn("№15",text)

    def test_opt_in_and_monday(self):
        b.touch_user(self.db,1)
        b.set_user(self.db,1,profession="cook",region="msk",exp="lt1")
        self.assertIn("wk:ask:cook:msk",str(b.final_kb(1,self.db,"cook")))
        for i in range(3):
            self.put(i+1,DAY,body=f"Повар в кафе {i} без опыта")
        monday=END+2*DAY+18*3600
        with patch.object(b,"send") as send,patch.object(b,"edit"),patch.object(b,"_answer"):
            def tap(data):
                b.handle(self.db,{"callback_query":{"id":"a","from":{"id":1},"data":data,
                          "message":{"chat":{"type":"private","id":1},"message_id":12}}})
            tap("wk:ask:cook:msk")
            tap("wk:no:cook:msk")
            self.assertFalse(w.active(self.db,1))
            tap("wk:on:cook:msk")
            tap("wk:on:cook:msk")
            b.set_user(self.db,1,profession="bar")
            self.assertEqual(w.active(self.db,1)["profession"],"cook")
            self.assertFalse(self.db.execute("SELECT * FROM subs").fetchone())
            send.reset_mock()
            with patch("time.time",return_value=monday-1):
                w.tick(b,self.db)
            send.assert_not_called()
            with patch("time.time",return_value=monday):
                w.tick(b,self.db)
                w.tick(b,self.db)
                send.assert_called_once()
                _,text,kb=send.call_args.args
                self.assertIn("Новых вакансий — <b>3",text)
                self.assertNotIn("Медианная",text)
                self.assertIn("без опыта — 3",text)
                self.db.execute("UPDATE posts SET closed=1 WHERE message_id=1")
                tap(kb["inline_keyboard"][0][0]["callback_data"])
                self.assertNotIn('/1"',send.call_args.args[1])
                self.assertIn('/2"',send.call_args.args[1])
                tap(kb["inline_keyboard"][1][0]["callback_data"])
                self.assertFalse(w.active(self.db,1))
                self.assertIn("отправлено 1",w.metrics(self.db))
                self.assertIn("отправлено 0",w.metrics(self.db,{1}))

    def test_paused_and_uncertain(self):
        for i in range(3):
            self.put(i+1,DAY)
        for uid in (1,2):
            self.db.execute("INSERT INTO weekly_subs VALUES(?,'cook','msk',1,1)",(uid,))
        b.set_pending_blocked(self.db,1,True)
        with patch("time.time",return_value=END+2*DAY+18*3600),patch.object(b,"send",side_effect=b.TgUncertain("lost")) as send:
            w.tick(b,self.db)
            w.tick(b,self.db)
            send.assert_called_once()
            self.assertEqual(send.call_args.args[0],2)
            self.assertEqual(self.db.execute("SELECT status FROM mail_delivery WHERE kind='weekly'").fetchone()[0],"uncertain")

    def test_weekly_controls_reuse_original_message(self):
        b.touch_user(self.db,1)
        b.set_user(self.db,1,profession="cook",region="msk",exp="lt1")
        for mod in (b.AN,b.IV,b.RM,b.ZP):
            mod.init(b)
        message={"chat":{"type":"private","id":1},"message_id":12,"text":"Разбор",
                 "reply_markup":b.final_kb(1,self.db,"cook")}
        def fake(method,**kw):
            self.assertEqual(method,"editMessageText")
            self.assertEqual((kw["chat_id"],kw["message_id"]),(1,12))
            message.update(text=kw["text"],reply_markup=kw["reply_markup"])
            return message
        def tap(action):
            buttons=[x.get("callback_data") for row in message["reply_markup"]["inline_keyboard"] for x in row]
            self.assertIn(action,buttons)
            b.on_callback(self.db,{"id":"a","from":{"id":1},"data":action,"message":message})
        with patch.object(b,"tg",side_effect=fake), patch.object(b,"member",return_value=True), \
                patch.object(b,"_answer"), patch.object(b,"send") as send:
            self.assertIn("📈 Получать обзор за неделю",str(message))
            tap("wk:ask:cook:msk")
            tap("nav:full:cook")
            self.assertFalse(w.active(self.db,1))
            tap("wk:ask:cook:msk")
            tap("wk:on:cook:msk")
            tap("nav:full:cook")
            tap("wk:manage:full")
            tap("home:start")
            tap("wk:manage")
            tap("wk:off:cook:msk")
            tap("home:start")
            self.assertEqual(message["text"],b.welcome(self.db,1))
            self.assertFalse(w.active(self.db,1))
            send.assert_not_called()
