import json
import time
import unittest
from unittest.mock import patch
import bot as b
import max_dialogs as m
import employer_max as em


class EmployerFlow(unittest.TestCase):
    def setUp(self):
        self.c=b.db_connect(":memory:")
        self.addCleanup(self.c.close)
        self.c.executescript(m.SCHEMA)
        m.put(self.c,"mode","live")
        self.ts=int(time.time())
        for obj,key,value in [(b.AN,"B",b),(b.AN,"MODE","on"),(b.AN,"EMP_MODE","on"),(b,"ADMIN_IDS",{55})]:
            p=patch.object(obj,key,value)
            p.start()
            self.addCleanup(p.stop)
        self.tg=self.mock(b,"send")
        self.edit=self.mock(b,"edit")
        self.mock(b,"tg")
        self.mock(m,"membership").return_value=True
        self.send=self.mock(m,"send")
        self.send.return_value={}
        self.mock(m,"now").return_value=self.ts

    def mock(self,obj,name):
        p=patch.object(obj,name)
        self.addCleanup(p.stop)
        return p.start()

    def profiles(self,n,city="msk",prof="barista"):
        for i in range(n):
            data=dict(prof=prof,place=city,exp="1to3",salary=4000,sched="52",name="Тест",
                      about="Кофе "*35+"Латте",phone="+70000000000")
            self.c.execute("INSERT INTO anketa(user_id,data,created) VALUES(?,?,?)",
                           (100+i,json.dumps(data),self.ts-i-1))
        self.c.commit()

    def dialog(self):
        return json.loads(self.c.execute("SELECT dialog FROM mx_people WHERE uid=7").fetchone()[0])

    def click(self,*keys):
        for key in keys:
            if key!="employer":
                s=self.dialog()
                self.assertIn(key,s["allowed"])
                key=s["nonce"]+":"+key
            m.dialog(b,self.c,7,key)
        return self.send.call_args.args[1]

    def tg_click(self,*keys):
        for key in keys:
            b.AN.emp_callback(self.c,7,7,123,"ae:"+key)
        return self.edit.call_args.args[2]

    def test_tg(self):
        self.profiles(10)
        self.assertIn("Страница 1 из 2",self.tg_click("all"))
        self.assertIn("№10",self.tg_click("page:1"))
        full=self.tg_click("view:10")
        self.assertIn("Латте",full)
        self.assertNotIn("+700",full)
        self.assertIn("найдено 0",self.tg_click("filters","filter:budget","budget:3000"))
        self.assertIn("найдено 10",self.tg_click("reset","experience:1to3","hours:52"))
        self.tg_click("on","new","p:cook","w:msk","on")
        self.assertEqual(len(b.AN.emp_saved(self.c,7)),2)
        self.tg_click("off")
        self.assertEqual(len(b.AN.emp_saved(self.c,7)),1)
        self.assertTrue(b.AN.emp_matches({"prof":"barista","exp":"1to3","sched":"52"},b.AN.emp_saved(self.c,7)[0]))

    def test_max_pages_filters_and_city(self):
        self.profiles(10,"Клин")
        self.assertIn("бесплатно",self.click("employer"))
        self.click("find","prof=barista","ecity")
        m.dialog(b,self.c,7,text="Клинский район")
        self.assertIn("№5",self.click("epage=1"))
        self.assertIn("№10",self.click("epage=2"))
        self.assertIn("найдено 0",self.click("efilters","efilter=budget","eset=budget=3000"))
        self.assertIn("найдено 10",self.click("efilters","ereset"))
        self.click("subemp","esubs","find","prof=cook","place=any","subemp")
        data=em.saved(self.c,7)
        self.assertEqual([x["place"] for x in data["queries"]],["Клин","any"])
        self.click("esubs","edrop="+b.AN.emp_key(data["queries"][0]))
        self.assertEqual(len(em.saved(self.c,7)["queries"]),1)

    def test_max_contact(self):
        self.profiles(2)
        text=self.click("employer","eall","ecard=1")
        self.assertIn("Латте",text)
        self.assertNotIn("+700",text)
        self.click("econtact=1")
        m.dialog(b,self.c,7,text="Кофейня")
        self.assertIn("+700",self.send.call_args.args[1])
        self.assertNotIn("+700",json.dumps(self.dialog()))
        self.assertEqual(self.tg.call_args_list[0].args[0],100)
        self.click("back","back","ecard=2","econtact=2")
        self.c.execute("DELETE FROM anketa WHERE id=2")
        m.dialog(b,self.c,7,text="Кофейня")
        self.assertNotIn("+700",self.send.call_args.args[1])
        self.assertEqual(self.c.execute("SELECT count(*) FROM anketa_req").fetchone()[0],1)

    def test_limit(self):
        self.profiles(1)
        self.c.executemany("INSERT INTO anketa_req VALUES(?,1,-7,'Кофейня')",[(self.ts,)]*5)
        self.click("employer","eall","ecard=1","econtact=1")
        m.dialog(b,self.c,7,text="Кофейня")
        self.assertNotIn("+700",self.send.call_args.args[1])
        self.assertIn("24 часа",self.send.call_args.args[1])

    def test_batch(self):
        self.click("employer","eall","subemp","esubs","find","prof=barista","place=msk","subemp")
        self.profiles(10)
        self.send.reset_mock()
        with patch.object(m.time,"gmtime",return_value=time.struct_time((2026,12,28,12,0,0,0,362,0))):
            for i in range(1,5):
                m.now.return_value=self.ts+901*i
                m.alerts(b,self.c)
        messages=[x.args[1] for x in self.send.call_args_list]
        self.assertEqual([x.count("№") for x in messages],[4,4,2])
        for i in range(1,11):
            self.assertEqual("".join(messages).count(f"№{i} ·"),1)

    def test_existing_subscriptions(self):
        old=json.dumps(dict(prof="barista",place="msk"))
        self.c.execute("INSERT INTO emp_subs(user_id,query) VALUES(7,?)",(old,))
        self.c.execute("INSERT INTO mx_alerts VALUES(7,'employer',?,?)",(old,self.ts-1100))
        self.profiles(2)
        self.tg_click("new","p:cook","w:msk","on")
        self.assertIn(json.loads(old),b.AN.emp_saved(self.c,7))
        self.click("employer","find","prof=cook","place=msk","subemp")
        self.assertIn(json.loads(old),em.saved(self.c,7)["queries"])
        self.profiles(1,prof="cook")
        with patch.object(m.time,"gmtime",return_value=time.struct_time((2026,12,28,12,0,0,0,362,0))):
            m.alerts(b,self.c)
        self.assertEqual(self.send.call_args.args[1].count("№"),3)
        m.dialog(b,self.c,7,"alerts")
        self.assertIn("Бариста",self.click("esubs"))

    def test_skips_withdrawn_while_pending(self):
        self.click("employer","eall","subemp")
        self.profiles(6)
        with patch.object(m.time,"gmtime",return_value=time.struct_time((2026,12,28,12,0,0,0,362,0))):
            m.now.return_value=self.ts+950
            m.alerts(b,self.c)
            self.c.execute("DELETE FROM anketa WHERE id=5")
            m.now.return_value=self.ts+1900
            m.alerts(b,self.c)
        self.assertNotIn("№5",self.send.call_args.args[1])
        self.assertIn("№6",self.send.call_args.args[1])

    def test_alert_opens_only_delivered_card(self):
        self.profiles(2)
        m.track_cards(self.c,7,"notif",self.ts,[(dict(id=1),None)],[("Анкета","candidate:1")])
        m.process(b,self.c,[7,"message_callback","","","cb","candidate:2"])
        self.assertIn("устарела",self.send.call_args.args[1])
        m.process(b,self.c,[7,"message_callback","","","cb2","candidate:1"])
        self.assertIn("Латте",self.send.call_args.args[1])
        self.assertNotIn("+700",self.send.call_args.args[1])
        self.assertIn("econtact=1",self.dialog()["allowed"])

    def test_old_profile_contact(self):
        self.profiles(1)
        self.c.execute("UPDATE anketa SET created=?",(self.ts-31*86400,))
        b.AN.req_start(self.c,7,7,1)
        self.assertFalse(b.AN.st_get(self.c,"ac:7"))
        self.assertIn("недоступна",self.tg.call_args.args[1])
