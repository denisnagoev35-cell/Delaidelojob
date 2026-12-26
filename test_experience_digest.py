import datetime as dt
import json
import time
import unittest
from contextlib import ExitStack
from unittest.mock import patch
from xml.etree import ElementTree

import bot as b
import mail_audit as ma
import podbor as pb
import publication_rates as pr


def stamp(day, hour=20):
    return int(dt.datetime(2026,12,day,hour,tzinfo=pb.MSK).timestamp())


NOW = stamp(26)
POST = ("🍸 Бармен-официант — 3 500 ₽ + 10% с кухни и бара\n📍 м. улица 1905 года\n"
        "⭐ Разовая смена · 22–23.12\n⏰ 22.12 и 23.12, 12:00–00:00")


class Experience(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.c = b.db_connect(":memory:")
        stack.callback(self.c.close)
        for obj,key,value in [(time,"time",lambda:NOW),(b,"PODBOR_FOR_ALL",True),
                              (b,"CHANNEL","@example"),(b,"ADMIN_IDS",set()),(b.DG,"B",b)]:
            stack.enter_context(patch.object(obj,key,value))
        self.send = stack.enter_context(patch.object(b,"send"))
        self.member = stack.enter_context(patch.object(b,"member",return_value=True))
        self.q = dict(prof="waiter",place="msk",exp="lt1",salary=3000,schedule="any")
        self.c.execute("INSERT INTO users(id,last_seen) VALUES(1,?)",(NOW,))
        self.c.execute("INSERT INTO subs(user_id,query,created) VALUES(1,?,?)",
                       (json.dumps(self.q),stamp(21)))
        self.c.commit()

    def post(self,i,body=None,day=24,**fields):
        text = body or f"Официант в кафе {i} & бар"
        ts = stamp(day)
        self.c.execute("INSERT INTO posts(message_id,date,text,tags) VALUES(?,?,?,?)",(i,ts,text,"#официант"))
        data = dict(profs=["waiter"],cities=["Москва"],sal_min=4000,unit="shift",kind="vacancy")
        data.update(fields)
        pb.store(self.c,i,ts,text,data,"rules")
        self.c.commit()

    def summary(self):
        ma.experience_summary(b,self.c,1)

    def test_calendar(self):
        for date in ("22–23.12","22—23.12","22.12 и 23.12","23.12.26","23.12.2026",
                     "23 декабря","22.12–23.12","22, 23.12"):
            r = dict(text="Подмена · "+date,date=stamp(21))
            self.assertFalse(pb.offer_expired(r,stamp(24,0)-1),date)
            self.assertTrue(pb.offer_expired(r,stamp(24,0)),date)
            self.assertIsNone(pr.shift_label(r["text"],r["date"],NOW))
        for text in ("Разовая смена 31.12–01.01","Подмена 29.12","Подмена 31.02",
                     "Открытие 20.12","Смены 2/2 · 10:00–22:00","Подмена без даты"):
            self.assertFalse(pb.offer_expired(dict(text=text,date=stamp(21)),NOW))
        self.assertEqual(pr.shift_label("Подмена 31.12–01.01",NOW,NOW),"разовая смена 31.12, 01.01")

    def test_454_all_paths(self):
        self.post(454,POST,22,profs=["waiter","bar"])
        self.assertEqual(pb.match(self.c,self.q),([],[]))
        self.assertEqual(b.fresh_vacancies(self.c,"#официант"),[])
        self.assertEqual(b.DG.pick(self.c),[])
        self.summary()
        self.c.execute("UPDATE subs SET query=?",(json.dumps(dict(self.q,exp="any")),))
        b.notify_subscribers(self.c,454)
        self.assertFalse(self.c.execute("SELECT 1 FROM sub_queue").fetchone())
        self.c.execute("INSERT INTO sub_queue VALUES(1,454,?)",(NOW,))
        self.assertEqual(b.send_digest(self.c,1),0)
        self.send.assert_not_called()

    def test_only_unknown_and_dedup(self):
        self.post(1)
        self.post(2,noexp=1)
        self.post(3,sal_min=1000)
        self.post(4,cities=["Химки"])
        self.post(5,day=20)
        self.post(6)
        self.post(7)
        self.c.execute("UPDATE posts SET closed=1 WHERE message_id=6")
        self.c.execute("INSERT INTO mail_delivery VALUES('vac',1,7,'sent',?)",(NOW,))
        self.post(8,"Официант · Опыт от 2 лет",noexp=0)
        self.summary()
        self.post(9)
        self.summary()
        self.send.assert_called_once()
        uid,text,kb = self.send.call_args.args
        root = ElementTree.fromstring("<root>"+text+"</root>")
        self.assertEqual([a.attrib["href"] for a in root.findall("a")],["https://t.me/example/1"])
        self.assertIn("уточни",text)
        self.assertIn("Ещё одна вакансия для тебя",text)
        self.assertIn("работодатель не указал",text)
        self.assertIn("Твои настройки поиска сохранены",text)
        self.assertEqual(kb,b.kb([[("🔕 Только точные совпадения","sb:exp_off")]]))
        self.assertIn("с уточнением опыта — 1",ma.describe(b,self.c,self.c.execute("SELECT * FROM subs").fetchone()))
        self.c.execute("UPDATE vac SET noexp=1 WHERE message_id=1")
        b.notify_subscribers(self.c,1)
        self.send.assert_called_once()

    def test_schedule_and_consent(self):
        self.post(10)
        for hour in (10,19,21,23):
            with patch.object(b,"msk_now",return_value=time.gmtime(hour*3600)):
                self.summary()
        self.send.assert_not_called()
        for field in ("active=0","paused_at=1","ping_at=1"):
            self.c.execute("UPDATE subs SET "+field)
            self.summary()
            self.c.execute("UPDATE subs SET active=1,paused_at=NULL,ping_at=NULL")
        self.send.assert_not_called()
        b.sub_callback(self.c,1,1,5,"sb:exp_off")
        self.send.reset_mock()
        self.summary()
        self.send.assert_not_called()
        self.assertEqual(self.c.execute("SELECT active FROM subs").fetchone()[0],1)
        b.sub_callback(self.c,1,1,5,"sb:exp_on")
        self.send.reset_mock()
        b.subs_tick(self.c)
        b.subs_tick(self.c)
        self.send.assert_called_once()

    def test_membership_and_block(self):
        self.post(11)
        self.member.return_value=None
        with self.assertRaises(b.TgError):
            self.summary()
        self.send.assert_not_called()
        self.member.return_value=False
        self.summary()
        self.assertNotIn("t.me/example/11",self.send.call_args.args[1])
        self.assertIsNotNone(self.c.execute("SELECT paused_at FROM subs").fetchone()[0])
        b.set_pending_blocked(self.c,1,True)
        self.member.return_value=True
        self.summary()
        self.send.assert_called_once()

    def test_retry_and_uncertain(self):
        self.post(12)
        self.send.side_effect=[b.TgError("retry"),b.TgUncertain("lost")]
        with self.assertRaises(b.TgError):
            self.summary()
        self.assertFalse(b.DL.seen(self.c,"vac",1,12))
        self.summary()
        self.summary()
        self.assertEqual(self.send.call_count,2)
        self.assertEqual(self.c.execute("SELECT status FROM mail_delivery WHERE kind='vac'").fetchone()[0],"uncertain")

    def test_schedule_mismatch(self):
        self.post(13,schedule="5/2")
        self.c.execute("UPDATE subs SET query=?",(json.dumps(dict(self.q,schedule="shift")),))
        self.summary()
        self.send.assert_not_called()

    def test_limit_and_next_day(self):
        for i in range(1,13):
            self.post(i)
        self.summary()
        text = self.send.call_args.args[1]
        self.assertLessEqual(len(text.encode("utf-16-le")),7600)
        self.assertIn("Ещё несколько вакансий для тебя",text)
        self.assertIn("работодатели не указали",text)
        self.assertEqual(text.count("<a "),10)
        with patch("time.time",return_value=NOW+86400):
            self.summary()
        self.assertEqual(self.send.call_count,2)
        self.assertEqual(self.send.call_args.args[1].count("<a "),2)
        self.assertEqual(self.c.execute("SELECT count(*) FROM mail_delivery WHERE kind='vac'").fetchone()[0],12)

    def test_exact_delivery_after_extra_optout(self):
        self.post(20)
        self.summary()
        key = self.send.call_args.args[2]["inline_keyboard"][0][0]["callback_data"]
        b.sub_callback(self.c,1,1,5,key)
        self.assertIn("только точные совпадения",self.send.call_args.args[1])
        self.assertEqual(json.loads(self.c.execute("SELECT query FROM subs").fetchone()[0]),self.q)
        self.send.reset_mock()
        self.post(21,noexp=1)
        b.notify_subscribers(self.c,21)
        self.send.assert_called_once()
        self.assertIn("t.me/example/21",self.send.call_args.args[1])
