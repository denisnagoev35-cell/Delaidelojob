import unittest
from unittest.mock import patch, MagicMock
import sys
import bot
import posting as P

try:
    import cover_gen as C
    PIL_AVAILABLE = True
except ModuleNotFoundError as e:
    if e.name != "PIL":
        raise
    PIL_AVAILABLE = False
    import runpy
    from types import SimpleNamespace
    from pathlib import Path
    with patch.dict(sys.modules, {"PIL": MagicMock()}):
        C = SimpleNamespace(**runpy.run_path(str(Path(__file__).with_name("cover_gen.py"))))


class VacancyTest(unittest.TestCase):
    def setUp(self):
        old = P.B
        P.init(bot)
        self.addCleanup(P.init, old)

    def test_multiple(self):
        g = {"positions": [dict(title=name, pay=pay, schedule="2/2", details=["Обеды", duty],
                                requirements=["Опыт от года", req])
                           for name, pay, duty, req in [
                               ("Бармен", "4000 ₽", "Коктейли", "Барная карта"),
                               ("Официант", "3000 ₽", "Сервировка", "Знание меню")]]}
        text = P.render(g, [], [])
        for token in ("Обеды", "2/2", "Опыт от года", "Коктейли", "Сервировка"):
            self.assertEqual(text.count(token), 1)
        self.assertIn("Барная карта", text)
        self.assertIn("Знание меню", text)
        roles = C.from_post(text)["roles"]
        self.assertEqual([x for x, _ in roles], ["Бармен", "Официант"])
        self.assertIn("4 000", roles[0][1])
        self.assertIn("3 000", roles[1][1])

    def test_subset(self):
        ps = [dict(title=x, details=["Обеды"] if i < 2 else ["Развоз"]) for i,x in enumerate(["Бармен", "Повар", "Курьер"])]
        text = P.render({"positions": ps}, [], [])
        self.assertIn("<b>Бармен / Повар</b>\n• Обеды", text)
        self.assertIn("<b>Курьер</b>\n• Развоз", text)

    def test_ambiguous(self):
        ps = [dict(title=n, pay=w, details=["Ставка 2000 ₽ + 2%"]) for n,w in
              [("Официант","3000 ₽"),("Раннер","3500 ₽")]]
        d = P.assemble({"src":"Официант и раннер","tags":[]}, {"positions":ps})
        self.assertTrue(d["shared_pay_check"])
        self.assertNotIn("2000", d["text"])

    def test_cover(self):
        one = "<b>🍽 Официант — 3 000 ₽</b>"
        self.assertEqual(C.from_post(one)["big"], "3 000 ₽")
        self.assertEqual(C.from_post("<b>💼 ПКМ</b>\n"+one+"\n📍 Москва\n<blockquote><b>Другое</b></blockquote>")["roles"],
                         [("ПКМ", ""), ("Официант", "3 000 ₽")])

    @unittest.skipUnless(PIL_AVAILABLE, "requires Pillow")
    def test_render_four(self):
        import io
        photo = io.BytesIO()
        C.Image.new("RGB",(1080,1080)).save(photo,"JPEG")
        fields = C.from_post("\n".join(f"<b>💼 Повар {i} — 5 000 ₽</b>" for i in range(4)))
        self.assertEqual(len(fields["roles"]), 4)
        jpeg = C.render(photo.getvalue(), fields)
        self.assertEqual(C.Image.open(io.BytesIO(jpeg)).size, (1080,1080))

    def test_errors(self):
        for response, msg in [("Я не могу обсуждать эту тему.", "отказался"), ("bad","вместо"),
                              ('{"positions":[null]}',"должности"), ("","Пустой")]:
            with patch.object(P, "_gpt", return_value=response), self.assertRaisesRegex(P.RewriteError,msg):
                P.gpt_rewrite("Бариста")

    def test_fallback(self):
        d = {"src":"Ищем кальянного мастера\nФикса 6000₽ за смену\nГрафик 2/2\nЧай 25%",
             "tags":["#км"], "rewrite_error":"Отказ"}
        P.assemble(d,None)
        self.assertTrue(d["local_summary"])
        self.assertIn("Чай 25%", d["text"])
        d["src"] += "\nСтавка 8000 ₽"
        P.assemble(d,None)
        self.assertNotIn("local_summary",d)
        self.assertIn("8000",d["text"])

    def test_pay_range(self):
        self.assertEqual(P.bad_numbers({"src":"9-14 тыс. рублей","text":"9 000–14 000 ₽"}), [])
        self.assertEqual(P.bad_numbers({"src":"2500 смена","text":"5 000 ₽"}), [5000])
