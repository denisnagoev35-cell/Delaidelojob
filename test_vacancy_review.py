import unittest
import bot
import posting as p
from vacancy_review import omissions


class Review(unittest.TestCase):
    def setUp(self):
        p.init(bot)

    def test_income_and_experience(self):
        src = """Москва, м. Братиславская, ул. Братиславская, 27, корп. 1.
— 7% от кассы — в основном всегда больше 10 000 ₽ за смену без учёта чаевых
— Гарантированный минимум — 5 000 ₽.
— Компенсация такси обсуждается.
— Опыт работы с кальянами и баром."""
        role = dict(title="Кальянщик", pay="7% от кассы + гарантированный минимум 5 000 ₽",
                    details=["Работа с кальянами и баром"],requirements=["Опыт работы с кальянами и баром"])
        text = p.assemble(dict(src=src,tags=[]),dict(positions=[role],place="м. Братиславская, ул. Братиславская, 27, корп. 1",
                          perks=["компенсация такси обсуждается","питание"]))["text"]
        head = text.split("<blockquote")[0]
        for x in ["Обычно более 10 000 ₽ за смену без учёта чаевых","Гарантированный минимум — 5 000 ₽","Москва, м. Братиславская"]:
            self.assertIn(x,head)
        self.assertIn("👤 Опыт работы",text)
        self.assertEqual(text.count("✅"),1)
        self.assertEqual(text.count("5 000"),1)
        self.assertIn("✅ Компенсация",text)

    def test_dedup(self):
        for a,b in [("Такси в пределах МКАД в ночное время (1 000 ₽)", "Работа в ночное время"),
                    ("Смена от 4000 до 5500 руб. за 10 часов", "5/2, 6/1 по 10 часов"),
                    ("Опыт работы в горячем цеху обязателен","Работа в горячем цеху")]:
            self.assertFalse(p._dup(a,b))
            self.assertTrue(p._dup(a,a))

    def test_calendar(self):
        self.assertEqual(p.shift_dates("На 27.12, 30.12 и 31.12"),"27.12, 30.12, 31.12")
        self.assertEqual(p.shift_dates("На 2, 5 и 6 декабря"),"2, 5, 6 декабря")
        self.assertEqual(p.shift_dates("На 2–5 декабря"),"2–5 декабря")

    def test_private_warnings(self):
        src = "Стажировка 320 ₽ за час. Начало 18:30. Такси"
        self.assertEqual(omissions(src,src),[])
        for term in ("320 ₽","18:30","такси","стажировка"):
            self.assertIn(term,omissions(src,"350 ₽ за час"))

    def test_mandatory_conditions(self):
        src = """Прибытие в офис для выезда строго к 18:30.
Медкнижка или готовность её оформить обязательна.
Стажировка 2 недели, оплачиваемая. Ставка 320 рублей в час."""
        text = p.assemble(dict(src=src,tags=[]),dict(positions=[dict(title="Официант",pay="350 ₽ за час")]))["text"]
        for x in ("18:30","320 рублей","Медкнижка"):
            self.assertIn(x,text)

    def test_choice_from_source_and_complete_addresses(self):
        rows = ["м. Северная — Улица Первая, 10, стр. 2",
                "м. Южная — Улица Вторая, 20",
                "м. Западная — Длинный Бульвар, 35"]
        src = "Набор в Москве\nТри заведения на выбор:\n" + "\n".join(rows)
        for place in ["Москва", "; ".join(rows), "; ".join("Москва, " + x.replace(" — ", ", ") for x in rows)]:
            g = dict(venue="Кафе Тест", place=place, positions=[dict(title="Бармен")])
            text = p.assemble(dict(src=src, tags=[]), g)["text"]
            self.assertIn("Три заведения на выбор:", text)
            self.assertEqual(text.count("Москва"), 1)
            for row in rows:
                self.assertEqual(text.count("📍 " + row), 1)
            self.assertNotIn("…", text)

    def test_different_cities_without_choice(self):
        place = "Москва, ул. Садовая, 10; Видное, ул. Полевая, 20"
        text = p.render(dict(place=place, positions=[dict(title="Повар")]), [], [])
        self.assertIn("Москва, ул. Садовая, 10\n📍 Видное, ул. Полевая, 20", text)
        self.assertNotIn("на выбор", text)

    def test_shift_range_only_for_matching_role(self):
        src = "Бариста\nСмена 3.500-4.500 ставка\nПовар\nСмена 5.000-6.000 ставка"
        g = dict(positions=[dict(title="Бариста", pay="3 500–4 500 ₽ + чай"),
                            dict(title="Повар", pay="5 000–6 500 ₽")])
        text = p.assemble(dict(src=src, tags=[]), g)["text"]
        self.assertIn("3 500–4 500 ₽ за смену + чай", text)
        self.assertNotIn("6 500 ₽ за смену", text)

    def test_percentage_basis_in_each_heading(self):
        roles = [dict(title=title, pay=f"1 800 ₽ за выход + 8% от продаж {basis} кассы + чаевые")
                 for title, basis in [("Бариста", "кофейной"), ("Бармен", "барной")]]
        text = p.render(dict(positions=roles, perks=["чаевые"]), [], [])
        for role in roles:
            self.assertIn(role["title"] + " — " + role["pay"] + "</b>", text)
        self.assertEqual(text.count("чаевые"), 2)
