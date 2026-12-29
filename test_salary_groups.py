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
        self.assertEqual(cells["lt1"]["sum"],"5 250–5 500 ₽")
        self.assertEqual(zp.tier(self.db,"cook","msk","lt1")[2],60)
        self.assertIn(cells["lt1"]["sum"],zp.pick(self.db,"cook","msk","lt1")[0])
        self.assertNotIn("examples",out)
        self.assertNotIn("overall",out)
        self.assertIn("№10",zp.why(self.db,"cook","lt1"))
        self.assertNotIn("№1 —",zp.why(self.db,"cook","lt1"))

    def test_two_rates_one_post(self):
        body = "💨 Кальянный мастер — 5 000 ₽ за смену\n💨 ПКМ — 2 500 ₽ за смену\n📍 Москва\n👤 Опыт от 6 месяцев"
        b.save_post(self.db,dict(message_id=5,date=NOW,text=body))
        b.PB.store(self.db,5,NOW,body,dict(prof="kalyan",city="Москва",sal_min=2500,unit="shift"),"rules")
        self.assertEqual([(group,r["sal_min"]) for group,r in zp.samples(self.db,"kalyan",NOW)],
                         [("lt1",5000),("none",2500)])

        feed = zp.export_data(self.db)
        self.assertEqual(feed["profs"]["kalyan"]["none"]["sum"],"2 000–3 250 ₽")
        self.assertEqual(feed["published"],1)

    def test_conflict_retains_old_or_clips_within_measurement(self):
        old = {"none":[2000,2500],"lt1":[2500,3500],"1to3":[3500,5000]}
        for fresh in [{"lt1":(1800,2300,8)}, {"none":(4700,5200,7),"lt1":(1800,2100,9)},
                      {"lt1":(1900,3100,6)}, {"lt1":(2300,4000,6)}]:
            result = zp.reconcile(old,fresh)
            self.assertEqual(result["none"],old["none"])
            self.assertGreaterEqual(result["lt1"][0],2500)
            self.assertLessEqual(result["lt1"][1],3500)
            self.assertEqual(result["1to3"],old["1to3"])
        self.assertEqual(zp.reconcile(old,{"lt1":(2100,3100,8)})["lt1"],[2500,3100])

    def test_daily_moscow_and_retention(self):
        def sample(con,prof,now):
            if prof!="bar": return []
            return [("none",dict(sal_min=v,sal_max=v,date=now,message_id=i,
                                unit="shift",city="Москва")) for i,v in enumerate([1900,2100,2300,2500,2700])]
        with patch.object(zp,"samples",sample):
            snap = zp.daily(self.db, persist=True)
        self.assertEqual(snap["all"]["bar"]["none"],[2100,2500])
        with patch.object(zp,"samples",side_effect=AssertionError):
            self.assertEqual(snap,zp.daily(self.db))
        with patch("time.time",return_value=NOW+DAY):
            later = zp.daily(self.db, persist=True)
            self.assertEqual(later["all"],snap["all"])
            self.assertNotEqual(later["day"],snap["day"])
        for region in ("all","msk","mo"):
            for prof,levels in later[region].items():
                last = 0
                for level,pair in levels.items():
                    self.assertGreaterEqual(pair[0],last)
                    self.assertGreater(pair[1],pair[0])
                    last = pair[1]

    def test_staff_single_offer_in_90_days(self):
        ts = NOW - 75*DAY
        body = "🧽 Мойщик посуды — 3 600 ₽ за смену\n📍 Москва"
        b.save_post(self.db,dict(message_id=7,date=ts,text=body))
        b.PB.store(self.db,7,ts,body,dict(prof="staff",city="Москва",sal_min=3600,
                                         sal_max=3600,unit="shift"),"rules")
        out = zp.export_data(self.db)
        self.assertEqual(out["profs"]["staff"]["none"]["sum"],"3 000–4 000 ₽")
        self.assertNotIn("3 600",str(out["jobs"]))
