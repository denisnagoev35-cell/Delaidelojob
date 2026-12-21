from contextlib import ExitStack
import unittest
from unittest.mock import patch
import bot as b
import publication_rates as pr
import datetime as dt

NOW = int(dt.datetime(2026,12,21,15,tzinfo=pr.MSK).timestamp())


class Publications(unittest.TestCase):
    def setUp(self):
        self.db = b.db_connect(":memory:")
        self.addCleanup(self.db.close)
        stack = ExitStack()
        self.addCleanup(stack.close)
        for obj,key,value in [(b.DG,"B",b),(b.ZP,"B",b),(b,"ADMIN_IDS",{99}),
                              (b,"CHANNEL","@example")]:
            stack.enter_context(patch.object(obj,key,value))
        stack.enter_context(patch("time.time",return_value=NOW))

    def put(self,i,text,prof="bar",days=1):
        when = NOW-days*86400
        b.save_post(self.db,dict(message_id=i,date=when,text=text))
        b.PB.store(self.db,i,when,text,dict(prof=prof,city="Москва",sal_min=5000,
                   sal_max=10000,unit="shift",noexp=1,bonus_kind="pct,tips"),"rules")

    def test_digest(self):
        self.put(424,"💨 Кальянный мастер — 10 000 ₽\n💨 ПКМ — 5 000 ₽\n⭐ Разовая смена · 23.12","kalyan")
        self.put(410,"🍸 Бармен — 2 500 ₽ (в пт и сб + 500 ₽)\n💰 4% от кухни и 10% от бара (5 000–10 000 ₽ за смену без чаевых)")
        self.put(414,"💨 Кальянный мастер — 5 000 ₽ + KPI + чай\n💰 В среднем 6 000 ₽ за смену","kalyan")
        self.put(416,"🍸 Бармен — 6 000 ₽ с 16:00 до 24:00\n⭐ Разовая смена · 18 декабря")
        self.put(433,"🛎 Администратор — от 100 000 ₽ в месяц\n💰 % от кассы + ставка","hostess")
        self.put(437,"🍽 Официант — 7 000 ₽ за смену\n⭐ Разовая смена · 22 декабря","waiter")
        self.put(442,"🧹 Уборщица-посудомойщица — 3 960 ₽ за смену 12 ч + 4 290 ₽ за 13 ч\n💰 Чаевые 300–400 ₽","staff")
        text,n = b.DG.build(self.db)
        self.assertEqual(n,6,text)
        for term in ("10 000 ₽ за смену, разовая смена 23.12","разовая смена 22.12",
                     "2 500 ₽ за смену (в пт и сб + 500 ₽) + %","5 000 ₽ за смену + KPI + чаевые",
                     "Администратор</a>","от 100 000 ₽ в месяц (ставка и %)","3 960 ₽ за 12 ч, 4 290 ₽ за 13 ч"):
            self.assertIn(term,text)
        for term in ("/416","без опыта","5 000–10 000","5 000–6 000","Хостес/админ"):
            self.assertNotIn(term,text)
        self.assertEqual([r["sal_min"] for r in b.ZP.rows(self.db,"bar")],[2500])
        self.assertEqual([r["sal_min"] for r in b.ZP.rows(self.db,"kalyan")],[5000])
        self.assertFalse(b.ZP.rows(self.db,"hostess"))
        self.assertFalse(b.ZP.rows(self.db,"staff"))
        self.assertNotIn("чаевые",next(line for line in text.splitlines() if "/410" in line))

    def test_edit_expiry_and_network_error(self):
        self.put(1,"Повар — 5000 ₽","cook")
        b.DG.state_set(self.db,"digest_pin","443")
        b.DG.state_set(self.db,"iv:post:443","digest")
        with patch.object(b,"send"), patch.object(b,"tg",side_effect=b.TgUncertain("timeout")) as tg:
            b.DG.update_pin(self.db,99,["443"])
            with patch("time.time",return_value=NOW+901):
                b.DG.update_pin(self.db,99,["443","обновить"])
            tg.assert_not_called()
            b.DG.update_pin(self.db,99,["443"])
            b.DG.update_pin(self.db,99,["443","обновить"])
            self.assertEqual([c.args[0] for c in tg.call_args_list],["editMessageCaption"])

    def test_calendar(self):
        for date,expect in [("18.12",None),("18 декабря",None),("31.02",None),("",None),
                            ("21–22.12","21.12, 22.12"),("01.01","01.01"),("20.12 и 23.12","23.12")]:
            self.assertEqual(pr.shift_label("Подмена · "+date,NOW,NOW),
                             "разовая смена "+expect if expect else None)
        self.assertEqual(pr.shift_label("оплата 18.12",NOW,NOW),"")

    def test_index_and_frozen_rates(self):
        for i in range(5):
            self.put(i+1,f"Бармен — {3000+i*500} ₽ за смену\nОфициант — {2000+i*500} ₽ за смену")
        self.put(6,"Бармен — 9000 ₽ за смену\n⭐ Разовая смена · 22.12")
        self.put(7,"Бармен — 9000 ₽ за смену",days=31)
        self.put(8,"Бармен — 900 ₽ в час")
        self.put(9,"Бармен — 8 000 ₽\n• Средний доход 8 000 ₽")
        data,n = b.ZP.index_data(self.db)
        self.assertEqual(n,5)
        self.assertEqual({x["prof"] for x in data},{"bar","waiter"})
        snap=b.RC.prepare(self.db,"2026-12")
        self.assertEqual(sorted(r[0] for r in snap["groups"]["waiter:msk:shift"]),[2000,2500,3000,3500,4000])

    def test_override_and_closed(self):
        self.put(1,"Повар — 5 500 ₽ за смену","cook")
        self.db.execute("""UPDATE vac SET manual='{"city":"Химки","sal_min":6500,"sal_max":6500}',
                           city='Химки',sal_min=6500,sal_max=6500""")
        self.assertIn("Химки — 6 500",b.DG.build(self.db)[0])
        self.db.execute("UPDATE posts SET closed=1")
        self.assertEqual(b.DG.build(self.db),(None,0))

    @patch.object(b,"send")
    @patch.object(b,"tg")
    def test_edit_only_previewed_pin(self,tg,send):
        self.put(1,"Бармен — 5000 ₽")
        def command(s):
            b.on_admin(self.db,{"chat":{"id":99},"from":{"id":99}},"/digest "+s)
        for key,val in [("digest_pin","443"),("iv:post:443","digest")]:
            b.DG.state_set(self.db,key,val)
        command("443 обновить")
        command("443")
        command("444 обновить")
        self.put(2,"Повар — 6000 ₽","cook")
        command("443 обновить")
        tg.assert_not_called()
        command("443")
        command("443 обновить")
        command("443 обновить")
        tg.assert_called_once()
        self.assertEqual(tg.call_args.args,("editMessageCaption",))
        self.assertEqual(tg.call_args.kwargs["message_id"],443)
        self.assertIn("ivpost_443",str(tg.call_args.kwargs["reply_markup"]))
        self.assertTrue(all(c.args[0]==99 for c in send.call_args_list))
