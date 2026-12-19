import unittest

import bot
import posting as P


class HighlightsTest(unittest.TestCase):
    def setUp(self):
        old = P.B
        P.init(bot)
        self.addCleanup(P.init, old)

    def build(self, src, hints=(), perks=(), positions=None):
        g = dict(positions=positions or [dict(title="Бармен", pay="4000 ₽ за смену")],
                 highlight=list(hints), perks=list(perks))
        P.fix_highlight(P.ensure_noexp(g, src), src)
        P.keep_date(g, src)
        text = P.render_fit(g, [], [])
        star = next((line[2:] for line in text.splitlines() if line.startswith("⭐ ")), "")
        self.assertLessEqual(len(star), 50)
        return star, text

    def test_experience(self):
        for src in ("Опыт работы", "Опыт от 2 лет", "Без опыта не берём", "Не рассматриваем без опыта",
                    "Открываем ресторан с нуля", "Опыт от 1 года\nВсему научим"):
            star, text = self.build(src, ["Опыт работы не требуется", "Опыт от 2 лет"])
            self.assertFalse(star)
            self.assertNotIn("научим", text.lower())
        self.assertEqual(self.build("Опыт работы не обязателен, всему обучим!")[0], "Можно без опыта, всему научим")
        self.assertEqual(self.build("Можно без опыта")[0], "Можно без опыта")

    def test_contradiction_does_not_hide_requirement(self):
        p = [dict(title="Мастер", requirements=["Опыт работы"])]
        star, text = self.build("ВАЖНО\nОпыт работы ❗️\nТакси оплачивается.",
                                ["опыт работы не обязателен", "высокие чаевые"], positions=p)
        self.assertEqual(star, "Такси оплачивается")
        self.assertIn("👤 Опыт работы", text)

    def test_food(self):
        for src in ("Стаф питание", "Питание 2 раза (по выходным 3 раза)"):
            s, text = self.build(src, ["Бесплатное питание"], ["бесплатное питание"])
            self.assertNotIn("бесплат", text.lower())
            self.assertIn("питание", s.lower())
        self.assertIn("Бесплатное питание", self.build("Бесплатное питание")[0])

    def test_taxi(self):
        for src, parts in [
                ("Такси за счёт заведения в пределах МКАД (до 1000₽)", ("до 1000 ₽", "МКАД")),
                ("Оплачиваемое такси 300", ("300 ₽",)),
                ("Частичная компенсация такси (при задержках)", ("Частичная", "при задержках")),
                ("Оплата такси 50%, если уезжаете после 01:00", ("50%", "после 01:00")),
                ("Если смена закончилась поздно, то оплачиваем такси", ("позднем",))]:
            s, text = self.build(src, ["Оплачиваемое такси"], ["такси оплачивается"])
            for part in parts:
                self.assertIn(part, s)
            self.assertEqual(text.lower().count("такси"), 1)

    def test_no_truncation(self):
        long = "Частичная компенсация такси при закрытии смены после 00:00"
        s, text = self.build(long, ["Компенсация такси"])
        self.assertNotIn("такси", s)
        self.assertIn(long, text)
        s, _ = self.build("Выплаты сразу после смены", ["Работа в пятничный и субботний вечер"])
        self.assertEqual(s, "Выплаты сразу после смены")

    def test_multi(self):
        roles = [dict(title="Официант", details=["Гибкий график работы", "Официальное оформление"]),
                 dict(title="Кассир", schedule="2/2")]
        src = "Официант:\nГибкий график работы\nОфициальное оформление\nКассир:\n2/2"
        s, text = self.build(src, ["Гибкий график"], ["Официальное оформление"], roles)
        self.assertFalse(s)
        self.assertEqual(text.count("Официальное оформление"), 1)
        self.assertIn("Гибкий график работы", text)
        s, _ = self.build(src + "\nДля всех:\nБесплатное питание", positions=roles)
        self.assertEqual(s, "Бесплатное питание")
        s, _ = self.build("Официант\nПремии\nПремии\nКассир", positions=roles)
        self.assertFalse(s)

    def test_no_hype(self):
        s, _ = self.build("Ставка 7500 ₽ + чай", ["Высокие чаевые", "Высокий доход", "Ответственная работа"])
        self.assertFalse(s)

    def test_date_wins(self):
        s, _ = self.build("Подмена 19.12\nТакси за счёт заведения в пределах МКАД (до 1000₽)")
        self.assertIn("19.12", s)
        self.assertIn("МКАД", s)

    def test_fallback(self):
        text = P._local_summary("Ищем повара\nСтавка 4000 ₽ за смену\nГрафик 2/2\n"
                                "Можно совмещать с другой работой.\nОпыт от 2 лет", [], [])
        self.assertIn("⭐ Можно совмещать", text)
        self.assertEqual(text.count("совмещать"), 1)
