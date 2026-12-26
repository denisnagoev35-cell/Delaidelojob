import json
import time
import unittest
from unittest.mock import patch
from xml.etree import ElementTree

import bot as b
import mail_audit as ma


class MailAudit(unittest.TestCase):
    def setUp(self):
        self.c = b.db_connect(":memory:")
        self.addCleanup(self.c.close)
        self.now = int(time.time())
        self.q = dict(prof="cook",place="msk",salary=5000,exp="none",schedule="any")
        self.c.execute("INSERT INTO users(id,last_seen) VALUES(1,?)",(self.now,))
        self.c.execute("INSERT INTO subs(user_id,query,created) VALUES(1,?,?)",
                       (json.dumps(self.q),self.now-ma.WEEK))
        self.c.commit()
        for attr, value in [("PODBOR_FOR_ALL",True),("ADMIN_IDS",set())]:
            self.enter_patch(patch.object(b,attr,value))
        self.send = self.enter_patch(patch.object(b,"send"))
        self.edit = self.enter_patch(patch.object(b,"edit"))
        self.member = self.enter_patch(patch.object(b,"member",return_value=True))
        self.enter_patch(patch.object(b,"msk_now",return_value=time.gmtime(13*3600)))
        self.enter_patch(patch.object(ma,"_next_check",0))

    def enter_patch(self, p):
        self.addCleanup(p.stop)
        return p.start()

    def post(self, city="Москва", pay=4000, age=60):
        ts = self.now-age
        body = "Повар в кафе"
        self.c.execute("INSERT INTO posts(message_id,date,text) VALUES(10,?,?)",(ts,body))
        b.PB.store(self.c,10,ts,body,dict(profs=["cook"],cities=[city],sal_min=pay,
                   unit="shift",noexp=1,kind="vacancy"),"rules")
        self.c.commit()

    def check(self, delta=0):
        ma.check(b,self.c,self.c.execute("SELECT * FROM subs").fetchone(),self.now+delta)

    def buttons(self):
        _, text, kb = self.send.call_args.args
        ElementTree.fromstring("<root>"+text+"</root>")
        keys = [x["callback_data"] for row in kb["inline_keyboard"] for x in row]
        self.assertTrue(all(len(x.encode())<=64 for x in keys))
        return keys

    def test_notice(self):
        self.post()
        self.check(-1)
        self.send.assert_not_called()
        self.check()
        self.check(ma.WEEK)
        self.send.assert_called_once()
        self.assertIn("Есть 1 похожая вакансия.",self.send.call_args.args[1])
        near,filters,keep,stop = self.buttons()
        b.sub_callback(self.c,1,1,2,near)
        self.assertIn("ставка ниже",self.edit.call_args.args[2] if self.edit.call_args else self.send.call_args.args[1])
        b.sub_callback(self.c,1,1,2,filters)
        self.assertIn("Что изменить",self.send.call_args.args[1])
        b.sub_callback(self.c,1,1,2,keep)
        self.assertEqual(self.c.execute("SELECT active FROM subs").fetchone()[0],1)
        b.sub_callback(self.c,1,1,2,stop)
        self.assertEqual(self.c.execute("SELECT active FROM subs").fetchone()[0],0)
        b.sub_callback(self.c,1,1,2,keep)
        self.assertIn("уже выключена",self.edit.call_args.args[2])

    def test_empty_and_stale(self):
        self.check()
        self.assertNotIn("Похожие",self.send.call_args.args[1])
        self.assertEqual(len(self.buttons()),3)
        b.event(self.c,1,"sub_on")
        b.sub_callback(self.c,1,1,2,self.buttons()[-1])
        self.assertEqual(self.c.execute("SELECT active FROM subs").fetchone()[0],1)
        self.assertIn("изменились",self.edit.call_args.args[2])

    def test_exclusions(self):
        ma.tick(b,self.c,22)
        ma.tick(b,self.c,9)
        self.member.return_value = None
        self.check()
        self.member.return_value = False
        self.check()
        self.member.return_value = True
        for cond in ("active=0","paused_at=1","ping_at=1"):
            self.c.execute("UPDATE subs SET "+cond)
            self.check()
            self.c.execute("UPDATE subs SET active=1,paused_at=NULL,ping_at=NULL")
        self.c.execute("INSERT INTO sub_queue VALUES(1,10,1)")
        self.check()
        self.c.execute("DELETE FROM sub_queue")
        self.post(pay=5000)
        self.check()
        self.send.assert_not_called()

    def test_reset_after_delivery(self):
        self.check()
        self.c.execute("INSERT INTO mail_delivery VALUES('vac',1,20,'sent',?)",(self.now,))
        self.check(1)
        self.send.assert_called_once()
        self.check(ma.WEEK)
        self.assertEqual(self.send.call_count,2)

    def test_uncertain(self):
        self.send.side_effect = b.TgUncertain("timeout")
        ma.tick(b,self.c,13)
        self.check()
        self.send.assert_called_once()

    def test_multi_city_and_duplicate(self):
        self.post("Химки",5000)
        with patch.object(b.GR,"enqueue") as graduate:
            for cities in (["Москва","Химки"],["Химки"],["Москва"]):
                b.correct_vacancy(self.c,10,city=cities[0],cities=cities)
            graduate.assert_not_called()
        self.send.assert_called_once()
        self.assertTrue(b.DL.seen(self.c,"vac",1,10))

    def test_salary_night(self):
        self.post()
        with patch.object(b,"msk_now",return_value=time.gmtime(23*3600)):
            b.correct_vacancy(self.c,10,sal_min=6000)
        self.send.assert_not_called()
        self.assertEqual(b.send_digest(self.c,1),1)
        self.assertEqual(b.send_digest(self.c,1),0)

    def test_no_archive(self):
        self.post(age=ma.WEEK+100)
        b.correct_vacancy(self.c,10,sal_min=6000)
        self.send.assert_not_called()

    def test_unchanged_closed_and_preexisting(self):
        self.post(pay=5000)
        b.correct_vacancy(self.c,10,sal_min=5500)
        b.event(self.c,1,"sub_on")
        b.correct_vacancy(self.c,10,sal_min=3000)
        b.correct_vacancy(self.c,10,sal_min=6000)
        self.c.execute("UPDATE posts SET closed=1")
        b.correct_vacancy(self.c,10,sal_min=7000)
        self.send.assert_not_called()

    def test_rass(self):
        self.post()
        self.c.execute("UPDATE subs SET paused_at=1")
        self.c.execute("INSERT INTO membership(user_id,current,observed_at) VALUES(1,0,1)")
        self.c.execute("PRAGMA query_only=ON")
        b.on_admin(self.c,{"from":{"id":7},"chat":{"id":8}},"/rass")
        self.send.assert_not_called()
        b.on_admin(self.c,{"from":{"id":7},"chat":{"id":7}},"/rass")
        msg = self.send.call_args.args[1]
        ElementTree.fromstring("<root>"+msg+"</root>")
        self.assertIn("Пауза · Вне канала",msg)
        self.assertIn("ставка ниже",msg)
        self.member.assert_not_called()

    def test_long_report_and_escaping(self):
        for uid in range(2,62):
            query = json.dumps(dict(self.q,place="А & Б <город>"))
            self.c.execute("INSERT INTO subs(user_id,query,created) VALUES(?,?,?)",(uid,query,self.now))
        ma.report(b,self.c,1)
        self.assertGreater(self.send.call_count,1)
        ids = []
        for call in self.send.call_args_list:
            text = call.args[1]
            self.assertLess(len(text.encode("utf-16-le")),8192)
            doc = ElementTree.fromstring("<root>"+text+"</root>")
            ids.extend(int(e.text) for e in doc.findall("code"))
        self.assertEqual(ids,list(range(1,62)))

    def test_paused_correction(self):
        self.post()
        self.c.execute("UPDATE subs SET paused_at=1")
        b.correct_vacancy(self.c,10,sal_min=6000)
        self.send.assert_not_called()
        self.assertEqual(self.c.execute("SELECT count(*) FROM sub_queue").fetchone()[0],1)

    def test_notice_counts(self):
        for n,noun in [(2,"похожие вакансии"),(5,"похожих вакансий"),(11,"похожих вакансий"),(21,"похожая вакансия")]:
            self.c.execute("DELETE FROM mail_delivery")
            with patch.object(b.PB,"match",return_value=([],[None]*n)):
                self.check()
            self.assertIn(f"Есть {n} {noun}.",self.send.call_args.args[1])

    def test_explicit_and_unknown_experience(self):
        for raw in ("Опыт: не требуется","Опыт работы — не обязателен","Можно без опыта"):
            self.assertEqual(b.PB.parse_experience(raw),(1,0))
        for raw in ("Не рассматриваем кандидатов без опыта","Кандидатов без опыта работы не рассматриваем",
                    "Без опыта — не берем","Без опыта не рассматриваются"):
            self.assertEqual(b.PB.parse_experience(raw),(0,None))
        for raw in ("Обучение на месте","Опыт от года не обязателен","Опыт приветствуется","Официант, Москва"):
            self.assertEqual(b.PB.parse_experience(raw),(None,None))
        self.assertEqual(b.PB.parse_experience("Опыт: от 6 месяцев"),(0,6))

    def test_block_during_delivery_and_recovery(self):
        self.post(pay=5000)
        self.send.side_effect = b.TgBlocked("bot was blocked by the user")
        b.notify_subscribers(self.c,10)
        self.assertTrue(b.pending_blocked(self.c,1))
        self.assertEqual(self.c.execute("SELECT active FROM subs").fetchone()[0],1)
        self.assertEqual(b.send_digest(self.c,1),0)
        self.send.assert_called_once()
        self.send.reset_mock(side_effect=True)
        b.handle(self.c,{"my_chat_member":{"chat":{"type":"private","id":1},
                                           "new_chat_member":{"status":"member"}}})
        self.assertFalse(b.pending_blocked(self.c,1))
        self.member.return_value = False
        with patch.object(b,"_next_membership",0):
            b.membership_tick(self.c)
        self.send.assert_not_called()
        self.member.return_value = True
        with patch.object(b,"msk_now",return_value=time.gmtime(23*3600)),patch.object(b,"_next_membership",0):
            b.membership_tick(self.c)
        self.send.assert_not_called()
        with patch.object(b,"_next_membership",0):
            b.membership_tick(self.c)
        self.assertTrue(b.DL.seen(self.c,"vac",1,10))
        self.assertIsNone(self.c.execute("SELECT paused_at FROM subs").fetchone()[0])
        b.notify_subscribers(self.c,10)
        self.send.assert_called_once()

    def test_digest_block_and_optout(self):
        self.post(pay=5000)
        self.c.execute("INSERT INTO sub_queue VALUES(1,10,1)")
        self.send.side_effect = b.TgBlocked("bot was blocked by the user")
        self.assertEqual(b.send_digest(self.c,1),0)
        self.assertTrue(b.pending_blocked(self.c,1))
        self.c.execute("UPDATE subs SET active=0")
        b.set_pending_blocked(self.c,1,False)
        b.complete_pending(self.c,1)
        self.send.assert_called_once()
        self.assertEqual(self.c.execute("SELECT active FROM subs").fetchone()[0],0)

    def test_expiry(self):
        self.post(pay=5000,age=ma.WEEK+60)
        self.c.execute("INSERT INTO sub_queue VALUES(1,10,1)")
        b.set_pending_blocked(self.c,1,True)
        ma.tick(b,self.c,13)
        self.assertFalse(self.c.execute("SELECT 1 FROM sub_queue").fetchone())
        self.send.assert_not_called()

    def test_detail_dates_and_status(self):
        self.post(pay=5000)
        self.c.execute("PRAGMA query_only=ON")
        def detail():
            b.on_admin(self.c,{"from":{"id":7},"chat":{"id":7}},"/rass 1")
            msg = self.send.call_args.args[1]
            ElementTree.fromstring("<root>"+msg+"</root>")
            return msg
        self.assertIn("с момента запроса · нет записи",detail())
        self.c.execute("PRAGMA query_only=OFF")
        b.event(self.c,1,"sub_on")
        self.assertIn("до запроса",detail())
        self.c.execute("INSERT INTO sub_queue VALUES(1,10,1)")
        self.assertIn("в очереди",detail())
        self.c.execute("INSERT INTO mail_delivery VALUES('vac',1,10,'uncertain',1)")
        self.assertIn("исход неизвестен",detail())
        self.c.execute("UPDATE vac SET noexp=NULL")
        self.assertIn("только опыт",detail())
        self.member.assert_not_called()
