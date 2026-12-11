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

    def test_search_progress_back_and_resume(self):
        with patch.object(bot,"edit") as edit, patch.object(bot,"send",return_value={"message_id":5}):
            bot.pb_open(self.db,1,1)
            self.assertIn("1/5",edit.call_args.args[2])
            bot.pb_callback(self.db,1,1,5,"pb:p:bar")
            self.assertIn("2/5",edit.call_args.args[2])
            bot.pb_callback(self.db,1,1,5,"pb:w:mo")
            self.assertEqual(bot.pb_get(self.db,1)["wait"],"city")
            bot.pb_open(self.db,1,1)
            self.assertIn("Химки",edit.call_args.args[2])
            bot.pb_callback(self.db,1,1,5,"pb:b:w")
            self.assertNotIn("wait",bot.pb_get(self.db,1))
            bot.pb_callback(self.db,1,1,5,"pb:w:msk")
            self.assertIn("3/5",edit.call_args.args[2])
            bot.pb_callback(self.db,1,1,5,"pb:e:none")
            self.assertIn("4/5",edit.call_args.args[2])
            bot.pb_callback(self.db,1,1,5,"pb:b:e")
            bot.pb_open(self.db,1,1)
            self.assertIn("3/5",edit.call_args.args[2])
            bot.pb_callback(self.db,1,1,5,"pb:e:1to3")
            bot.pb_callback(self.db,1,1,5,"pb:s:5000")
            self.assertIn("5/5",edit.call_args.args[2])
            bot.pb_callback(self.db,1,1,5,"pb:g:shift")
            st=bot.pb_get(self.db,1)
            self.assertTrue(st["done"])
            self.assertEqual(st["exp"],"1to3")
            self.assertNotIn("step",st)
            self.assertIn("Получать новые подходящие вакансии",str(edit.call_args.args[3]))
            self.assertIn("персональную рассылку",edit.call_args.args[2])
            bot.pb_callback(self.db,1,1,5,"pb:c:s")
            bot.pb_callback(self.db,1,1,5,"pb:b:e")
            self.assertEqual(bot.pb_get(self.db,1),st)
            bot.pb_callback(self.db,1,1,5,"pb:new")
            self.assertNotIn("(тест)",edit.call_args.args[2])
            self.assertEqual(bot.pb_get(self.db,1),{"step":"p"})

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
        with patch.object(bot,"podbor_allowed",return_value=True),patch.object(bot,"deliver") as deliver:
            bot.notify_subscribers(self.db,1)
            self.assertEqual(deliver.call_args.args[2]["sal_min"],3500)
        with patch.object(bot,"send") as send:
            self.assertEqual(bot.send_digest(self.db,1,force=True),1)
            self.assertIn("3 500 ₽/смена",send.call_args.args[1])
            self.assertIn("Чистые пруды",send.call_args.args[1])
            self.assertNotIn("4 500",send.call_args.args[1])
        with patch.object(bot,"podbor_allowed",return_value=True),patch.object(bot,"deliver") as deliver:
            bot.notify_subscribers(self.db,1)
            deliver.assert_not_called()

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
        self.assertEqual({x["prof"] for x in PB.structured_offers("Бармен и официант — 4 500 ₽")},{"bar","waiter"})

    def store_post(self, mid, body, profs, *, city=None, lo=None, schedule=None, exp=None, date=None):
        date=self.now if date is None else date
        self.db.execute("INSERT INTO posts(message_id,date,text,tags,closed) VALUES(?,?,?,?,0)",(mid,date,body,""))
        PB.store(self.db,mid,date,body,{"prof":profs[0],"profs":profs,"cities":[city] if city else [],"sal_min":lo,
                    "sal_max":lo,"unit":"shift" if lo else None,"schedule":schedule,"noexp":exp,
                    "title":"Вакансия","kind":"vacancy"},"rules")
        return self.db.execute("SELECT v.*,p.text FROM vac v JOIN posts p USING(message_id) WHERE message_id=?",(mid,)).fetchone()

    def test_common_address_screenshot_for_both_roles(self):
        body=("#бармен #официант\n🍸 Бармен — 4 000 ₽ за смену + 2% с барной кассы\n"
              "🍽 Официант — 2 000 ₽ за смену + 5% с бара + 5% с кухни + чай\n"
              "📍 «Мята лаунж» · г. Москва, ул. Адмирала Лазарева, 2\n⭐ Высокий доход")
        raw=self.store_post(1,body,["bar","waiter"])
        bar=PB.for_query(raw,dict(self.q,prof="bar"))
        waiter=PB.for_query(raw,dict(self.q,prof="waiter"))
        self.assertEqual((bar["sal_min"],waiter["sal_min"]),(4000,2000))
        for offer in (bar,waiter):
            self.assertEqual(PB.row_cities(offer),["Москва"])
            self.assertIn("Адмирала Лазарева",PB.place_str(offer))
            self.assertNotIn("место не указано",PB.compare(offer,dict(self.q,prof=offer["prof"])))
        self.assertNotIn("чаевые",PB.salary_str(bar))
        self.assertIn("чаевые",PB.salary_str(waiter))

    def test_shared_hybrid_roles_and_minimum_experience(self):
        body=("🍸 Бармен-официант — 6 000 ₽ + чай\n📍 «Мята Lounge» · м. Водный стадион, Адмирала Макарова, 6\n"
              "⏰ 2/2\n👤 Опыт от 6 месяцев")
        raw=self.store_post(1,body,["bar","waiter"])
        for prof in ("bar","waiter"):
            q=dict(self.q,prof=prof,exp="lt1")
            r=PB.for_query(raw,q)
            self.assertEqual((r["sal_min"],r["metro"],r["min_exp_months"]),(6000,"Водный стадион",6))
            self.assertIn("нужен опыт от 6 мес.",PB.compare(r,q))
            self.assertEqual(PB.compare(r,dict(q,exp="1to3")),[])

    def test_unknown_role_does_not_break_shared_address(self):
        body=("🍽 Официант — 5 000 ₽ смена\n🍸 Бармен — 5 000 ₽ смена\n💼 Гардеробщик — 2 000 ₽ смена\n"
              "📍 м. Кропоткинская\n⭐ Разовая смена\n"
              "Официант · ⏰ 15:00–20:00\n👤 Без опыта\nБармен · ⏰ 15:00–20:00\n👤 Опыт от 1 года\n"
              "Гардеробщик · ⏰ 15:00–20:00\n👤 Без опыта")
        raw=self.store_post(1,body,["bar","waiter"])
        bar=PB.for_query(raw,dict(self.q,prof="bar"))
        waiter=PB.for_query(raw,dict(self.q,prof="waiter"))
        self.assertEqual(bar["metro"],"Кропоткинская")
        self.assertEqual(waiter["metro"],"Кропоткинская")
        self.assertEqual(bar["min_exp_months"],12)
        self.assertEqual(waiter["noexp"],1)
        self.assertEqual(bar["schedule_options"],["parttime"])

    def test_explicit_multiple_schedules_and_no_experience_forms(self):
        body=("🍽 Официант — 3 000 ₽\n📍 «ULLU» · м. Раменки, Мичуринский проспект 22/1\n"
              "⏰ 3/2, 3/1, 5/2 · 11:00–23:00\n👤 Опыт работы от года")
        raw=self.store_post(1,body,["waiter"])
        q=dict(self.q,prof="waiter",exp="1to3",salary=3000,schedule="52")
        r=PB.for_query(raw,q)
        self.assertEqual(r["schedule_options"],["3/2","3/1","5/2"])
        self.assertEqual(PB.compare(r,q),[])
        self.assertEqual(PB.parse_experience("👤 Опыт работы не обязателен"),(1,0))
        self.assertEqual(PB.parse_experience("👤 Опыт любой"),(1,0))
        self.assertEqual(PB.parse_experience("👤 Опыт работы"),(0,None))
        self.assertEqual(PB.parse_experience("👤 Опыт приветствуется"),(None,None))
        self.assertEqual(PB.parse_experience("Опыт от 3 месяцев"),(0,3))
        self.assertEqual(PB.parse_experience("Без опыта не рассматриваем"),(0,None))
        self.assertFalse(PB.parse_schedule_options("📍 Москва, ул. Ленина, д. 2/2"))

    def test_actual_hourly_ranges_and_metro(self):
        body=("☕ Бариста — 300–450 ₽ за час\n"
              "📍 «Кофе Бюро» · Москва, Парк Горького, Пушкинская набережная, 37\n"
              "⭐ Научим с нуля\n⏰ Сменный график 2/2\n"
              "✅ 450 ₽/час для кандидатов с опытом работы от года")
        raw=self.store_post(1,body,["barista"])
        q=dict(self.q,prof="barista",salary=3000)
        r=PB.for_query(raw,q)
        self.assertEqual((r["sal_min"],r["sal_max"],r["unit"],r["noexp"],r["schedule"]),(300,450,"hour",1,"2/2"))
        self.assertEqual(PB.compare(r,q),[])
        self.assertTrue(PB.compare(r,dict(q,salary=4000)))

    def test_mcd_or_venue_name_alone_does_not_invent_moscow(self):
        raw=self.store_post(1,"👨‍🍳 Повар — 6 000 ₽ за выход\n📍 МЦД Немчиновка, ул. 1-я Запрудная, 13А\n⏰ 6/1\n👤 Опыт обязателен",["cook"],city="Москва")
        q=dict(self.q,prof="cook",exp="1to3",schedule="any")
        r=PB.for_query(raw,q)
        self.assertEqual(PB.row_cities(r),["Немчиновка"])
        self.assertIn("Немчиновка",PB.place_str(r))
        self.assertIn("не Москва",PB.compare(r,q))
        self.assertEqual(PB.compare(r,dict(q,place="Немчиновка")),[])
        raw2=self.store_post(2,"💨 Кальянный мастер — от 160 000 ₽ в месяц + чаевые\n📍 «Cactus J»\n⏰ Сменный график\n👤 Опыт от 2 лет",["kalyan"],city="Москва")
        r2=PB.for_query(raw2,dict(q,prof="kalyan"))
        self.assertFalse(PB.row_cities(r2))
        self.assertEqual(r2["min_exp_months"],24)
        self.assertFalse(PB.structured_offers("🍸 Бармен — 5 000 ₽\n📍 «Москва»")[0]["cities"])

    def test_wrong_tag_does_not_add_a_different_explicit_role(self):
        self.store_post(1,"🍽 Официант — 5 000 ₽ за смену\n📍 Москва\n👤 Без опыта",["bar","waiter"])
        exact,near=PB.match(self.db,self.q)
        self.assertEqual(exact+near,[])

    def test_expired_one_off_not_shown_or_sent(self):
        import datetime
        date=int(datetime.datetime(2026,12,10,10,tzinfo=datetime.timezone.utc).timestamp())
        now=int(datetime.datetime(2026,12,11,10,tzinfo=datetime.timezone.utc).timestamp())
        raw=self.store_post(1,"🍸 Бармен — 6 000 ₽\n📍 Москва\n⭐ Подмена · 10 декабря\n⏰ 8, 9, 10 декабря\n👤 Без опыта",["bar"],date=date)
        self.assertTrue(PB.offer_expired(raw,now))
        self.assertFalse(PB.offer_expired(raw,date))
        with patch.object(PB.time,"time",return_value=now):
            self.assertEqual(PB.match(self.db,self.q),([],[]))
            self.prepare_queue([1])
            with patch.object(bot,"send") as send:
                self.assertEqual(bot.send_digest(self.db,1,force=True),0)
                self.assertFalse(send.called)

    def test_explicit_lower_fix_and_conflicting_rate_units(self):
        body=("🍽 Официант — 3 000 ₽\n📍 м. Раменки\n⏰ 3/2, 3/1, 5/2\n"
              "💰 (ставка 2 000 ₽ + от 2% от личных продаж) + личные чаевые\n👤 Опыт от года")
        raw=self.store_post(1,body,["waiter"])
        q=dict(self.q,prof="waiter",salary=3000,exp="1to3")
        r=PB.for_query(raw,q)
        self.assertEqual(r["sal_min"],2000)
        self.assertIn("с доплатами может подойти",str(PB.compare(r,q)))
        raw2=self.store_post(2,"🍸 Бармен — 5 000 ₽ смена\n📍 м. Кропоткинская\n⏰ 15:00–20:00\n• Ставка 500 ₽ в час\n👤 Без опыта",["bar"])
        r2=PB.for_query(raw2,self.q)
        self.assertIn("условия оплаты нужно уточнить",PB.compare(r2,self.q))

    def test_actual_working_hours_and_monthly_schedule(self):
        raw=self.store_post(1,"☕ Бариста — 400 ₽ за час\n📍 Москва\n⏰ 2/2, 15:00–20:00\n👤 Без опыта",["barista"])
        q=dict(self.q,prof="barista",salary=3000)
        r=PB.for_query(raw,q)
        self.assertEqual(r["shift_hours"],5)
        self.assertIn("ставка ниже",PB.compare(r,q))
        raw=self.store_post(2,"👨‍🍳 Повар — от 100 000 ₽ в месяц\n📍 Москва\n⏰ 5/2\n👤 Без опыта",["cook"])
        q=dict(self.q,prof="cook",salary=5000,schedule="52")
        self.assertIn("ставка ниже",PB.compare(PB.for_query(raw,q),q))

    def test_explicit_role_missing_from_old_tags_is_recovered(self):
        body=("🍸 Бармен — 5 000 ₽ за смену\n🍽 Официант — 5 000 ₽ за смену\n📍 Москва\n"
              "⏰ 2/2\n👤 Без опыта")
        self.store_post(1,body,["waiter"])
        exact,near=PB.match(self.db,self.q)
        self.assertEqual(len(exact),1)
        self.assertEqual(exact[0][0]["prof"],"bar")
        self.assertFalse(near)
        fields,_=PB.parse_post(body,["#официант"],bot.PROF_TAGS,use_gpt=False)
        self.assertEqual(set(fields["profs"]),{"bar","waiter"})

    def test_station_directory_moscow_and_oblast(self):
        import station_places as S
        for name, city in (("Отрадное","Москва"),("Народного Ополчения","Москва"),("МЦК Зорге","Москва"),
                           ("МЦД-1 Немчиновка","Немчиновка"),("МЦД D2 Павшино","Красногорск"),
                           ("D3 Сходня","Химки"),("МЦД-4 Железнодорожная","Балашиха"),
                           ("м. Мякинино","Красногорск"),("м.Отрадное","Москва"),("МЦД Битца","Битца"),
                           ("МЦД Крекшино","Москва"),("МЦД Есенинская","Московская область"),("станция МЦД-1 Немчиновка","Немчиновка")):
            text=name if S.scan(name)[3] else "м. "+name
            with self.subTest(name=name):
                self.assertEqual(PB._location(["📍 "+text])[0],[city])
        self.assertEqual(PB.canon_city("Немчиновка"),"Немчиновка")
        self.assertEqual(PB.canon_city("Нахабино"),"Нахабино")
        self.assertGreater(len(S.DIRECTORY),330)

    def test_boundary_and_unknown_station_are_not_exact(self):
        for name in ("м. Котельники","метро Новокосино","МЦД Пенягино","МЦД Сколково","МЦД Новоподрезково","м. Неизвестная"):
            with self.subTest(name=name):
                self.assertEqual(PB._location(["📍 "+name])[0],[])
        self.assertEqual(PB._location(["📍 г. Котельники, метро Котельники"])[0],["Котельники"])
        self.assertEqual(PB._location(["📍 Москва, м. Котельники"])[0],["Москва"])
        self.assertEqual(PB._location(["📍 м. Таганская, Немчиновка"])[0],[])
        self.assertEqual(PB._location(["📍 м. Ховрино, Химки, ул. Ленина, 1"])[0],["Химки"])

    def test_station_legacy_and_gpt_city_correction(self):
        body="🍸 Бармен — 5 000 ₽ за смену\n📍 МЦД-2 Павшино\n⏰ 2/2\n👤 Без опыта"
        raw=self.store_post(1,body,["bar"],city="Москва",lo=5000,schedule="2/2",exp=1)
        q=dict(self.q,place="Красногорск")
        projected=PB.for_query(raw,q)
        self.assertEqual(PB.compare(projected,q),[])
        self.assertIn("не Москва",PB.compare(projected,self.q))
        with patch.object(PB,"gpt_parse",return_value={"kind":"vacancy","profession":"bar","city":"Москва","metro":"Павшино","salary_min":5000,"salary_unit":"shift"}):
            fields,_=PB.parse_post(body,["#бармен"],bot.PROF_TAGS)
        self.assertEqual(fields["city"],"Красногорск")
        self.assertEqual(PB.from_gpt({"metro":"Немчиновка"},bot.PROF_TAGS)["city"],"Немчиновка")

    def test_moscow_mailing_rejects_suburban_station_even_if_old_city_was_moscow(self):
        body="🍸 Бармен — 5 000 ₽ за смену\n📍 МЦД Павшино\n⏰ 2/2\n👤 Без опыта"
        self.store_post(1,body,["bar"],city="Москва",lo=5000,schedule="2/2",exp=1)
        self.prepare_queue([1])
        with patch.object(bot,"podbor_allowed",return_value=True),patch.object(bot,"deliver") as deliver:
            bot.notify_subscribers(self.db,1)
            self.assertFalse(deliver.called)
        with patch.object(bot,"send") as send:
            self.assertEqual(bot.send_digest(self.db,1,force=True),0)
            self.assertFalse(send.called)
        self.assertEqual(len(PB.match(self.db,dict(self.q,place="Красногорск"))[0]),1)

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
