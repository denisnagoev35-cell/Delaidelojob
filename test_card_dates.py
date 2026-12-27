import unittest
from unittest.mock import patch
import json
import max_dialogs as mx
import bot as b


class Freshness(unittest.TestCase):
    def setUp(self):
        self.c=b.db_connect(":memory:")
        self.addCleanup(self.c.close)
        self.c.executescript(mx.SCHEMA)
        p=patch.object(b.AN,"B",b)
        p.start()
        self.addCleanup(p.stop)

    def test_calendar(self):
        ts=20000*86400-10800+60
        with patch("time.time",return_value=ts):
            for days,label in [(0,"сегодня"),(1,"вчера"),(2,"2 дня назад"),(11,"11 дней назад"),(21,"21 день назад")]:
                self.assertIn(label,b.AN.profile_date({"created":ts-days*86400}))
            self.assertIn("вчера",b.AN.profile_date({"created":ts-120}))

    @patch.object(mx.api,"request",return_value={"success":True})
    def test_removed(self,request):
        c=self.c
        for aid in [1,2]:
            c.execute("INSERT INTO anketa(id,user_id,data,created) VALUES(?,?,?,?)",
                      (aid,aid,json.dumps(dict(prof="barista",exp="none",place="msk",phone="secret")),mx.now()-aid))
        rows=b.AN.emp_find(c,{"prof":"barista"})
        mx.track_cards(c,88,"mid.a",mx.now(),rows,[mx.HOME])
        mx.refresh_cards(b,c)
        request.assert_not_called()
        b.AN.delete_all(c,1)
        mx.refresh_cards(b,c)
        text=json.loads(request.call_args.args[1])["text"]
        self.assertIn("start=c_2",text)
        self.assertNotIn("start=c_1",text)
        self.assertNotIn("secret",text)
        c.execute("UPDATE anketa SET active=0")
        mx.refresh_cards(b,c)
        self.assertNotIn("start=c_",json.loads(request.call_args.args[1])["text"])
        self.assertEqual(request.call_count,2)

    @patch.object(mx.api,"request",return_value={"success":True})
    def test_expired_menu(self,request):
        mx.track_cards(self.c,88,"old",mx.now()-8*86400,[({"id":8}, {})],[mx.HOME])
        mx.refresh_cards(b,self.c)
        request.assert_not_called()
