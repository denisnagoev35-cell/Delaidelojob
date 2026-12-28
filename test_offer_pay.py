import unittest

import bot
import posting
import vacancy_review as review


class PayAndSkills(unittest.TestCase):
    def setUp(self):
        posting.init(bot)

    def test_income_is_possible_not_guaranteed(self):
        role = dict(title="Повар", pay="500 ₽ за час", schedule="5/2 по 8 часов")
        g = dict(positions=[role])
        lines = ["С первого месяца можно зарабатывать более 90000 ₽ при графике 5/2 по 8 часов"]
        review.recover(g, lines)
        self.assertIn("можно зарабатывать более 90 000 ₽", g["_usual"])
        self.assertNotIn("_minimum", g)
        self.assertEqual(role["pay"], "500 ₽ за час")
        role["schedule"] = "2/2"
        other = dict(positions=[role])
        review.recover(other, lines)
        self.assertNotIn("_usual", other)

    def test_income_with_reformatted_schedule(self):
        src = ["Уже с первого месяца ты можешь зарабатывать более 100 000 ₽ при графике 5/2 по 8 часов"]
        for schedule in ("5/2, 8 часов", "5/2 · 8 ч", "5 / 2, по 8 ч.", "5/2 по 8 часов",
                         "5/2, 9 часов", "2/2 по 8 часов", "5/2", "5/2, 8 часов или 12 часов", None):
            with self.subTest(schedule=schedule):
                role = dict(title="Бариста", pay="600 ₽ за час", schedule=schedule)
                g = dict(positions=[role])
                review.recover(g, src)
                if schedule in ("5/2, 8 часов", "5/2 · 8 ч", "5 / 2, по 8 ч.", "5/2 по 8 часов"):
                    self.assertIn("можно зарабатывать более 100 000 ₽ при графике 5/2 по 8 часов", g["_usual"])
                else:
                    self.assertNotIn("_usual", g)

    def test_negotiated(self):
        role = dict(title="Повар", pay=None)
        line = "Ставка обсуждается индивидуально и зависит от опыта"
        review.recover(dict(positions=[role]), [line])
        self.assertIn("💰 " + line, role["_verified"])
        self.assertIsNone(role["pay"])

    def test_split_rate_only_for_matching_role(self):
        shared = ["смена от 4000 ₽", "ставка 3000 ₽ + 3% от личных продаж"]
        roles = [dict(title="Бармен", pay="5000 ₽", details=shared),
                 dict(title="Официант", pay="100000 ₽", details=shared)]
        line = "Смена от 4000р(Ставка 3000р + от 3% от личных продаж) + личные чаевые"
        g = dict(positions=roles)
        headings = ["Ищем барменов", "Ищем официантов"]
        review.recover(g, headings + [line])
        self.assertFalse(roles[0].get("_verified"))
        self.assertIn("от 3% от личных продаж", roles[1]["_verified"][0])
        review.recover(g, headings + ["Для всех", line])
        self.assertFalse(any(r.get("_verified") for r in roles))
        role = dict(title="Официант", pay="4000 ₽ (ставка 3000 ₽ + от 3% от личных продаж)")
        review.recover(dict(positions=[role]), [line])
        self.assertTrue(role["pay"].startswith("от 4000 ₽"))

    def test_skills_keep_real_tasks(self):
        det, req = posting._split_qualifications(
            ["Вести смену", "Работать за баром от 2 лет", "Знание меню", "Поддержание чистоты"],
            ["работа за баром от 2 лет", "знание меню", "поддержание чистоты"])
        self.assertEqual(det, ["Вести смену", "Поддержание чистоты"])
        self.assertIn("опыт работы за баром от 2 лет", req)
        self.assertIn("знание меню", req)

    def test_requirements_only_in_details(self):
        details = ["Руководить сменой", "Уверенно готовить кофе", "Владеть латте-артом"]
        source = "Ждём тебя, если ты уверенно готовишь кофе и владеешь латте-артом."
        tasks, req = posting._split_qualifications(details, ["опыт от года"], source)
        self.assertEqual(tasks, details[:1])
        self.assertEqual(req, ["опыт от года", "уверенно готовить кофе", "владеть латте-артом"])
        for src in ("Обязанности: уверенно готовить кофе и владеть латте-артом",
                    "Ждём тебя, если ты не владеешь латте-артом.",
                    "Ждём тебя, если ты уверенно готовишь кофе без кофемашины."):
            self.assertEqual(posting._split_qualifications(details, [], src), (details, []))
        self.assertEqual(posting._split_qualifications(details, req, source), (tasks, req))

    def test_experience_duplicate_requires_matching_scope_and_duration(self):
        req = ["опыт работы за кофейным баром от 5 лет", "опыт управления командой от 3 лет"]
        tasks = ["Руководить сменой", "Иметь опыт управления командой от 2 лет",
                 "Иметь опыт управления командой от 3 лет в ресторане"]
        details = tasks + ["Иметь опыт управления командой от 3 лет"]
        self.assertEqual(posting._split_qualifications(details, req), (tasks, req))
        self.assertEqual(posting._split_qualifications(details, []), (details, []))
