import datetime as dt
import json
import time
import unittest
from contextlib import ExitStack
from unittest.mock import patch

import bot as b
import reposts as rp

DAY = 86400
NOW = int(dt.datetime(2026,12,26,20,tzinfo=b.PB.MSK).timestamp())
BODY = "#повар\n👨‍🍳 Повар в кафе «Маяк»\n📍 Москва, Тверская 7\n⏰ 2/2\n💰 5 000 ₽ за смену\n📩 @cafe_one"
BUMP = ("💰 5000 ₽ за смену!\n👨‍🍳 ПОВАР в кафе Маяк\nМосква, Тверская 7\n@cafe_one\n2/2\n"
        "📝 Ищешь работу? Оставь анкету: t.me/delaijobchat")


class Reposts(unittest.TestCase):
    def setUp(self):
        stack=ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch("time.time",return_value=NOW))
        self.db=b.db_connect(":memory:")
        stack.callback(self.db.close)
        for obj,k,v in [(b,"PODBOR_FOR_ALL",True),(b,"ADMIN_IDS",{99}),(b.DG,"B",b),
                        (b.ZP,"B",b),(b.IV,"B",b),(b,"CHANNEL","@example")]:
            stack.enter_context(patch.object(obj,k,v))
        self.send=stack.enter_context(patch.object(b,"send"))
        stack.enter_context(patch.object(b,"member",return_value=True))
        self.q=dict(prof="cook",place="msk",exp="lt1",salary=0,schedule="any")
        self.sub(1)

    def sub(self,uid):
        self.db.execute("INSERT INTO subs(user_id,query,created) VALUES(?,?,?)",
                        (uid,json.dumps(self.q),NOW-40*DAY))
        self.db.commit()

    def post(self,mid,body=BODY,age=DAY,**kw):
        ts=NOW-age
        self.db.execute("INSERT INTO posts(message_id,date,text,tags) VALUES(?,?,?,?)",(mid,ts,body,"#повар"))
        fields=dict(profs=["cook"],cities=["Москва"],schedule="2/2",sal_min=5000,unit="shift",noexp=1)
        fields.update(kw)
        b.PB.store(self.db,mid,ts,body,fields,"rules")
        return rp.stored(self.db,mid)

    def test_site_feed(self):
        self.post(1, age=16*DAY)
        self.post(2)
        self.post(3, age=100)
        feed = b.ZP.export_data(self.db)
        self.assertEqual(feed["jobs"], [dict(id=3,date=NOW-100,prof="cook",
                                             cities=["Москва"],pay="от 5 000 ₽/смена")])
        self.db.execute("UPDATE posts SET closed=1 WHERE message_id=3")
        self.assertEqual(b.ZP.public_jobs(self.db,NOW), [])

    def test_site_trend(self):
        a = dict(unit="shift", sal_min=5000, sal_max=None, date=10)
        before = dict(a, date=9, sal_min=4000)
        compare = b.ZP.comparison
        n = b.ZP.MIN
        self.assertIsNone(compare([a]*n + [before]*(n-1),10))
        self.assertIsNone(compare([a]*n + [dict(before,unit="month")]*n,10))
        result = compare([a]*n + [before]*n,10)
        self.assertEqual(result["current"]["median"],5000)
        self.assertEqual(result["previous"]["median"],4000)

    def test_vacancy_footer(self):
        p = b.PO
        src = "Ищем повара\nСтавка 5000 ₽ за смену\nГрафик 2/2\nм. Тульская\nОтклик @cafe_one"
        with patch.object(p, "B", b), patch.object(b, "BOT_USERNAME", "example_bot"):
            for g, error in [(None, False), (None, True), (dict(positions=[
                    dict(title="Повар", pay="5000 ₽ за смену", schedule="2/2")]), False)]:
                d = p.assemble(dict(src=src, tags=["#повар"], rewrite_error=error), g)
                text = d["text"]
                self.assertEqual(d["contacts"], ["@cafe_one"])
                self.assertTrue(text.endswith("📩 <b>Отклик:</b> @cafe_one\n\n" + p.vacancy_footer()))
                self.assertIn('href="https://t.me/example_bot?start=anketa"', text)
                self.assertIn('href="https://t.me/delaidelojob?direct"', text)
                self.assertIn("Оставить анкету</a>\n💼 <a ", text)
                self.assertNotIn("delaijobchat", text)
                plain = src + "\n" + p.VACANCY_LABELS
                edited, _ = p.keep_details(text, p.auto_format(plain))
                self.assertTrue(edited.endswith(p.vacancy_footer()))
                self.assertNotIn(p.VACANCY_LABELS, p.clean(plain))

    def test_legacy_and_compact_footer_are_one_vacancy(self):
        old = b.PO.VACANCY_LABELS.replace("\n", " · ")
        self.assertEqual(rp.normalized(BODY + "\n" + old), rp.normalized(BODY + "\n" + b.PO.VACANCY_LABELS))
        self.post(1, BODY + "\n" + b.PO.FOOTER, age=2*DAY)
        self.post(2, BODY + "\n" + b.PO.VACANCY_LABELS)
        self.assertEqual([x[2] for x in rp.history(self.db,NOW)], [2])
        for rows in (b.DG.pick(self.db), b.ZP.rows(self.db, "cook"),
                     b.fresh_vacancies(self.db, "#повар")):
            self.assertEqual([x["message_id"] for x in rows], [2])

    def test_instant_and_new_user(self):
        self.post(1)
        b.notify_subscribers(self.db,1)
        self.sub(2)
        self.post(2,BUMP)
        b.notify_subscribers(self.db,2)
        self.assertEqual([x.args[0] for x in self.send.call_args_list],[1,2])
        self.assertFalse(self.db.execute("SELECT 1 FROM sub_queue").fetchone())
        b.MA.detail(b,self.db,99,1)
        self.assertIn("повтор №1",self.send.call_args.args[1])

    def test_lists_and_stats(self):
        self.post(1,age=3*DAY)
        self.post(2,BUMP)
        self.post(3,BODY.replace("Маяк","Парус"))
        exact,_=b.PB.match(self.db,self.q)
        for rows in (exact and [x[0] for x in exact],b.DG.pick(self.db),b.fresh_vacancies(self.db,"#повар"),
                     b.ZP.rows(self.db,"cook")):
            self.assertEqual([r["message_id"] for r in rows],[3,2])
        self.assertEqual(len(b.RC.snapshot(self.db)["groups"]["cook:msk:shift"]),2)
        b.on_stats(self.db,{"from":{"id":99},"chat":{"id":99},"text":"/stats неделя"})
        self.assertIn("Новые вакансии — 2 · повторные публикации — 1",
                      "".join(x.args[1] for x in self.send.call_args_list))

    def test_distinct_terms(self):
        old=rp.key(self.post(1))
        for i,changes in enumerate([{"sal_min":5500},{"cities":["Химки"]},{"schedule":"5/2"},
                {"profs":["bar"]},{"unit":"hour"},{"body":BODY.replace("7","9")},
                {"body":BODY.replace("@cafe_one","@cafe_two")},{"body":BODY.replace("Маяк","Парус")}],2):
            self.assertNotEqual(old,rp.key(self.post(i,**changes)),changes)
        self.assertEqual(old,rp.key(self.post(99,BUMP)))

    def test_two_weeks_and_boundary(self):
        self.post(1,age=9*DAY)
        self.post(2,BUMP)
        self.assertIn("Повар · 1 → 0",b.WK.report(self.db))
        self.assertEqual(b.ZP.rows(self.db,"cook",days=7),[])
        self.assertEqual(b.ZP.rows(self.db,"cook")[0]["date"],NOW-9*DAY)
        self.assertEqual(len(b.PB.match(self.db,self.q)[0]),1)

    def test_month_without_sliding_extension(self):
        self.post(1,age=30*DAY)
        b.notify_subscribers(self.db,1)
        self.post(2,BUMP,age=1)
        b.notify_subscribers(self.db,2)
        self.send.assert_called_once()
        self.post(3,age=0)
        b.notify_subscribers(self.db,3)
        self.assertEqual(self.send.call_count,2)
        self.assertEqual(len(list(rp.history(self.db,NOW+1))),2)

    def test_queued_upgrade(self):
        with patch.object(b,"msk_now",return_value=time.gmtime(0)):
            for i,text in [(1,BODY),(2,BUMP)]:
                self.post(i,text)
                b.notify_subscribers(self.db,i)
        self.assertEqual([x[0] for x in self.db.execute("SELECT message_id FROM sub_queue")],[2])
        self.assertEqual(b.send_digest(self.db,1),1)
        self.assertIn("/2",self.send.call_args.args[1])
        self.post(3)
        b.notify_subscribers(self.db,3)
        self.send.assert_called_once()

    def test_exp_summary(self):
        self.post(1,noexp=None)
        b.MA.experience_summary(b,self.db,1)
        self.send.assert_called_once()
        self.post(2,BUMP,noexp=None)
        with patch("time.time",return_value=NOW+DAY):
            b.MA.experience_summary(b,self.db,1)
        self.send.assert_called_once()

    def test_prior_receipt_and_restart(self):
        self.post(1)
        self.db.execute("INSERT INTO mail_delivery VALUES('vac',1,1,'uncertain',?)",(NOW,))
        b.DL.recover(self.db)
        self.db.execute("DELETE FROM posts WHERE message_id=1")
        self.post(2,BUMP)
        b.notify_subscribers(self.db,2)
        self.send.assert_not_called()
        self.assertEqual(b.DL.claim(self.db,"vac",1,[2]),[])

    def test_retry_after_rejection(self):
        self.post(1)
        self.send.side_effect=b.TgError("timeout")
        b.notify_subscribers(self.db,1)
        self.send.side_effect=None
        self.post(2,BUMP)
        b.notify_subscribers(self.db,2)
        self.assertEqual(self.send.call_count,2)
        self.assertEqual(b.send_digest(self.db,1),0)

    def test_role_address_swap(self):
        text = "🍽 Официант — 5000 ₽ за смену\n📍 м. Пушкинская\n🍸 Бармен — 4000 ₽ за смену\n📍 м. Белорусская"
        swap = text.replace("Белорусская","TEMP").replace("Пушкинская","Белорусская").replace("TEMP","Пушкинская")
        self.assertNotEqual(rp.key(self.post(1,text)),rp.key(self.post(2,swap)))

    def test_edited_original_and_different_new_offer(self):
        self.post(1)
        b.notify_subscribers(self.db,1)
        self.db.execute("UPDATE vac SET sal_min=6000 WHERE message_id=1")
        self.post(2,BUMP,sal_min=6000)
        b.notify_subscribers(self.db,2)
        self.assertEqual(self.send.call_count,2)

    def test_graduate_queue_and_reserved(self):
        self.db.execute("INSERT INTO grad_queue VALUES(4,1)")
        self.post(1)
        newer=self.post(2,BUMP)
        self.assertTrue(rp.replace_queued(self.db,"grad_queue",4,newer))
        self.assertFalse(self.db.execute("SELECT * FROM grad_queue").fetchone())
        self.assertEqual(b.DL.claim(self.db,"vac",1,[2]),[2])
        b.DL.recover(self.db)
        self.assertTrue(b.DL.seen(self.db,"vac",1,1))
        self.assertFalse(b.DL.seen(self.db,"vac",2,1))
