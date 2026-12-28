import unittest

import posting
import vacancy_review as review


class OfferContext(unittest.TestCase):
    def setUp(self):
        self.offer = dict(venue="Клуб", positions=[dict(title="Бариста")])
        self.text = ("💰 С первого месяца можно зарабатывать более 90 000 ₽ при графике 5/2 по 8 часов\n"
                     "⏰ 5/2, 8 часов\n\n<blockquote expandable>✅ Питание</blockquote>\n\n📩 @contact")
        self.lines = ["Мы — сеть из 5 кофеен с собственной выпечкой. Ищем бариста",
                      "Первый этап отбора — онлайн-собеседование. Запишите видеовизитку до 2 минут"]

    def test_description_and_video(self):
        result = posting._offer_context(self.text, self.offer, self.lines, 1000)
        self.assertIn("Сеть из 5 кофеен", result)
        self.assertNotIn("Ищем", result)
        self.assertIn("видеовизитку до 2 минут", result)
        self.assertEqual(result.count("5/2"), 1)
        self.assertIn("90 000 ₽", result)
        self.assertTrue(result.endswith("📩 @contact"))
        self.assertEqual(posting._offer_context(result, self.offer, self.lines, 1000), result)

    def test_tight_caption_and_different_schedule(self):
        text = self.text.replace("5/2, 8", "5/2, 9")
        self.assertEqual(posting._offer_context(text, self.offer, self.lines, posting.plain_len(text)), text)

    def test_skip_ambiguous_or_unrelated(self):
        self.assertEqual(review.context(["Другая фирма — сеть кафе", "Не договоримся о собеседовании и стажировочной смене"],
                                        "Клуб", ""), ("", ""))
        self.assertEqual(review.context(["Мы — сеть кафе", "Мы — сеть ресторанов"], "", ""), ("", ""))
        self.offer["positions"].append(dict(title="Официант"))
        self.assertEqual(posting._offer_context(self.text, self.offer, self.lines, 1000), self.text)

    def test_no_contact_copy(self):
        self.assertEqual(review.context(["Первый этап отбора — собеседование. Позвоните 89123456789",
                                         "Мы — сеть кафе с доставкой @contact"], "", ""), ("", ""))
