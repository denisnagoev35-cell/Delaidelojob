"""Offline regression tests for vacancy formatting. Synthetic examples only."""
import unittest
import bot
import posting as P


class VacancyReview(unittest.TestCase):
    def setUp(self):
        P.init(bot)

    def build(self, src, roles, **extra):
        return P.assemble({"src": src, "tags": []}, dict(positions=roles, **extra))["text"]

    def test_staff(self):
        text = self.build("Строго с документами\nСмены\nⓂ️ ПЕРВАЯ, ул. Цветочная 123\n"
                          "Ⓜ️ ВТОРАЯ, ул. Вторая Цветочная 15 с. 2\nПишите в Telegram или Макс",
                          [dict(title="Уборщица-посудомойка", details=["с документами", "постоянная работа"],
                                pay="3600 ₽ за 10 ч + 4100 ₽ за 12 ч + чаевые 200 ₽")],
                          place="Первая, ул. Цветочная 123; ВТОРАЯ, ул. Вторая Цветочная 15 с. 2",
                          contact_note="писать в Telegram или Максу")
        for s in ["🧹 Уборщица-посудомойщица", "3 600 ₽ за 10 ч или 4 100 ₽ за 12 ч",
                  "👤 Строго с документами", "📌 Постоянная работа", "Telegram или MAX",
                  "📍 м. Первая", "📍 м. Вторая, ул. Вторая Цветочная 15 с. 2"]:
            self.assertIn(s, text)
        self.assertEqual(text.count("документами"), 1)
        self.assertNotIn("за смену за", text)

    def test_no_invented_strictness_or_gender(self):
        text = self.build("Посудомойщик с документами", [dict(title="Посудомойщик", details=["с документами"])])
        self.assertIn("Посудомойщик", text)
        self.assertNotIn("Строго", text)

    def test_messenger(self):
        for note, src in [("писать Максу", "Писать Максу"),
                          ("Макс", "Менеджер Макс"), ("Максим", "Менеджер Максим"),
                          ("Диана", "Пишите Диане\nСсылка на канал в MAX")]:
            self.assertEqual(P._messenger(note, src), note)
        self.assertEqual(P._messenger("резюме в телеграмм или Максу", "в Telegram или Макс"),
                         "резюме в Telegram или MAX")
        self.assertIn("MAX", P.cut_note("для записи через WA, MAX, Ирина"))
        self.assertIn("Макс", P.cut_note("Макс"))

    def test_roles(self):
        src = ("Хостес - 4000\n+ премии от 15.000₽\nОфициант - ставка 3200 ₽\n"
               "+ Чаевые общий доход\nот 6800 Р смена\n+ премии от 12.000₽\n"
               "Раннер - ставка 3100 ₽\n+ Чаевые\n✅ Мы предлагаем:\n"
               "📋 Подберем график 5/2, 2/2\nЗарплата без задержек 2 раза в месяц\n"
               "3Х Бесплатное питание\nПешая доступность от метро\nСеверный бульвар")
        roles = [dict(title="Хостес", pay="4000 ₽ + премии от 15 000 ₽", schedule="2/2, 5/2",
                      details=["премии от 15 000 ₽", "средний доход от 6800 ₽ за смену"]),
                 dict(title="Официант", pay="3200 ₽ + чаевые", schedule="5/2, 2/2",
                      details=["ставка 3200 ₽", "премии от 12 000 ₽"]),
                 dict(title="Раннер", pay="3100 ₽ + чаевые", schedule="5/2, 2/2", details=["чаевые"])]
        text = self.build(src, roles, place="ТЦ, Северный бульвар", perks=["бесплатное питание"])
        for s in ("⏰", "2/2", "5/2", "15 000", "6 800", "12 000", "3 200", "м. Северный бульвар",
                  "Северный", "трёхразовое питание", "2 раза в месяц"):
            self.assertEqual(text.count(s), 1, text)
        self.assertIn("<b>Официант</b>\n💰 Общий доход от 6 800 ₽ за смену, премии от 12 000 ₽", text)
        self.assertNotIn("Доход от 15 000", text)

    def test_distinct_terms(self):
        text = self.build("Повар, бариста", [dict(title="Повар", schedule="2/2", pay="3000 ₽",
                           details=["премии от 3000 ₽ при выполнении плана"]),
                           dict(title="Бариста", schedule="5/2", pay="4000 ₽")])
        self.assertEqual(text.count("⏰"), 2)
        self.assertIn("при выполнении плана", text)

    def test_explicit_total(self):
        text = self.build("2 официанта + 1 бармен ставка 600р/ч - 3000 смена",
                          [dict(title="Официант", pay="6 000 ₽ смена", details=["ставка 600 ₽ в час"])])
        self.assertIn("3 000 ₽ за смену", text)
        self.assertNotIn("6 000 ₽", text)

    def test_not_a_perk(self):
        text = self.build("БАРМЭН\nТакси не предусмотрено", [dict(title="БАРМЭН")],
                          perks=["такси не предусмотрено"])
        self.assertIn("🍸 Бармен", text)
        self.assertIn("🚕 Такси не предусмотрено", text)
        self.assertNotIn("✅ Такси", text)

    def test_optional_training_and_tips(self):
        src = ("#БАРМЕН_ОФИЦИАНТ\nОпыт от полугода\n(возможно обучение, бар)\n"
               "Выход 2000 р + 10% + такси 400 р = от 4000 р\n(без учёта чаевых)\n"
               "Возможна оплата посменно, по договорённости")
        text = self.build(src, [dict(title="Бармен", pay="2000 ₽ + 10% + такси 400 ₽ = от 4000 ₽",
                                     schedule="по договорённости", details=["опыт от полугода"],
                                     requirements=["опыт от полугода"])],
                          perks=["такси 400 р.", "обучение возможно"])
        for word in ("Бармен-официант", "такси", "от 4 000 ₽ без учёта чаевых",
                     "Опыт от полугода. Возможно обучение", "Посменная оплата"):
            self.assertEqual(text.count(word), 1, text)
        self.assertNotIn("✅", text)
        self.assertNotIn("⏰", text)

    def test_shared_limits(self):
        text = self.build("Общие условия и требования:\nЕсли опыта немного, всему научим\n"
                          "Желательно проживание в центре, так как развоз и оплата такси/проезда не предусмотрены",
                          [dict(title=t, requirements=["Опыт не обязателен"]) for t in ("Бармен", "Повар")],
                          perks=["Проживание в центре приветствуется"])
        self.assertNotIn("✅", text)
        self.assertNotIn("не обязателен", text)
        self.assertEqual(text.count("Развоза"), 1)
        self.assertIn("с небольшим опытом", text)

    def test_unpaid_taxi(self):
        text = self.build("Такси не оплачивается", [dict(title="Повар")], perks=["такси не оплачивается"])
        self.assertIn("🚕 Такси не оплачивается", text)
        self.assertNotIn("✅", text)
