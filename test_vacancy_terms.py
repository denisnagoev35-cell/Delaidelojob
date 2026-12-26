import unittest
import bot
import posting as P

SOURCE = """Бариста
Кофе Бюро
300 ₽ - 450 ₽
Опыт: Любой опыт
﻿﻿Рассматриваются кандидаты как с опытом работы, так и без него.
﻿﻿Для кандидатов без опыта работы - оплата 300 ₽/час на период обучения, после успешного прохождения аттестации - 400 ₽/час.
﻿﻿Для кандидатов с опытом работы от одного года - 450 ₽/час.
﻿﻿Обучение профессии бариста с нуля.
﻿﻿При отсутствии медицинской книжки компания компенсирует полную стоимость ее оформления, включая прохождение медицинского осмотра и получение необходимых прививок.
@sample_contact"""
def example():
    P.init(bot)
    role = dict(title="Бариста",pay="300 ₽ - 450 ₽",schedule="2/2, от 5 до 12 часов",
                requirements=["Опыт не обязателен","наличие медицинской книжки и необходимых прививок","ответственность и внимательность","коммуникабельность и доброжелательность","желание учиться и развиваться"],
                details=["Приготовление напитков по ТТК","Знание ассортимента и состава напитков и десертов","Общение с гостями","Поддержание чистоты и порядка на рабочем месте"])
    perks = ["Обучение профессии бариста с нуля","Обучение настройке эспрессо и работе с профессиональным кофейным оборудованием","Обучение приготовлению напитков по технологическим картам","Обучение кассовой дисциплине","Обучение стандартам обслуживания гостей"]
    return P.assemble(dict(src=SOURCE,tags=[]),dict(positions=[role],venue="Кофе Бюро",place="Москва, Парк Горького, Пушкинская набережная, 37",perks=perks))["text"]


class Terms(unittest.TestCase):
    def test_barista(self):
        text = example()
        for value in ("300–450 ₽/час", "300 ₽/час — без опыта", "400 ₽/час — после успешного",
                      "450 ₽/час — с опытом", "медосмотр и необходимые прививки", "Можно без опыта",
                      "Поддержание чистоты", "@sample_contact", "Оставить анкету", "Разместить вакансию"):
            self.assertIn(value,text)
        self.assertNotIn("…",text)
        self.assertLessEqual(P.plain_len(text),1024)

    def test_units(self):
        self.assertEqual(P.pay_unit("300 ₽ – 450 ₽","300 ₽/час и 450 ₽/смену"),"300 ₽ – 450 ₽")
        self.assertEqual(P.pay_unit("300 ₽ – 450 ₽","300 ₽/час и 450 ₽/час"),"300–450 ₽ за час")

    def test_other_role(self):
        P.init(bot)
        src = "Повар\nБез опыта — 3500 ₽/смену\nС опытом от 2 лет — 5000 ₽/смену"
        def build(roles):
            return P.assemble(dict(src=src,tags=[]),dict(positions=[dict(title=x,pay="3500 ₽ - 5000 ₽") for x in roles]))["text"]
        self.assertIn("5 000 ₽/смену — с опытом от 2 лет",build(["Повар"]))
        self.assertNotIn("Условия оплаты",build(["Повар","Бармен"]))

    def test_no_invented_perks(self):
        P.init(bot)
        src = "Официант\nОпыт: Любой опыт\nОпыт от 2 лет\nМедкнижка не компенсируется"
        text = P.assemble(dict(src=src,tags=[]),dict(positions=[dict(title="Официант")]))["text"]
        self.assertNotIn("полностью компенсируют",text)
        self.assertNotIn("Можно без опыта",text)

    def test_reworded_rates_and_compensation(self):
        P.init(bot)
        perks = ["Оплата 300 ₽/час для новичков, 400 ₽/час после аттестации",
                 "450 ₽/час для кандидатов с опытом от года",
                 "Компенсация стоимости оформления медицинской книжки; бесплатное питание"]
        role = dict(title="Бариста", pay="300–450 ₽/час", details=["400 ₽/час после аттестации"])
        text = P.assemble(dict(src=SOURCE,tags=[]),dict(positions=[role],perks=perks))["text"]
        body = text.split("<blockquote")[1].casefold()
        for value in ("300 ₽", "400 ₽", "450 ₽", "компенсация стоимости"):
            self.assertNotIn(value,body)
        self.assertIn("полностью компенсируют",body)
        self.assertIn("бесплатное питание",body)
        self.assertEqual(text.count("400 ₽/час"),1)

    def test_extra_conditions_survive(self):
        import vacancy_terms as terms
        for item in ("300 ₽/час ночью", "300 ₽/смену", "450 ₽/час + чай",
                     "500 ₽/час", "Компенсация проезда", "Компенсация медкнижки после 3 смен"):
            g = dict(positions=[dict(title="Бариста")], perks=[item], _conditions=[])
            terms.apply(g,list(P._benefit_lines(SOURCE)))
            self.assertIn(item,g["perks"])

    def test_training_and_audience_in_either_order(self):
        P.init(bot)
        for label in ("на период обучения для новичков", "для новичков на период обучения",
                      "на период обучения для кандидатов без опыта работы"):
            with self.subTest(label=label):
                perks = [f"Оплата 300 ₽/час {label}; обучение профессии бариста с нуля"]
                text = P.assemble(dict(src=SOURCE,tags=[]),
                                  dict(positions=[dict(title="Бариста")],perks=perks))["text"]
                self.assertEqual(text.count("300 ₽/час"),1)
                self.assertIn("обучение профессии бариста с нуля",text.lower())
                self.assertNotIn("✅ ;",text)

    def test_extra_qualifiers_do_not_match(self):
        import vacancy_terms as terms
        for extra in ("на период обучения для новичков только ночью",
                      "на период обучения для новичков + премия",
                      "на период стажировки для новичков", "после аттестации для новичков"):
            item = "Оплата 300 ₽/час " + extra
            g = dict(positions=[dict(title="Бариста")], perks=[item], _conditions=[])
            terms.apply(g,list(P._benefit_lines(SOURCE)))
            self.assertIn(item,g["perks"])

    def test_all_preview_variants_together(self):
        P.init(bot)
        for label in ("450 ₽/час для опытных", "Для опытных — 450 ₽/час",
                      "450 ₽/час для сотрудников с опытом", "Опытным специалистам: 450 ₽/час"):
            with self.subTest(label=label):
                perks = ["Оплата 300 ₽/час на период обучения для новичков",
                         "400 ₽/час после аттестации", label + "; бесплатное питание"]
                text = P.assemble(dict(src=SOURCE,tags=[]),
                    dict(positions=[dict(title="Бариста")],perks=perks))["text"]
                body = text.split("<blockquote")[1]
                self.assertNotIn("₽",body)
                self.assertIn("бесплатное питание",body.lower())
                self.assertIn("450 ₽/час — с опытом работы от одного года",text)

    def test_experience_rate_with_qualifications(self):
        import vacancy_terms as terms
        for item in ("450 ₽/час для опытных ночью", "450 ₽/час с опытом от 2 лет",
                     "450 ₽/час для опытных + 10%", "450 ₽/смену для опытных",
                     "Опытным — 500 ₽/час", "Доплата 450 ₽/час для опытных"):
            g = dict(positions=[dict(title="Бариста")], perks=[item], _conditions=[])
            terms.apply(g,list(P._benefit_lines(SOURCE)))
            self.assertIn(item,g["perks"])
