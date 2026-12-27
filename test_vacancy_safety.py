import unittest
import bot
import posting as p
from vacancy_review import omissions


class SourceChecks(unittest.TestCase):
    def setUp(self):
        p.init(bot)

    def draft(self,src,roles=None,**fields):
        return p.assemble(dict(src=src,tags=[]),dict(positions=roles or [dict(title="Повар")],**fields))["text"]

    def test_income_owner(self):
        roles = [dict(title="Кассир"),dict(title="Официант")]
        src = "Официант:\nДоход до 125 000 ₽ в месяц на руки\nКассир:\nЗарплата до 100.000руб."
        text = self.draft(src,roles)
        body = text.split("<blockquote")[1]
        self.assertIn("100 000 ₽",body.split("Официант")[0])
        self.assertIn("125 000 ₽ в месяц на руки",body.split("Официант")[1])
        self.assertNotIn("125 000",self.draft(src.replace("Кассир:","Вторая должность:"),roles))

    def test_guarantee_and_training(self):
        src = "Гарантия 4 500 ₽ за смену\nСтажировка оплачиваемая 350 ₽/час"
        text = self.draft(src,[dict(title="Бармен",pay="7% от кассы")])
        self.assertIn("Гарантированный минимум — 4 500 ₽ за смену",text)
        self.assertIn("350 ₽/час",text)
        self.assertNotIn("Гарантированный минимум",self.draft("Гарантия 4 500 ₽ при выполнении плана"))

    def test_list_and_missing_station(self):
        src = "1)м.Бауманская\n2)м.Вавиловская\n3)м.Профсоюзная"
        text = self.draft(src,place=["м. Бауманская","м. Вавиловская","м. Профсоюзная"])
        self.assertEqual(text.count("📍"),3)
        text = self.draft("7 минут от метро\nНаши условия",place="м. [null], ул. Петровка, 17")
        self.assertNotIn("м. Наши",text)
        self.assertNotIn("null",text)
        self.assertIn("Петровка",text)

    def test_contact_and_requirements(self):
        src = "Опыт от 2 лет\nМедкнижка обязательна\nКомпенсация такси обсуждается\nПришлите фото и резюме\n@sample_contact"
        text = self.draft(src)
        for word in ("опыт от 2 лет","медкнижка","компенсация такси обсуждается","фото и резюме"):
            self.assertIn(word,text.lower())

    def test_checks(self):
        self.assertEqual(omissions("100.000руб.", "100 000 ₽"),[])
        self.assertIn("период ставки 450 ₽",omissions("450 ₽/час","450 ₽/смену"))
        self.assertIn("стаж от 2 лет",omissions("Опыт от 2 лет","Опыт от 1 года"))
        self.assertIn("в отклике — фото",omissions("В отклике укажите фото","📩 Отклик"))
        self.assertEqual(omissions("рядом с метро\nНаши условия", ""),[])
        self.assertIn("метро Фили",omissions("м. Фили","м. Парк"))

    def test_station_on_next_line(self):
        text = self.draft("Пешая доступность от метро \nСлавянский бульвар 🚇",place="ТЦ Океания")
        self.assertIn("м. Славянский бульвар",text)

    def test_no_invented_shared_terms(self):
        text = self.draft("Бармен и повар\nГарантия 5000 ₽\nСтажировка оплачиваемая 300 ₽/час",
                          [dict(title="Бармен"),dict(title="Повар")])
        self.assertNotIn("Гарантированный",text)
        self.assertNotIn("300 ₽",text)
