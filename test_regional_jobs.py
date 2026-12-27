import time
import unittest
import bot as b
import max_dialogs as mx


class RegionalJobs(unittest.TestCase):
    def test_suburban_first(self):
        c=b.db_connect(":memory:")
        self.addCleanup(c.close)
        ts=int(time.time())
        for mid,name,city,pay in [(1,"Soul lounge","Видное",2500),(2,"Мята Lounge Мануфактура","Москва",6000),
                                  (3,"Универсал","Москва",5500),(4,"Bobson billiard","Москва",5000)]:
            text=f"Кальянщик — {pay} ₽ за смену\n📍 «{name.upper()}» · г. {city}, ул. Мира, {mid}"
            c.execute("INSERT INTO posts VALUES(?,?,?,?,0)",(mid,ts,text,"#км"))
            b.PB.store(c,mid,ts,text,dict(prof="kalyan",profs=["kalyan"],city=city,cities=[city],
                       title=name,unit="shift",sal_min=pay,noexp=1,bonus=1,schedule="2/2"),"rules")
        q=dict(prof="kalyan",place="mo",salary=5000,schedule="any",exp="lt1")
        buttons=[]
        result=mx.jobs(b,c,q,buttons=buttons)
        self.assertEqual(buttons[0][1],"view=1",result)
        self.assertEqual(result.count("Другой регион — Москва"),3,result)
        self.assertNotIn("не Подмосковье",result)
        self.assertIn("ставка ниже",result)
        self.assertIn("Видное",result)
        self.assertEqual(result.lower().count("soul lounge"),1)
        self.assertEqual(result.lower().count("мята lounge мануфактура"),1)
        self.assertEqual(mx.jobs(b,c,q,after=ts-1),"")
        self.assertTrue(b.PB.match(c,dict(q,place="msk"))[0])

    def test_branches(self):
        for name,location in [("Soul lounge","«SOUL LOUNGE» · г. Видное, Проспект Ленинского Комсомола 41"),
                              ("Мята Lounge Мануфактура","«Мята Lounge Мануфактура» · м. Тульская/Нагатинская · Москва")]:
            self.assertEqual(mx.card_place(name,location),location.split(" · ",1)[1])
        self.assertEqual(mx.card_place("Мята","«Мята Парк» · Москва"),"«Мята Парк» · Москва")
