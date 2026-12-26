import unittest
from unittest.mock import patch
from xml.etree import ElementTree
import datetime as dt
import bot as b
import weekly as w

END = int(dt.datetime(2026,12,26,tzinfo=w.PB.MSK).timestamp())
DAY=86400


class Weekly(unittest.TestCase):
    def setUp(self):
        self.db=b.db_connect(":memory:")
        self.addCleanup(self.db.close)
        clock=patch("time.time",return_value=END+600)
        clock.start()
        self.addCleanup(clock.stop)
        minimum=patch.object(w.ZP,"MIN",5)
        minimum.start()
        self.addCleanup(minimum.stop)

    def put(self,i,age,pay=4000,unit="shift",closed=0,body=None,cities=None):
        when=END-age
        text=body or f"Повар в кафе номер {i}"
        self.db.execute("INSERT INTO posts(message_id,date,text,closed) VALUES(?,?,?,?)",(i,when,text,closed))
        b.PB.store(self.db,i,when,text,dict(profs=["cook"],cities=cities or ["Москва"],sal_min=pay,
                                          unit=unit,kind="vacancy"),"rules")
        self.db.commit()

    def test_calendar_and_counts(self):
        self.put(1,14*DAY)
        self.put(2,14*DAY+1)
        self.put(3,7*DAY,closed=1)
        self.put(4,1,body="Повар в кафе номер 3",closed=1)
        self.put(5,0)
        self.put(6,7*DAY+1)
        self.put(7,DAY,body="Повар\n⭐ Подмена 23.12")
        self.put(8,DAY,cities=["Москва","Химки"])
        text=w.report(self.db)
        self.assertIn("12.12–18.12 → 19.12–25.12",text)
        self.assertIn("Повар · 2 → 3 (1)\n  за смену · 2 → 2",text)
        self.assertIn("Повар · 0 → 1 (1)",text)
        self.assertNotIn("₽",text)

    def test_threshold_and_median(self):
        for i in range(5):
            self.put(i+1,DAY,pay=5000 if i else 9000)
            self.put(i+10,9*DAY,pay=4000)
        self.put(20,DAY,pay=300,unit="hour")
        self.assertIn("за смену · 5 → 5 · 5 000 ₽ (+1 000 ₽)",w.report(self.db))
        self.db.execute("DELETE FROM vac WHERE message_id=10")
        self.assertIn("за смену · 4 → 5 · 5 000 ₽\n",w.report(self.db))
        self.db.execute("DELETE FROM vac WHERE message_id=1")
        self.assertNotIn("₽",w.report(self.db))

    def test_admin_only_readonly(self):
        self.db.execute("PRAGMA query_only=ON")
        with patch.object(b,"ADMIN_IDS",{1}),patch.object(b,"send") as send:
            for uid,kind in ((2,"private"),(1,"group"),(1,"private")):
                b.handle(self.db,{"message":{"text":"/weekly@bot","from":{"id":uid},"chat":{"id":uid,"type":kind}}})
            send.assert_called_once()
            self.assertEqual(send.call_args.args[0],1)
            ElementTree.fromstring("<root>"+send.call_args.args[1]+"</root>")
