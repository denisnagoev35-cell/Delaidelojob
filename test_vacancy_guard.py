import datetime as dt
import html
import re
import unittest
from unittest.mock import patch

import bot
import podbor as pb
import posting as editor
import publication_rates as rates
import vacancy_guard as guard
import zp


NOW = int(dt.datetime(2026, 12, 31, tzinfo=pb.MSK).timestamp())


class VacancyGuardTests(unittest.TestCase):
    def setUp(self):
        for module in (editor, zp):
            binding = patch.object(module, "B", bot)
            binding.start()
            self.addCleanup(binding.stop)

    def assemble(self, src, roles, **kwargs):
        fields = dict(positions=roles, **kwargs)
        d = editor.assemble(dict(src=src, tags=[]), fields)
        self.assertLessEqual(editor.plain_len(d["text"]), editor.CAPTION_MAX)
        return html.unescape(re.sub("<[^>]+>", "", d["text"]))

    def test_missing_schedule_is_not_an_offer_without_requirements(self):
        out = self.assemble("Требуется КМ\nДата: 30.12.2026\n#ищу_подмену\nВыплата сразу после смены",
                            [dict(title="Кальянный мастер", pay="5 500 ₽", schedule="30.12.2026 · null",
                                  requirements=["нет требований"])], perks=["Выплата сразу после смены"])
        self.assertNotRegex(out, "null|Нет требований|⏰")
        self.assertIn("Выплата сразу после смены", out)
        self.assertEqual(out.count("30.12.2026"), 1)

    def test_numbered_brand_and_trial(self):
        src = "Бармен в ресторан «Чайхона #1»\nСмена 4600+выручка+%\nСтажировка 4000\nЗвонить в рабочее время"
        out = self.assemble(src, [dict(title="Бармен", pay="4600 ₽ + выручка %", schedule="5/2",
            details=["выплаты по итогам смены", "средний доход: 4600 ₽ + выручка + %", "стажировка 4000"])],
            venue="Чайхона", contact_note="звонить писать по тел. Екатерина, звонить в рабочее время")
        self.assertIn("Чайхона №1", out)
        self.assertIn("4 600 ₽ за смену + выручка + %", out)
        self.assertEqual(out.count("4 600"), 1)
        self.assertIn("4 000 ₽", out)
        self.assertNotRegex(out, "(?i)по итогам|средний|звонить писать")
        self.assertIn("Екатерина", out)

    def test_period_and_query_expiry(self):
        src = "С 01.01.2027\n01.01.2027 с 14.00 до 23.00\nПодработка на до 24.01.2027г."
        out = self.assemble(src, [dict(title="Бариста", pay="5 000 ₽", details=["работа с кассой"],
            schedule="01.01.2027 с 14:00 до 23:00; остальные дни с 10:00 до 22:00, до 24.01.2027 г.")])
        self.assertNotRegex(out,"Разовая|кассой")
        self.assertIn("Подработка · 01–24.01.2027",out)
        self.assertIn("14:00", out)
        self.assertIn("10:00", out)
        self.assertEqual(len(pb.shift_dates(out,NOW)),24)
        self.assertIsNone(rates.shift_label(out,NOW,NOW+25*86400))
        self.assertIn("подработка", rates.shift_label(out,NOW,NOW))
        self.assertEqual(list(rates.fixed_rates([dict(text=out)], None)), [])

    def test_different_months_and_discrete_dates(self):
        period = guard.work_period("Подработка с 31.12.2026 по 02.01.2027")
        self.assertEqual(len(pb.shift_dates("⭐ Подработка · "+period,NOW)),3)
        self.assertEqual(guard.work_period("Подмена 30.12, 31.12 и 02.01"),"")
        self.assertEqual(guard.work_period("Подработка с 31.02.2027 по 20.03.2027"),"")

    def test_no_inferred_shift_or_change_to_sparse_offer(self):
        out = self.assemble("Кальянщик-помощник официанта\nБарвиха\nс 14:00 до 00:00\n5 тыс за смену + чаевые",
            [dict(title="Кальянный мастер-помощник официанта", pay="5 000 ₽ за смену + чаевые",
                  schedule="с 14:00 до 00:00")], place="Барвиха")
        self.assertNotRegex(out, "Подработка|Разовая смена|Подмена")
        self.assertIn("Барвиха",out)
        self.assertIn("5 000 ₽ за смену + чаевые",out)

    def test_pay_warning_only_in_review(self):
        src = "Ставка за смену 2400 рублей (200 в час), по 10 часов"
        self.assertIn("200 ₽ × 10 ч", guard.warnings(src,"")[0])
        self.assertFalse(guard.warnings(src.replace("10 часов","12 часов"),""))
        self.assertNotIn("не сходятся", self.assemble(src,[dict(title="Официант",pay="2 400 ₽ за смену")]))

    def test_transfer_not_address_and_patent_not_percent(self):
        src = "Повар на горячий цех\nГорки-2, 24\nТК РФ, отпускные, 50% оплата патента, развоз до м.Крылатское после смены"
        out = self.assemble(src, [dict(title="Повар", pay="5 500–5 700 ₽ за смену")],
                            place="Горки-2, 24", perks=["50% оплата патента", "развоз до м. Крылатское после смены"])
        self.assertNotIn("Крылатское", next(s for s in out.splitlines() if s.startswith("📍")))
        self.assertIn("Крылатское", out)
        self.assertIn("Отпускные", out)
        self.assertIsNone(pb.parse_bonus_kind(out))
        self.assertEqual(pb.parse_bonus_kind("50% оплата патента; 5% от продаж"),"pct")
        self.assertEqual(pb.parse_bonus_kind("50% стоимости такси\n10% от продаж"),"pct")
        self.assertEqual(editor.add_metro(dict(place="Москва"), "Развоз до м. Римская\nАдрес: м. Арбатская")["place"], "м. Арбатская")

    def test_two_different_percentage_bases(self):
        src = ("КАЛЬЯННЫЙ МАСТЕР\nОплата: 2000₽ + 7,5% от кальянной кассы + 100₽ за дополнительные кальяны\n"
               "БАРМЕН-ОФИЦИАНТ\nОплата: 3500₽ + 10% от продаж определённых позиций бара и кухни + чаевые")
        out = self.assemble(src, [dict(title="Кальянный мастер",pay="2 000 ₽ + 7,5% + 100 ₽ за дополнительные кальяны"),
                                  dict(title="Бармен-официант",pay="3 500 ₽ + 10% + чаевые")],place="Москва")
        self.assertIn("7,5% от кальянной кассы",out)
        self.assertIn("10% от продаж определённых позиций бара и кухни",out)
        self.assertIn("100 ₽ за дополнительные кальяны",out)
        offers = pb.structured_offers(out)
        self.assertEqual([(o["prof"],o["sal_min"],o["bonus_kind"]) for o in offers],
                         [("kalyan",2000,"pct"),("bar",3500,"pct,tips"),("waiter",3500,"pct,tips")])

    def test_no_extra_tips_or_invented_duties(self):
        out = self.assemble("Выход 6000 сразу после смены + чаевые 1000",
            [dict(title="Бармен", pay="6 000 ₽ + 1 000 ₽ чаевые", schedule="2/2, 3/3",
                  details=["Обязанности и условия этой должности: работа в графике 2/2, 3/3"])],
            perks=["чаевые включены"])
        self.assertNotRegex(out, "(?i)включены|обязанности и условия")
        self.assertIn("1 000 ₽ чаевые",out)

    def test_labels_in_public_export(self):
        db = bot.db_connect(":memory:")
        self.addCleanup(db.close)
        body = ("#администратор\n🛎 Администратор-кассир — 3 000–6 000 ₽ за смену\n📍 Москва\n"
                "📩 @test_contact")
        bot.save_post(db,dict(message_id=502,date=NOW,text=body))
        pb.store(db,502,NOW,body,dict(prof="hostess",city="Москва",sal_min=3000,sal_max=6000,unit="shift"),"rules")
        job, = zp.public_jobs(db,NOW)
        self.assertEqual(job["label"],"admin_cashier")
        self.assertNotIn("test_contact",str(job))
        self.assertIsNone(zp.public_label("hostess","Хостес @test_contact"))
        self.assertIsNone(zp.public_label("cook","Администратор-кассир"))
        self.assertEqual(zp.public_label("staff","Горничная"),"room_attendant")

    def test_locations_preserve_shift_terms(self):
        src = ("Адрес: Фудхолл «Дом Вкуса», Тверской бульвар, 27\n"
               "Адрес: гастромаркет Центральный рынок, Рождественский бульвар, 1\n"
               "График гибкий или постоянный, выплаты 2 раза в месяц")
        out = self.assemble(src, [dict(title="Администратор-кассир", pay="3 000–6 000 ₽ за смену",
                            schedule="1/2, 2/2, 3/2, смена 6–12 часов")],
                            place="Москва, Тверской бульвар, 27; Москва, Рождественский бульвар, 1")
        self.assertIn("Фудхолл «Дом Вкуса», Тверской бульвар, 27",out)
        self.assertIn("Центральный рынок, Рождественский бульвар, 1",out)
        self.assertIn("гибкий или постоянный",out)
        self.assertIn("2 раза в месяц",out)

    def test_income_and_duration(self):
        src = "Оплата 4000 + 10% с кальянов + чаевые (5-6к смена)\n5/2 смена 12-14 часов"
        out = self.assemble(src,[dict(title="Кальянный мастер",schedule="5/2, смена 12–14 часов; 12:00–00:00",
                               pay="4 000 ₽ + 10% с кальянов + чаевые (5–6 000 ₽ смена)")])
        self.assertIn("5 000–6 000 ₽",out)
        self.assertIn("12–14 часов",out)
        self.assertNotIn("12:00",out)

    def test_date_dedup_and_payment_after_shift(self):
        src = "Подмена 01.01-02.01\nОплата после смены (2500 выход + % с чашек)"
        out = self.assemble(src,[dict(title="Кальянный мастер",schedule="01.01–02.01 · 18:00–04:00",
                                      pay="2500 выход + % с чашек")])
        self.assertIn("2 500 ₽ за выход",out)
        self.assertIn("Оплата после смены",out)
        self.assertIn("18:00–04:00",out)
        self.assertEqual(out.count("02.01"),1)

    def test_breakdown_not_extra(self):
        offers = pb.structured_offers("Бармен — 4 000 ₽ + чаевые\nКальянный мастер — 7 500–8 500 ₽\n"
                                     "📍 Москва\nБармен\n• Опыт от года\nКальянный мастер\n"
                                     "💰 В сумму входят 6% от оборота станции, чаевые и KPI")
        self.assertEqual(offers[0]["bonus_kind"],"tips")
        self.assertIsNone(offers[1]["bonus_kind"])

    def test_private_warning_and_payday(self):
        src = "Ставка за смену 2400 рублей (200 в час), по 10 часов\nЗарплата 2 раза в месяц без задержек на карту"
        d=editor.assemble(dict(src=src,tags=[]),dict(positions=[dict(title="Официант",pay="2 400 ₽ за смену",
                         details=["Обязанности официанта", "средний доход от 150 000 ₽ в месяц"])],
                         perks=["Выплаты 2 раза в месяц"]))
        self.assertIn("ставки не сходятся",str(editor.checks(d)))
        self.assertNotIn("ставки не сходятся",d["text"])
        self.assertNotIn("Обязанности официанта",d["text"])
        self.assertIn("без задержек на карту",d["text"])

    def test_two_monthly_ranges_stay_separate(self):
        src = ("БАРМЕН\nДоход: 90 000–120 000 ₽ в месяц\nКАЛЬЯННЫЙ МАСТЕР\nДоход: 120 000–160 000 ₽ в месяц")
        out=self.assemble(src,[dict(title="Бармен",pay="2 000 ₽ за выход"),
                               dict(title="Кальянный мастер",pay="2 000 ₽ за выход")])
        self.assertEqual(out.count("90 000–120 000"),1)
        self.assertEqual(out.count("120 000–160 000"),1)
        self.assertLess(out.index("90 000"),out.index("160 000"))
