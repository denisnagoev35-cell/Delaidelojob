import unittest

import bot
import posting as p


class Offer(unittest.TestCase):
    def setUp(self):
        p.init(bot)

    def test_helper(self):
        src="""Lucky Lounge 2.0
ищет в команду хелпера (помощника КМ)
🎁Условия работы:
•Обучение новичков;
•5 минут от м. Добрынинская;
•Ежедневная выплата ЗП;
•Бесплатный кальян/чай и позиции по себесу;
•Атмосфера киберпанка

💸ЗП и график:
•Посменный график
•Смен с 18:00 до 00:00
•ЗП: от 2000 до 3000₽
Обязанности:
•Помощь за барной зоной и в зале
📞Адрес и контакты:
•Большая полянка, 51А/9
•м. Полянка/Добрынинская
Резюме:
@example_test- telegram"""
        role=dict(title="Хелпер (помощник КМ)",pay="2 000–3 000 ₽",schedule="Посменный график, с 18:00 до 00:00",
                  details=["Помощь за барной зоной и в зале","Обучение новичков"])
        g=dict(positions=[role],venue="Lucky Lounge 2.0",place="Москва, м. Добрынинская, Большая полянка, 51А/9",
               perks=["Ежедневная выплата ЗП","Бесплатный кальян/чай","Выплаты по себестоимости"])
        text=p.assemble(dict(src=src,tags=[]),g)["text"]
        self.assertNotIn("выплаты по себестоимости",text.lower())
        for part in ["позиции по себестоимости","бесплатный кальян/чай","обучение новичков","ежедневн","помощь за барной зоной","5 минут от м. Добрынинская","м. Полянка","атмосфера киберпанка","51А/9","2 000","3 000","18:00","00:00","@example_test"]:
            self.assertEqual(text.lower().count(part.lower()),1,part)
        self.assertNotIn("• Обучение",text)
        self.assertNotIn("без опыта",text.lower())

    def test_training_is_a_duty_when_explicit(self):
        src="Условия:\n•Питание\nОбязанности:\n•Обучение новичков"
        role=dict(title="Старший бармен",details=["Обучение новичков"])
        text=p.assemble(dict(src=src,tags=[]),dict(positions=[role]))["text"]
        self.assertIn("• Обучение новичков",text)

    def test_combined_perks_and_other_station(self):
        src="Условия:\n•Блюда из меню по себесу\n•7 минут от м. Тульская\nАдрес:\nм. Тульская/Нагатинская"
        role=dict(title="Официант",details=["Работа с гостями"])
        g=dict(positions=[role],place="м. Нагатинская, ул. Тестовая, 7",
               perks=["Такси; выплаты по себестоимости"])
        text=p.assemble(dict(src=src,tags=[]),g)["text"].lower()
        for x in ["блюда из меню по себестоимости","такси","7 минут от м. тульская","м. нагатинская"]:
            self.assertEqual(text.count(x),1)
        self.assertNotIn("выплаты по себестоимости",text)

    def test_no_shared_benefit_for_two_roles(self):
        from vacancy_review import recover
        g=dict(positions=[dict(title="Бармен"),dict(title="Повар")],perks=[])
        recover(g,["Условия:","Обучение новичков","Блюда по себесу"])
        self.assertFalse(g.get("_conditions"))
