import unittest
from unittest.mock import patch
import bot as b
import zp

DAY = 86400
NOW = 1798558459


class SalaryGroups(unittest.TestCase):
    def setUp(self):
        self.db = b.db_connect(":memory:")
        self.addCleanup(self.db.close)
        for obj in [patch.object(zp, "B", b), patch.object(zp, "MIN", 5),
                    patch("time.time", return_value=NOW)]:
            obj.start()
            self.addCleanup(obj.stop)

    def test_requirements(self):
        for title, terms, expected in [
            ("ПКМ", "", "none"), ("Помощник повара", "", "none"),
            ("Бариста", "Готовы обучить", "none"), ("Бариста", "Без опыта", "none"),
            ("Бариста", "Опыт от полугода", "lt1"), ("Бариста", "Опыт 6 месяцев", "lt1"),
            ("Бариста", "Опыт от 1 года", "1to3"), ("Бариста", "Опыт от 3 лет", "gt3"),
            ("Старший бариста", "Опыт от 2 лет", "gt3"),
            ("Повар", "Обучение новичков", None), ("Повар", "Опыт приветствуется", None),
            ("Повар", "Без опыта не берём", None), ("Повар", "", None),
        ]:
            with self.subTest(terms=terms, title=title):
                self.assertEqual(zp.experience_group(dict(prof="cook", title=title, offer_text=terms)),expected)

    def test_no_pooling_and_windows(self):
        pool = []
        def add(group, age, pay, city="Москва", unit="shift"):
            pool.append((group,dict(message_id=len(pool)+1,city=city,unit=unit,sal_min=pay,
                                    sal_max=None,date=NOW-age*DAY)))
        def get(group):
            return zp.estimate(pool,"cook","msk",group,NOW)
        for i in range(5):
            add("none", 10, 4100)
            add(None, 1, 9000)
            add("lt1", 10, 3300, "Клин")
        for age in [10, 20, 25, 45]:
            add("lt1",age,3300)
        add("lt1", 91, 3300)
        add("lt1", 5, 500, unit="hour")
        self.assertEqual(get("none")[:3], (("shift",4100,4100,5),"msk",30))
        self.assertEqual(get("lt1")[1:3], (None,30))
        self.assertIsNone(get("gt3"))
        add("lt1", 78, 3300)
        self.assertEqual(get("lt1")[:3], (("shift",3300,3300,5),"msk",90))
        add("lt1", 40, 3300)
        self.assertEqual(get("lt1")[2],60)

    def test_public_export_and_bot(self):
        for i in range(10):
            role, pay, terms = ("Помощник повара",3000,"Без опыта") if i<5 else ("Повар",4350,"Опыт от 6 месяцев")
            body = f"👨‍🍳 {role} — {pay} ₽ за смену\n📍 Москва, улица Мира {i+1}\n👤 {terms}\n📩 @cafe{i}"
            ts = NOW - (45 if i==9 else 10)*DAY
            b.save_post(self.db,dict(message_id=i+1,date=ts,text=body))
            b.PB.store(self.db,i+1,ts,body,dict(prof="cook",city="Москва",sal_min=pay,
                                               sal_max=pay,unit="shift"),"rules")
        out = zp.export_data(self.db)
        cells = out["profs"]["cook"]
        self.assertEqual(cells["none"]["days"],30)
        self.assertEqual(cells["lt1"]["days"],60)
        self.assertEqual(cells["lt1"]["n"],5)
        self.assertNotIn("gt3",cells)
        self.assertIn("4 350",zp.pick(self.db,"cook","msk","lt1")[0])
        self.assertIn("60 дней",zp.pick(self.db,"cook","msk","lt1")[1])
        self.assertIn("без разбивки по опыту",zp.pick(self.db,"cook","msk","gt3")[0])
        self.assertIn("cook",out["overall"])
        self.assertIn("№10",zp.why(self.db,"cook","lt1"))
        self.assertNotIn("№1 —",zp.why(self.db,"cook","lt1"))

    def test_two_rates_one_post(self):
        body = "💨 Кальянный мастер — 5 000 ₽ за смену\n💨 ПКМ — 2 500 ₽ за смену\n📍 Москва\n👤 Опыт от 6 месяцев"
        b.save_post(self.db,dict(message_id=5,date=NOW,text=body))
        b.PB.store(self.db,5,NOW,body,dict(prof="kalyan",city="Москва",sal_min=2500,unit="shift"),"rules")
        self.assertEqual([(group,r["sal_min"]) for group,r in zp.samples(self.db,"kalyan",NOW)],
                         [("lt1",5000),("none",2500)])

        feed = zp.export_data(self.db)
        self.assertNotIn("kalyan",feed["profs"])
        self.assertIn("2 500",feed["examples"]["kalyan"]["none"]["examples"][0])
        self.assertIn("5 000",feed["examples"]["kalyan"]["lt1"]["examples"][0])
        value, source = zp.pick(self.db,"kalyan","msk","none")
        self.assertIn("2 500",value)
        self.assertNotIn("5 000",value)
        self.assertNotIn("Мира",str(feed["examples"]))

    def test_inverted_samples_are_not_a_pay_ladder(self):
        pool = [(group, dict(message_id=i,city="Москва",unit="shift",sal_min=pay,
                sal_max=pay,date=NOW-DAY,bonus_kind=None)) for group,pay in
                [("none",5900),("lt1",4900),("1to3",6200)] for i in range(5)]
        result = zp.grouped_context(pool,"cook","msk",NOW)
        self.assertIn("5 900", result["none"]["examples"][0])
        self.assertIn("4 900", result["lt1"]["examples"][0])
        self.assertEqual(result["1to3"]["n"],5)
        self.assertIsNone(result["gt3"])

    def test_staff_single_offer_in_90_days(self):
        ts = NOW - 75*DAY
        body = "🧽 Мойщик посуды — 3 600 ₽ за смену\n📍 Москва"
        b.save_post(self.db,dict(message_id=7,date=ts,text=body))
        b.PB.store(self.db,7,ts,body,dict(prof="staff",city="Москва",sal_min=3600,
                                         sal_max=3600,unit="shift"),"rules")
        out = zp.export_data(self.db)
        self.assertIn("3 600",out["examples"]["staff"]["none"]["examples"][0])
        self.assertNotIn("staff",out["profs"])
        self.assertNotIn("3 600",str(out["jobs"]))
