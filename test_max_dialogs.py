import json
import unittest
from unittest.mock import patch
import bot as b
import max_dialogs as m


class Dialogs(unittest.TestCase):
    def setUp(self):
        access=patch.object(m,"membership",return_value=True)
        self.membership=access.start()
        self.addCleanup(access.stop)
        self.c=b.db_connect(":memory:")
        self.addCleanup(self.c.close)
        self.c.executescript(m.SCHEMA)
        for obj,key,value in [(b.AN,"B",b),(b.ZP,"B",b),(b.AN,"MODE","on"),
                              (b.AN,"EMP_MODE","on"),(b,"ADMIN_IDS",{55})]:
            p=patch.object(obj,key,value)
            p.start()
            self.addCleanup(p.stop)
        self.tg=self.mock(b,"tg")
        self.tg.return_value={"message_id":51}
        self.call=self.mock(m,"call")
        m.put(self.c,"mode","live")

    def mock(self,obj,name):
        p=patch.object(obj,name)
        self.addCleanup(p.stop)
        return p.start()

    def screen(self):
        return self.call.call_args.args[1]

    def click(self,key):
        row=self.c.execute("SELECT dialog FROM mx_people WHERE uid=7").fetchone()
        s=json.loads(row[0])
        self.assertIn(key,s["allowed"])
        token=s["nonce"]+":"+key
        m.process(b,self.c,[7,"message_callback","","","cb",token])
        return token

    def write(self,text):
        m.dialog(b,self.c,7,text=text)

    def test_silent_buttons_and_stale_warning(self):
        m.dialog(b,self.c,7,"home")
        self.call.reset_mock()
        old=self.click("alerts")
        self.assertEqual(self.call.call_args_list[0].args,("/answers?callback_id=cb",{}))
        self.assertIn("Подписок нет",self.screen()["text"])
        self.call.reset_mock()
        m.process(b,self.c,[7,"message_callback","","","old",old])
        self.call.assert_called_once_with("/answers?callback_id=old",{"notification":"Кнопка устарела. Открой /menu."})

    def test_ad(self):
        m.process(b,self.c,[7,"bot_started","salary_ads1","",None,""])
        for key in ["prof=cook","reg=msk","exp=lt1"]:
            self.click(key)
        self.assertIn("Пока мало данных",self.screen()["text"])
        self.assertIn("salary_ads1"," ".join(m.summary(self.c)))
        self.assertFalse(self.c.execute("SELECT 1 FROM users WHERE id=7").fetchone())
        self.click("week")
        self.click("weekly")
        self.assertEqual(self.c.execute("SELECT kind FROM mx_alerts").fetchone()[0],"weekly")

    def test_compare(self):
        m.dialog(b,self.c,7,"salary")
        for key in ["prof=bar","reg=mo","exp=none","compare","unit=shift"]:
            self.click(key)
        for text in ["3500","12","15"]:
            self.write(text)
        self.assertTrue(self.screen()["text"])

    def test_search(self):
        m.dialog(b,self.c,7,"jobs")
        for key in ["prof=cook","place=msk","exp=none","zero","schedule=any","subjobs"]:
            self.click(key)
        m.dialog(b,self.c,7,"alerts")
        self.click("off=jobs")
        self.assertFalse(self.c.execute("SELECT * FROM mx_alerts").fetchone())

    def form(self):
        m.dialog(b,self.c,7,"form")
        for key in ["consent","prof=cook","place=any","exp=none","zero","schedule=any"]:
            self.click(key)
        self.write("Анна")
        self.write("+70000000000")
        return self.click("publish")

    def test_publish_once(self):
        old=self.form()
        m.dialog(b,self.c,7,old)
        rows=self.c.execute("SELECT * FROM anketa WHERE active=1").fetchall()
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["user_id"],-7)
        public=[x.kwargs for x in self.tg.call_args_list if x.kwargs.get("chat_id")==b.AN.CHAT]
        self.assertEqual(len(public),1)
        self.assertNotIn("70000000000",public[0]["text"])
        self.assertNotIn("Анна",public[0]["text"])
        m.dialog(b,self.c,7,"form")
        self.click("remove")
        self.click("delete")
        self.assertFalse(self.c.execute("SELECT * FROM anketa").fetchone())

    def test_contact_routing(self):
        b.AN.applicant_notice(-7,"hello")
        self.assertIn("user_id=7",self.call.call_args.args[0])
        self.tg.assert_not_called()

    def test_pilot(self):
        m.put(self.c,"mode","pilot")
        m.put(self.c,"pilot","7")
        m.process(b,self.c,[8,"bot_started","salary_ad","",None,""])
        self.call.assert_not_called()
        self.form()
        self.assertTrue(self.tg.called)
        self.assertTrue(all(x.kwargs["chat_id"]==55 for x in self.tg.call_args_list))
        self.assertFalse(self.c.execute("SELECT * FROM anketa").fetchone())

    def test_admin_private(self):
        for uid,chat in [(7,7),(55,-1)]:
            m.admin(b,self.c,{"text":"/maxoff","from":{"id":uid},"chat":{"id":chat}})
        self.assertEqual(m.get(self.c,"mode"),"live")
        self.write("/maxoff")
        self.assertEqual(m.get(self.c,"mode"),"live")

    def test_ingest(self):
        upd={"update_type":"message_created","message":{"body":{"mid":"m.1","text":"hello"},"sender":{"user_id":7},"recipient":{"chat_type":"dialog"}}}
        m.ingest(self.c,[upd,upd])
        self.assertEqual(self.c.execute("SELECT count(*) FROM mx_inbox").fetchone()[0],1)
        upd["message"]["recipient"]["chat_type"]="channel"
        self.assertIsNone(m.unpack(upd))

    def test_pilot_entry(self):
        m.put(self.c,"mode","off")
        self.call.side_effect=[{"username":"example_bot"},{"subscriptions":[]},{}]
        with patch.dict(m.os.environ,MAX_BOT_TOKEN="fake",MAX_WEBHOOK_SECRET=""):
            b.handle(self.c,{"message":{"from":{"id":55},"chat":{"id":55},"text":"/maxpilot"}})
        code=m.get(self.c,"invite")
        self.assertTrue(code)
        update={"update_type":"bot_started","user":{"user_id":7},"timestamp":1,"payload":code}
        m.ingest(self.c,[update])
        args=json.loads(self.c.execute("SELECT body FROM mx_inbox").fetchone()[0])
        m.process(b,self.c,args)
        self.assertEqual(m.get(self.c,"pilot"),"7")
        self.assertEqual(m.get(self.c,"invite"),"")
        self.assertIn("Делай Дело",self.screen()["text"])

    def test_employer(self):
        self.form()
        m.dialog(b,self.c,8,"employer")
        for key in ["find","prof=cook","place=any"]:
            s=json.loads(self.c.execute("SELECT dialog FROM mx_people WHERE uid=8").fetchone()[0])
            m.dialog(b,self.c,8,s["nonce"]+":"+key)
        self.assertIn("start=c_",self.screen()["text"])
        self.assertNotIn("70000000000",self.screen()["text"])

    def test_alert_dedup(self):
        self.c.execute("INSERT INTO mx_alerts VALUES(7,'jobs','{}',0)")
        with patch.object(m,"jobs",return_value="job"),patch.object(m.time,"gmtime",return_value=m.time.struct_time((2026,12,28,12,0,0,0,362,0))):
            m.alerts(b,self.c)
            m.alerts(b,self.c)
        self.call.assert_called_once()

    def test_vacancy_detail(self):
        self.c.execute("INSERT INTO posts VALUES(12,1,'Смена <5000','','0')")
        vacancy=dict(message_id=12,date=10,title="Повар",text="Повар")
        with patch.object(b.PB,"match",return_value=([(vacancy,[])],[])),patch.object(b.PB,"place_str",return_value="Москва"),patch.object(b.PB,"salary_str",return_value="4000"):
            m.dialog(b,self.c,7,"jobs")
            for key in ["prof=cook","place=msk","exp=none","zero","schedule=any","view=12"]:
                self.click(key)
        self.assertIn("&lt;5000",self.screen()["text"])
