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

    def test_included_pay_variants(self):
        for clause in ("ЗП складывается из:", "Доход состоит из", "В сумму входят", "Зарплата включает"):
            for tail in ("", " + 8% от выручки + чай + KPI", " (8% от выручки + чай + KPI)"):
                with self.subTest(clause=clause, tail=tail):
                    src = f"Бариста\nСмена 4.500–5.500 ₽ ({clause} 8% от выручки + чай + KPI)"
                    role = dict(title="Бариста", pay="4 500–5 500 ₽" + tail)
                    text = p.assemble(dict(src=src,tags=[]),dict(positions=[role]))["text"]
                    self.assertIn("В сумму входят 8% от выручки, чаевые и KPI", text)
                    self.assertEqual(text.count("8%"), 1)
                    self.assertIn("4 500–5 500 ₽ за смену", text)
                    self.assertNotIn("что входит в доход", omissions(src, text))

    def test_no_invented_components(self):
        for line in ("+ 8% от продаж", "8% сверх ставки", "без учёта 8%", "не включает 8%", "условия обсуждаются"):
            src = "Повар\nСмена 5 000 ₽ " + line
            text = p.assemble(dict(src=src,tags=[]),dict(positions=[dict(title="Повар",pay="5 000 ₽ за смену")]))["text"]
            self.assertNotIn("В сумму входят", text)

    def test_conflicting_pay_is_flagged(self):
        src = "Повар\nСмена 5 000 ₽ (доход состоит из 7% от кассы + чай)"
        for pay in ("6 000 ₽", "5 000 ₽ + 9% от кассы", "5 000 ₽ в месяц"):
            text = p.assemble(dict(src=src,tags=[]),dict(positions=[dict(title="Повар",pay=pay)]))["text"]
            self.assertNotIn("В сумму входят", text)
            self.assertIn("что входит в доход", omissions(src, text))

    def test_long_roles_and_source_recovery(self):
        src = """Бармен
Смена 4.500-5.500 ставка (зависит от опыта) + чай + KPI
Создание сезонного меню и редактирование основного
Умение готовить настойки и кордиалы
Бариста
Смена 6.000-7.000 (ЗП складывается из: 5% от ТО бара + чай + KPI)
Выплаты два раза в месяц без задержек
Графики гибкие — подберём удобный вариант"""
        roles = [dict(title="Бармен",pay="4 500–5 500 ₽ + чай + KPI",
                      details=["опыт от 2 лет","аккуратность","знание айко","работа с гостями","учёт","инвентаризация"]),
                 dict(title="Бариста",pay="6 000–7 000 ₽",details=["владение IIKO","опыт от 3 лет"])]
        text = p.assemble(dict(src=src,tags=[]),dict(positions=roles,perks=["выплаты два раза в месяц"]))["text"]
        self.assertIn("за смену (зависит от опыта)", text)
        first, second = text.split("<b>Бариста</b>")
        self.assertIn("сезонного", first)
        self.assertIn("кордиалы", first)
        self.assertNotIn("5%", first)
        self.assertIn("В сумму входят 5% от оборота бара", second)
        self.assertIn("без задержек", second)
        self.assertIn("гибкий график", second.lower())
        self.assertIn("iiko", first)
        self.assertIn("iiko", second)
        self.assertLessEqual(p.plain_len(text), 1024)

    def test_no_false_promise(self):
        src = "Не гарантируем выплаты 2 раза в месяц без задержек"
        text = p.assemble(dict(src=src,tags=[]),dict(positions=[dict(title="Официант")],
                          perks=["выплаты 2 раза в месяц"]))["text"]
        self.assertNotIn("без задержек", text)

    def test_expanded_caption_budget_and_footer(self):
        for size in (5, 15, 30, 52, 74):
            with self.subTest(size=size):
                roles = [dict(title=name, pay=rate, schedule="2/2", details=[
                    "Опыт от 2 лет", "Владение IIKO", "Работа с гостями", "Подача блюд",
                    "Знание кассы", "Проверка зала", "Участие в обучении",
                    "Учет расходников " + "а" * size, "Обязанность " + "я" * size])
                    for name, rate in [("Бариста", "3 500 ₽ за смену"), ("Официант", "4 500 ₽ за смену")]]
                g = dict(positions=roles, place="Москва, ул. Садовая, 12")
                text = p.assemble(dict(src="Бариста и официант",tags=[]), g)["text"]
                for value in ("3 500 ₽", "4 500 ₽", "2/2", "Садовая, 12", "iiko"):
                    self.assertIn(value, text)
                self.assertEqual(text.count("Оставить анкету"), 1)
                self.assertEqual(text.count("Разместить вакансию"), 1)
                self.assertLessEqual(p.plain_len(text), 1000)

    def test_duplicate_headings_do_not_assign_percentage(self):
        src = "Повар\nСмена 5 000 ₽ (доход состоит из 7% от кассы + чай)\nПовар\nСмена 5 000 ₽"
        text = p.assemble(dict(src=src,tags=[]),dict(positions=[dict(title="Повар",pay="5 000 ₽")]))["text"]
        self.assertNotIn("В сумму входят", text)
        self.assertIn("что входит в доход", omissions(src, text))
