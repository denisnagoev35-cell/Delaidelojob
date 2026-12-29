import datetime as dt
import re
import unittest
from unittest.mock import patch

import bot
import podbor as pb
import posting as editor
import publication_rates as rates
import reposts


STAMP = int(dt.datetime(2026, 12, 15, tzinfo=pb.MSK).timestamp())


class StaffAndShiftTests(unittest.TestCase):
    def setUp(self):
        binding = patch.object(editor, "B", bot)
        binding.start()
        self.addCleanup(binding.stop)

    def test_staff_titles_and_pay(self):
        for title, pay, low, high, unit in [
            ("Сотрудник клининга (белая посуда, котлы)", "350 ₽ в час", 350, 350, "hour"),
            ("Хозяюшка (уборщица)", "4 000 ₽ в день", 4000, 4000, "shift"),
            ("Горничная", "4 500 - 5 000 ₽ за смену", 4500, 5000, "shift"),
            ("Мойщица-уборщица", "4 500 ₽ за смену", 4500, 4500, "shift"),
            ("Мойщик кальянов", "3 000 ₽ за смену", 3000, 3000, "shift"),
            ("Уборщица кухни ресторана", "4 000 ₽ за смену", 4000, 4000, "shift"),
        ]:
            with self.subTest(title=title):
                self.assertEqual(editor.title_tags(title), ["#хозперсонал"])
                text = editor.render_fit(dict(positions=[dict(title=title, pay=pay)]), [], [])
                self.assertIn("🧹", text)
                text = re.sub(r"<[^>]+>", "", text)  # Telegram delivers plain text plus entities.
                for grouped in (False, True):
                    offer, = pb.structured_offers(text, salary_groups=grouped)
                    self.assertEqual((offer["prof"], offer["sal_min"], offer["sal_max"], offer["unit"]),
                                     ("staff", low, high, unit))

    def test_saved_staff_rates(self):
        db = bot.db_connect(":memory:")
        self.addCleanup(db.close)
        for mid, heading, expected in [
            (1, "Сотрудник клининга — 350 ₽ в час", [(350, "hour")]),
            (2, "Хозяюшка — 4 000 ₽ в день", [(4000, "shift")]),
            (3, "Горничная — 4 500 - 5 000 ₽ за смену", [(4500, "shift")]),
            (4, "Хозяюшка — 4 000 ₽ за смену\n⏰ Подмена, 17 и 18 декабря", []),
        ]:
            text = "#хозперсонал\n🧹 " + heading
            fields, by = pb.parse_post(text, bot.post_tags(text), bot.PROF_TAGS, use_gpt=False)
            bot.save_post(db, dict(message_id=mid, date=STAMP, text=text))
            pb.store(db, mid, STAMP, text, fields, by)
            rows = rates.fixed_rates([reposts.stored(db, mid)], "staff")
            self.assertEqual([(r["sal_min"], r["unit"]) for r in rows], expected)

    def test_adjacent_roles_are_separate(self):
        text = "Повар — 5500 ₽ за смену\nУборщица кухни — 3500 ₽ за смену\n📍 Москва"
        self.assertEqual([(o["prof"], o["sal_min"]) for o in pb.structured_offers(text)],
                         [("cook", 5500), ("staff", 3500)])
        self.assertEqual(pb.heading_roles("Бариста в кофейне — 4000 ₽"), ["barista"])
        self.assertFalse(pb.heading_roles("Уборка помещения — 2 часа"))

    def test_no_date_from_hours(self):
        for hours in ("С 14:00 до 00:00", "10.00–12.00", "с 10.00 до 12.05",
                      "09:05–22:10", "18.00-03.00", "с 10:00 до 12.05", "2/2 по 12 часов"):
            with self.subTest(hours=hours):
                text = "Бариста — 5000 ₽ за смену\n⏰ " + hours
                self.assertFalse(editor.keep_date({}, text).get("highlight"))
                self.assertFalse(editor.keep_date({}, "Подработка\n"+text).get("highlight"))
                self.assertEqual(rates.shift_label(text, STAMP, STAMP), "")
                self.assertFalse(pb.shift_dates("Подмена\n"+text, STAMP))
                self.assertFalse(pb.offer_expired(dict(text=text, date=STAMP), STAMP+86400))

    def test_explicit_dates(self):
        for src, label in [
            ("Повар с 14-19.12\n#ищу_подмену", "14–19.12"),
            ("Бариста на замену завтра 26 декабря", "26 декабря"),
            ("Подмена 28.12, 30.12, 31.12\n2.01.27 - с 11:30 до 23:30", "28.12, 30.12, 31.12, 2.01"),
        ]:
            self.assertIn(label, editor.keep_date({}, src)["highlight"][0])
        self.assertFalse(editor.keep_date({}, "Также рассмотрим кандидатов на замену").get("highlight"))

    def test_calendar(self):
        for text, expected in [
            ("⏰ Подмена, 17 и 18 декабря, 10:00–22:00", [17, 18]),
            ("⭐ Разовая смена · 24–26 декабря", [24, 25, 26]),
            ("⭐ Разовая смена · 14–19.12", list(range(14, 20))),
            ("⭐ Разовая смена · 27–31.12\n⏰ 27.12, 30.12 и 31.12", [27, 30, 31]),
        ]:
            self.assertEqual(sorted(pb.shift_dates(text, STAMP)),
                             [dt.date(2026, 12, day) for day in expected])
            self.assertFalse(list(rates.fixed_rates([dict(text=text)], "staff")))
