import unittest

import bot
import podbor as pb
import posting as p


class AddressCoverage(unittest.TestCase):
    def setUp(self):
        p.init(bot)

    def test_district_is_search_fallback(self):
        for district in ("Клинский район", "Клинский р-н", "в Клинском районе", "Клинский городской округ"):
            text = "📍 Московская область, " + district + "\nТрансфер из Москвы и Твери"
            self.assertEqual(pb.parse_rules(text, {}, {})["cities"], ["Клин"])
        self.assertEqual(pb.find_cities("Клинский район, г. Высоковск"), ["Высоковск"])
        self.assertEqual(pb.find_cities("ул. Клинская, 3"), [])

    def test_street_and_venue(self):
        self.assertEqual(pb._location(["м. Охотный Ряд, ул. Большая Дмитровка 7/5 с.1"])[0], ["Москва"])
        self.assertEqual(pb.find_cities("в Дмитрове"), ["Дмитров"])
        self.assertEqual(pb._location(["м. Белорусская, Депо"])[1], "Белорусская")
        self.assertIn("Депо", pb._location(["м. Депо"])[1])

    def test_two_cities(self):
        src = "Ⓜ️Москва Ст. м Ленинский проспект, Вавилова 3\nⓂ️Г. Видное ст Расторгуево, Ул. Вокзальная 1с1"
        g = dict(positions=[dict(title="Бариста")], place=src.replace("Ⓜ️", "").replace("\n", "; "), _src=src)
        text = p.render_fit(g, [], [])
        self.assertNotIn("м. Москва", text)
        self.assertEqual(pb.parse_rules(text, {}, {})["cities"], ["Москва", "Видное"])
        self.assertIn("1с1", text)

    def test_long_location_and_venue(self):
        place = "ВДНХ, Арбат, Тверская, Страстной бульвар, ЦДМ (м. Кузнецкий Мост), Бауманская, Проспект Мира"
        g = dict(positions=[dict(title="Бариста")], place=place)
        self.assertIn(place, p.render_fit(g, [], []))
        g.update(venue="Пример", place="ул. Лесная, 11, отель «Лес», ресторан «Пример»")
        text = p.render_fit(g, [], [])
        self.assertEqual(text.count("«Пример»"), 1)
        self.assertIn("отель «Лес»", text)

    def test_spare_room(self):
        g = dict(positions=[dict(title="Бариста")])
        text = "📍 Москва"
        self.assertEqual(p._restore_routes(text, g, ["Метро «ЗИЛ»"], 100), "📍 Москва, м. ЗИЛ")
        self.assertEqual(p._restore_routes(text, g, ["Метро «ЗИЛ»"], p.plain_len(text)), text)

    def test_specific_role(self):
        g = dict(positions=[dict(title="Повар"), dict(title="Кассир")])
        text = "📍 Москва\n<b>Кассир</b>\nГрафик"
        result = p._restore_routes(text, g, ["Требуется кассир", "Метро «ЗИЛ»"], 100)
        self.assertIn("<b>Кассир</b>\n🚇 м. ЗИЛ", result)
        self.assertEqual(pb.location_lines(result), ["📍 Москва"])
        lines = ["Бар «Первый» у метро Отрадное :", "Кассир: утро",
                 "Бар «Второй» у метро чистые пруды :", "Повар: вечер"]
        result = p._restore_routes("📍 м. Отрадное", g, lines, 250)
        self.assertIn("Кассир — Бар «Первый» · м. Отрадное", result)
        self.assertIn("Повар — Бар «Второй» · м. Чистые пруды", result)
