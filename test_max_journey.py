import json
import unittest
from unittest.mock import patch
import bot as b
import max_dialogs as m
import max_check


class Journey(unittest.TestCase):
    def setUp(self):
        self.c=b.db_connect(":memory:")
        self.addCleanup(self.c.close)
        max_check.seed(b,self.c,88,m.now())
        m.put(self.c,"mode","live")
        self.count=0
        self.buttons={}
        for obj,key,value in [(b.AN,"B",b),(b.ZP,"B",b),(b.AN,"MODE","on"),(b.AN,"EMP_MODE","on"),
                              (m,"call",self.send),(m.api,"request",self.request),(m.time,"sleep",lambda _:None)]:
            p=patch.object(obj,key,value)
            p.start()
            self.addCleanup(p.stop)
        p=patch.object(b,"tg",return_value={"message_id":51})
        self.tg=p.start()
        self.addCleanup(p.stop)

    def render(self,data):
        self.text=data["text"]
        self.buttons={x["payload"].split(":")[-1]:x["payload"] for row in data["attachments"][0]["payload"]["buttons"] for x in row if x["type"]=="callback"}

    def send(self,path,data):
        if path.startswith("/messages?"):
            self.render(data)
            return {"message":{"body":{"mid":str(self.count)}}}
        return {}

    def request(self,url,body,method):
        if method=="PUT":
            self.render(json.loads(body))
        return {"success":True}

    def update(self,kind,**kwargs):
        self.count+=1
        event=dict(update_type=kind,timestamp=self.count,**kwargs)
        m.ingest(self.c,[event,event])
        rows=self.c.execute("SELECT id,body FROM mx_inbox").fetchall()
        self.assertEqual(len(rows),1)
        key,raw=rows[0]
        self.c.execute("DELETE FROM mx_inbox WHERE id=?",(key,))
        self.c.execute("INSERT INTO mx_seen VALUES(?,?)",(key,m.now()))
        m.process(b,self.c,json.loads(raw))

    def steps(self,*items):
        for item in items:
            msg=dict(recipient={"chat_type":"dialog"})
            if item.startswith("!"):
                msg.update(sender={"user_id":7},body={"text":item[1:],"mid":str(self.count)})
                self.update("message_created",message=msg)
            else:
                self.assertIn(item,self.buttons,self.text)
                self.update("message_callback",message=msg,callback=dict(user={"user_id":7},callback_id=str(self.count),payload=self.buttons[item]))

    def test_start_command(self):
        for tag,flow in [("salary_ya_direct","salary"),("anketa_post","form"),("jobs_pin","jobs"),("kandidaty_pin","employer"),("other",None),("",None)]:
            with self.subTest(tag=tag):
                self.steps("!/start "+tag)
                state=json.loads(self.c.execute("SELECT dialog FROM mx_people WHERE uid=7").fetchone()[0])
                self.assertEqual(state.get("flow"),flow)
                self.assertIn("prof=kalyan" if flow in ("salary","jobs") else "consent" if flow=="form" else "find" if flow=="employer" else "salary",self.buttons)

    def test_ad_to_form(self):
        self.update("bot_started",user={"user_id":7},payload="salary_ya_direct")
        self.steps("prof=kalyan","reg=msk","exp=lt1")
        self.assertIn("₽",self.text)
        self.steps("same","!5000","schedule=any","view=1")
        self.assertIn("Кальянщик",self.text)
        self.steps("schedule=any","subjobs","home","form","consent","prof=kalyan","place=msk","exp=lt1","!5000","schedule=shift","!/menu","form","resume","!Анна","!123")
        self.assertNotIn("publish",self.buttons)
        self.steps("!+70000000000","publish")
        self.assertIn("опубликована",self.text)
        posts=[x.kwargs["text"] for x in self.tg.call_args_list if x.kwargs.get("chat_id")==b.AN.CHAT]
        self.assertEqual(len(posts),1)
        self.assertNotIn("Анна",posts[0])
        self.assertNotIn("70000000000",posts[0])
        self.assertEqual(self.c.execute("SELECT source FROM mx_people WHERE uid=7").fetchone()[0],"salary_ya_direct")
        self.assertEqual([x[0] for x in self.c.execute("SELECT kind FROM mx_events WHERE uid=7 ORDER BY rowid")],["Расчёт","Подбор","Анкета"])
        self.steps("home","form","remove","delete")
        self.assertFalse(self.c.execute("SELECT 1 FROM anketa WHERE user_id=-7").fetchone())

    def test_salary_campaign_screens(self):
        for tag in ("salary_ya_direct","salary_tgads","salary_ads1"):
            self.update("bot_started",user={"user_id":7},payload=tag)
            self.assertIn("Узнай, сколько",self.text)
            self.assertIn("prof=kalyan",self.buttons)
            self.steps("prof=kalyan")
            self.assertIn("планируешь работать",self.text)
            self.steps("back")
            self.assertIn("Узнай, сколько",self.text)
            self.assertEqual(set(self.buttons),{"prof="+key for key in b.T.PROFESSIONS})
            self.steps("prof=kalyan")
            self.assertEqual(set(self.buttons),{"reg="+key for key in b.T.REGIONS}|{"back"})
            self.steps("reg=msk")
            self.assertEqual(set(self.buttons),{"exp="+key for key in b.T.EXPERIENCE}|{"back"})
            self.steps("back","reg=msk","exp=lt1")
            self.assertIn("₽",self.text)
            self.assertTrue({"compare","same","home"} <= set(self.buttons))
            self.steps("home","salary")
            self.assertTrue({"resume","home"} <= set(self.buttons))
            self.assertEqual(self.text,"Кем хочешь работать?")
            self.steps("prof=kalyan")
            self.assertEqual(self.text,"Где работаешь?")
        for tag in ("salary_pin","salary_site"):
            self.steps("!/start "+tag)
            self.assertEqual(self.text,"Кем хочешь работать?")
        self.steps("!/start salary_ya_direct")
        self.assertIn("Узнай, сколько",self.text)

    def test_compare_to_jobs(self):
        self.steps("!/start salary_tgads","prof=kalyan","reg=msk","exp=lt1")
        self.assertTrue(self.text.startswith("💰"))
        self.assertIn("Кальянщик",self.text)
        with patch.object(b.RC,"current",return_value={"test":1}), patch.object(b.RC,"report",return_value=("Твоя ставка и рынок",)):
            self.steps("compare","unit=shift","!4000","!12","!15")
            self.assertIn("Твоя ставка и рынок",self.text)
            self.assertTrue({"same","home"} <= set(self.buttons))
            self.steps("same","back","same","!5000","schedule=any","view=1")
            self.assertIn("Кальянщик",self.text)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM mx_events WHERE kind='Сравнение'").fetchone()[0],1)
