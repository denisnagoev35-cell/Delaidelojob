import json
import unittest
from unittest.mock import patch
import bot as b
import max_dialogs as m
import max_check as probe


class Check(unittest.TestCase):
    def setUp(self):
        access=patch.object(m,"membership",return_value=True)
        self.membership=access.start()
        self.addCleanup(access.stop)
        self.c=b.db_connect(":memory:")
        self.addCleanup(self.c.close)
        self.c.executescript(m.SCHEMA)
        m.put(self.c,"mode","pilot")
        m.put(self.c,"pilot",7)
        for obj,key,value in [(b,"ADMIN_IDS",{55}),(b.AN,"B",b),(b.AN,"MODE","on"),(b.AN,"EMP_MODE","on")]:
            p=patch.object(obj,key,value)
            p.start()
            self.addCleanup(p.stop)
        self.tg=self.mock(b,"tg")
        self.tg.return_value={"message_id":125}
        self.call=self.mock(m,"call")
        self.call.return_value={"message":{"body":{"mid":"mid.7"}}}

    def mock(self,obj,name):
        p=patch.object(obj,name)
        self.addCleanup(p.stop)
        return p.start()

    def test_roundtrip(self):
        with patch.dict(m.os.environ,MAX_BOT_TOKEN="test"):
            b.handle(self.c,{"message":{"text":"/maxcheck","from":{"id":55},"chat":{"id":55}}})
        probe.run(b,self.c)
        probe.run(b,self.c)
        self.assertEqual(self.call.call_count,2,self.tg.call_args_list)
        for call in self.call.call_args_list:
            self.assertIn("user_id=7",call.args[0])
            self.assertNotIn("https:",call.args[1]["text"])
        btn=next(x.args[1]["attachments"][0]["payload"]["buttons"][0][0] for x in self.call.call_args_list if "attachments" in x.args[1])
        self.assertIn("check:",btn["payload"])
        for uid in (8,7,7):
            m.process(b,self.c,[uid,"message_callback","","","cb",btn["payload"]])
        cards=[x.kwargs for x in self.tg.call_args_list if x.kwargs.get("reply_markup")]
        self.assertEqual(len(cards),1)
        self.assertEqual(cards[0]["chat_id"],55)
        self.assertIn("6 000",cards[0]["text"])
        data=cards[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        for uid in (77,55,55):
            b.on_callback(self.c,{"id":"c","from":{"id":uid},"message":{"chat":{"id":uid}},"data":data})
        self.assertEqual(sum("заинтересовались" in x.args[1].get("text","") for x in self.call.call_args_list),1)
        self.assertFalse(any(x.kwargs.get("chat_id")==b.AN.CHAT for x in self.tg.call_args_list))
        for table in ("anketa","vac","posts","mx_alerts","anketa_req"):
            self.assertEqual(self.c.execute("SELECT COUNT(*) FROM "+table).fetchone()[0],0)

    def test_public_disabled(self):
        m.put(self.c,"mode","live")
        probe.begin(b,self.c,55)
        probe.run(b,self.c)
        self.call.assert_not_called()
        with self.assertRaises(ValueError):
            b.AN.post(b.AN.CHAT,probe.profile(),None,True,pilot_markup={"test":1})

    def test_real_route_with_mock_transports(self):
        m.put(self.c,"mode","live")
        data=dict(probe.profile(),uid=-7,name="Тест",phone="+70000000000",platform="max",consent=1)
        query=json.dumps(dict(prof="kalyan",place="msk"))
        self.c.execute("INSERT INTO mx_alerts VALUES(8,'employer',?,?)",(query,m.now()-1200))
        self.assertTrue(b.AN.publish(self.c,-7,None,data,max_user=True))
        with patch.object(b,"msk_now"),patch.object(m.time,"gmtime",return_value=m.time.struct_time((2026,12,28,12,0,0,0,362,0))):
            m.alerts(b,self.c)
            m.alerts(b,self.c)
        self.call.assert_called_once()
        self.assertIn("user_id=8",self.call.call_args.args[0])
        self.assertIn("start=c_",self.call.call_args.args[1]["text"])
        self.assertNotIn(data["phone"],self.call.call_args.args[1]["text"])
        aid=self.c.execute("SELECT id FROM anketa WHERE active=1").fetchone()[0]
        b.AN.req_start(self.c,88,88,aid)
        b.AN.req_message(self.c,{"from":{"id":88},"chat":{"id":88},"text":"Кафе Пример"})
        self.assertIn("user_id=7",self.call.call_args.args[0])
        self.assertIn("Кафе Пример",self.call.call_args.args[1]["text"])
        self.assertFalse(any(x.kwargs.get("chat_id")==-7 for x in self.tg.call_args_list))
