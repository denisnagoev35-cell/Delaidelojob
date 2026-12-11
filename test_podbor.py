import json
import time
import unittest
from unittest.mock import patch

import bot
import podbor as PB


class SearchTest(unittest.TestCase):
    def setUp(self):
        self.db = bot.db_connect(":memory:")
        bot.IV.init(bot)
        self.now = int(time.time())
        self.db.execute("INSERT INTO users(id, source, first_seen, last_seen) VALUES(1,'ad',?,?)", (self.now, self.now))
        self.q = {"prof":"bar", "place":"msk", "exp":"none", "salary":5000, "schedule":"shift"}

    def tearDown(self):
        self.db.close()

    def vacancy(self, mid, body, *, lo=5000, hi=None, unit="shift", bonus=0, exp=1,
                schedule="2/2", prof="bar", city="Москва", kind="vacancy", closed=0):
        self.db.execute("INSERT INTO posts(message_id,date,text,tags,closed) VALUES(?,?,?,?,?)",
                        (mid,self.now,body,"",closed))
        PB.store(self.db,mid,self.now,body,{"prof":prof,"profs":[prof],"city":city,"cities":[city],
                    "metro":"Пушкинская","sal_min":lo,"sal_max":hi,"unit":unit,
                    "bonus":bonus,"noexp":exp,"schedule":schedule,"title":"Бармен","kind":kind}, "rules")
        return self.db.execute("SELECT v.*,p.text FROM vac v JOIN posts p USING(message_id) WHERE message_id=?",(mid,)).fetchone()

    def test_salary_guaranteed_vs_possible(self):
        self.assertEqual(PB.compare(self.vacancy(1,"1"),self.q),[])
        self.assertIn("с доплатами может подойти",PB.compare(self.vacancy(2,"2",lo=3000,bonus=1),self.q)[0])
        self.assertIn("минимальная ставка ниже",PB.compare(self.vacancy(3,"3",lo=4000,hi=7000),self.q)[0])
        self.assertIn("минимальная ставка не указана",PB.compare(self.vacancy(4,"4",lo=None,hi=7000),self.q))
        self.assertIn("ставка не указана",PB.compare(self.vacancy(5,"5",lo=None,hi=None),self.q))
        self.assertEqual(PB.compare(self.vacancy(6,"6",lo=500,unit="hour"),self.q),[])
        self.assertEqual(PB.compare(self.vacancy(7,"7",lo=75000,unit="month"),self.q),[])

    def test_unknown_conditions_and_known_mismatch(self):
        r=self.vacancy(1,"1",exp=None,schedule=None)
        self.assertIn("требования к опыту нужно уточнить",PB.compare(r,self.q))
        self.assertIn("график нужно уточнить",PB.compare(r,self.q))
        self.assertIn("требования к опыту нужно уточнить",PB.compare(r,dict(self.q,exp="1to3")))
        self.assertEqual(PB.compare(r,dict(self.q,exp=None,schedule="any")),[])
        r=self.vacancy(2,"2",exp=0,schedule="5/2")
        self.assertEqual(PB.compare(r,self.q),["нужен опыт","график 5/2"])

    def test_distinct_employers_not_deduplicated(self):
        self.vacancy(1,"Бармен в кафе Альфа, Москва, улица Тверская 7. 5000 ₽ за смену. @alpha")
        self.vacancy(2,"Бармен в кафе Бета, Москва, улица Тверская 9. 5000 ₽ за смену. @beta")
        self.vacancy(3,"БАРМЕН в кафе Альфа, Москва, улица Тверская 7. 5000 ₽ за смену. @alpha!")
        exact,near=PB.match(self.db,self.q)
        self.assertEqual({r["message_id"] for r,_ in exact},{2,3})
        self.assertEqual(near,[])

    def test_search_keeps_uncertain_as_near(self):
        self.vacancy(1,"Бармен, 5000 ₽")
        self.vacancy(2,"Бармен, 3000 ₽ плюс чаевые", lo=3000, bonus=1)
        self.vacancy(3,"Бармен, 6000 ₽ график неизвестен", lo=6000, schedule=None)
        self.vacancy(4,"Бармен, 5000 ₽ в закрытой вакансии",closed=1)
        self.assertEqual([r["message_id"] for r,_ in PB.match(self.db,self.q)[0]],[1])
        self.assertEqual({r["message_id"] for r,_ in PB.match(self.db,self.q)[1]},{2,3})
        text=bot.pb_result(self.db,self.q)
        self.assertIn("условия отличаются или требуют уточнения",text)
        self.assertIn("график нужно уточнить",text)

    MULTI_POST = ("#хостес #официант\n"
                  "🔔 Хостес в бар «Руки вверх» — 4 500 +% с депозитов\n"
                  "📍 м. Отрадное\n"
                  "🍽 Официант в бар «Моряк и Чайка» — 3 500 +% от выручки, чаевые 100%\n"
                  "📍 м. Чистые пруды\n"
                  "⭐ Оформление по ТК РФ · вкусное питание\n\n"
                  "Хостес · ⏰ Смены в пятницу и субботу, праздничные дни с 17:00 до 06:00\n"
                  "• Работа хостес\n\n"
                  "Официант · без опыта, график 2/2")

    def store_multi(self):
        body=self.MULTI_POST
        self.db.execute("INSERT INTO posts(message_id,date,text,tags,closed) VALUES(1,?,?,?,0)",(self.now,body,"#хостес #официант"))
        # Recreate the stored record shown in the user's screenshot, without a recognized rate.
        PB.store(self.db,1,self.now,body,{"prof":"hostess","profs":["hostess","waiter"],"cities":["Москва"],"metro":"Отрадное",
                    "sal_min":None,"sal_max":None,"unit":None,"noexp":None,"schedule":None,"title":"Руки вверх","kind":"vacancy"}, "rules")

    def test_rate_and_metro_from_screenshot_are_role_specific(self):
        self.store_multi()
        hq=dict(self.q,prof="hostess")
        wq=dict(self.q,prof="waiter")
        h=PB.match(self.db,hq)[1][0][0]
        w=PB.match(self.db,wq)[1][0][0]
        self.assertEqual((h["sal_min"],h["sal_max"],h["unit"],h["metro"]),(4500,4500,"shift","Отрадное"))
        self.assertEqual((w["sal_min"],w["sal_max"],w["unit"],w["metro"]),(3500,3500,"shift","Чистые пруды"))
        self.assertIn("Руки вверх",h["title"])
        self.assertIn("Моряк и Чайка",w["title"])
        self.assertIsNone(h["noexp"])
        self.assertEqual(w["noexp"],1)
        self.assertEqual(w["schedule"],"2/2")
        self.assertEqual(PB.salary_str(h),"4 500 ₽/смена + %")
        self.assertEqual(PB.salary_str(w),"3 500 ₽/смена + % и чаевые")
        self.assertIn("4 500",bot.pb_result(self.db,hq))
        self.assertNotIn("ставка не указана",bot.pb_result(self.db,hq))
        card=bot.vac_card(self.db,1)
        self.assertIn("4 500 ₽/смена",card)
        self.assertIn("3 500 ₽/смена",card)

    def test_old_stored_post_is_fixed_for_mailing_too(self):
        self.store_multi()
        self.q=dict(self.q,prof="waiter",salary=3000)
        self.prepare_queue([1])
        with patch.object(bot,"send") as send:
            self.assertEqual(bot.send_digest(self.db,1,force=True),1)
            self.assertIn("3 500 ₽/смена",send.call_args.args[1])
            self.assertIn("Чистые пруды",send.call_args.args[1])
            self.assertNotIn("4 500",send.call_args.args[1])
        with patch.object(bot,"podbor_allowed",return_value=True),patch.object(bot,"deliver") as deliver:
            bot.notify_subscribers(self.db,1)
            self.assertEqual(deliver.call_args.args[2]["sal_min"],3500)

    def test_single_role_heading_recovers_bare_amount_without_override_manual(self):
        body="🍸 Бармен в баре — 4 500 +% с выручки\n📍 м. Пушкинская"
        rules=PB.parse_rules(body,["#бармен"],bot.PROF_TAGS)
        self.assertEqual(rules["sal_min"],4500)
        raw=self.vacancy(1,body,lo=None)
        offer=PB.for_query(raw,self.q)
        self.assertEqual(offer["sal_min"],4500)
        PB.set_field(self.db,1,manual=True,sal_min=6000,sal_max=6000,unit="shift")
        raw=self.db.execute("SELECT v.*,p.text FROM vac v JOIN posts p USING(message_id) WHERE message_id=1").fetchone()
        self.assertEqual(PB.for_query(raw,self.q)["sal_min"],6000)

    def test_no_salary_in_address_or_percentage(self):
        self.assertFalse(PB.structured_offers("Бармен — 20:00–05:00\nМосква"))
        self.assertFalse(PB.structured_offers("Бармен — 200% чай"))
        self.assertFalse(PB.structured_offers("Ищем бармена, 4500 без валюты"))
        self.assertFalse(PB.structured_offers("Бармен и официант — 4 500 ₽"))

    def prepare_queue(self, ids):
        self.db.execute("INSERT INTO subs(user_id,query,active,created) VALUES(1,?,1,?)",(json.dumps(self.q),self.now))
        self.db.executemany("INSERT INTO sub_queue VALUES(1,?,?)",[(i,self.now) for i in ids])
        self.db.commit()

    def test_digest_rechecks_new_query_and_current_posts(self):
        self.vacancy(1,"Подходит, бармен 6000 ₽",lo=6000)
        self.vacancy(2,"Старая ставка, бармен 4000 ₽",lo=4000)
        self.vacancy(3,"Старая профессия, повар 6000 ₽",lo=6000,prof="cook")
        self.vacancy(4,"Закрытая вакансия бармена",closed=1)
        self.vacancy(5,"Это дайджест",kind="digest")
        self.vacancy(6,"Не указан график",schedule=None)
        self.vacancy(7,"Подходит, бармен 6000 ₽!",lo=6000)
        self.prepare_queue(range(1,8))
        with patch.object(bot,"send") as send, patch.object(bot,"vac_line",side_effect=lambda r: f"VAC-{r['message_id']}"):
            self.assertEqual(bot.send_digest(self.db,1,force=True),1)
            text=send.call_args.args[1]
            self.assertIn("VAC-7",text)
            for i in range(1,7):
                self.assertNotIn(f"VAC-{i}",text)
        self.assertFalse(self.db.execute("SELECT * FROM sub_queue").fetchall())

    def test_digest_failed_send_does_not_discard_queue(self):
        self.vacancy(1,"Подходит, бармен 5000 ₽")
        self.prepare_queue([1])
        with patch.object(bot,"send",side_effect=bot.TgError("timeout")):
            with self.assertRaises(bot.TgError):
                bot.send_digest(self.db,1,force=True)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM sub_queue").fetchone()[0],1)

    def test_digest_drops_incompatible_queue_without_sending(self):
        self.vacancy(1,"Старая ставка 3000 ₽",lo=3000)
        self.prepare_queue([1])
        with patch.object(bot,"send") as send:
            self.assertEqual(bot.send_digest(self.db,1,force=True),0)
            self.assertFalse(send.called)
        self.assertFalse(self.db.execute("SELECT * FROM sub_queue").fetchall())

    def test_instant_mailing_only_exact(self):
        self.vacancy(1,"Точная ставка 5000 ₽")
        self.vacancy(2,"Минимум 3000 ₽, плюс процент",lo=3000,bonus=1)
        self.vacancy(3,"График не указан",schedule=None)
        self.prepare_queue([])
        with patch.object(bot,"podbor_allowed",return_value=True), patch.object(bot,"deliver") as deliver:
            for i in (1,2,3):
                bot.notify_subscribers(self.db,i)
            self.assertEqual(deliver.call_count,1)
            self.assertEqual(deliver.call_args.args[2]["message_id"],1)


if __name__ == "__main__":
    unittest.main()
