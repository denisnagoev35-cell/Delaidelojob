import json
import unittest
from unittest.mock import patch
import bot as b
import max_dialogs as m
import max_check


class Journey(unittest.TestCase):
    def setUp(self):
        access=patch.object(m,"membership",return_value=True)
        self.membership=access.start()
        self.addCleanup(access.stop)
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
        self.labels=[x["text"] for row in data["attachments"][0]["payload"]["buttons"] for x in row]
        self.links=[x["url"] for row in data["attachments"][0]["payload"]["buttons"] for x in row if x["type"]=="link"]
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

    def test_salary_period(self):
        with patch.object(b.ZP,"pick",return_value=("3 000–4 000 ₽ за смену","Москва · за 60 дней · вакансий: 6")):
            self.update("bot_started",user={"user_id":7},payload="salary_ya_direct")
            self.steps("prof=kalyan","reg=msk","exp=lt1")
            self.assertIn("3 000–4 000 ₽",self.text)
            self.assertIn("60 дней",self.text)

    def test_ad_to_form(self):
        self.update("bot_started",user={"user_id":7},payload="salary_ya_direct")
        self.steps("prof=kalyan","reg=msk","exp=lt1")
        self.assertIn("без разбивки по опыту",self.text)
        self.steps("same","!5000","schedule=any","view=1")
        self.assertIn("Кальянщик",self.text)
        self.steps("schedule=any","subjobs","home")
        self.assertIn("📝 Создать анкету",self.labels)
        self.steps("form","consent","prof=kalyan","place=msk","exp=lt1","!5000","schedule=shift","!/menu","form","resume","!Анна","!123")
        self.assertNotIn("publish",self.buttons)
        self.steps("!+70000000000","publish")
        self.assertIn("опубликована",self.text)
        posts=[x.kwargs["text"] for x in self.tg.call_args_list if x.kwargs.get("chat_id")==b.AN.CHAT]
        self.assertEqual(len(posts),1)
        self.assertNotIn("Анна",posts[0])
        self.assertNotIn("70000000000",posts[0])
        self.assertEqual(self.c.execute("SELECT stage FROM mx_salary_steps WHERE uid=7").fetchone()[0],4)
        self.assertEqual(self.c.execute("SELECT source FROM mx_people WHERE uid=7").fetchone()[0],"salary_ya_direct")
        self.assertEqual([x[0] for x in self.c.execute("SELECT kind FROM mx_events WHERE uid=7 ORDER BY rowid")],["Расчёт","Подбор","Анкета"])
        self.steps("home")
        self.assertIn("📝 Управлять анкетой",self.labels)
        self.steps("form","remove","delete","home")
        self.assertIn("📝 Создать анкету",self.labels)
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
            self.assertIn("без разбивки по опыту",self.text)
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

    def test_channel_gate(self):
        self.membership.return_value=False
        self.steps("!/start salary_ya_direct","prof=kalyan","reg=msk","exp=lt1")
        # Free salary calculation records the initial status but never requires a subscription.
        self.membership.assert_called_once_with(7)
        for key in ("compare","week","same"):
            self.steps(key)
            self.assertEqual(set(self.buttons),{"home","result","retry"})
            self.steps("result")
            self.assertIn("без разбивки по опыту",self.text)
        self.steps("compare")
        self.membership.return_value=None
        self.steps("retry")
        self.assertIn("Не удалось",self.text)
        self.membership.return_value=True
        self.steps("retry")
        self.assertIn("unit=shift",self.buttons)
        self.assertFalse(self.c.execute("SELECT * FROM mx_wait").fetchall())
        self.membership.return_value=False
        self.steps("unit=shift")
        self.assertIn("retry",self.buttons)
        self.steps("home","form","consent","prof=kalyan","place=msk","exp=lt1","!5000","schedule=shift","!Анна","!+70000000000","publish")
        self.assertIn("опубликована",self.text)
        self.steps("home","employer","find","prof=kalyan","place=msk","subemp")
        self.assertIn("retry",self.buttons)
        self.assertFalse(self.c.execute("SELECT 1 FROM mx_alerts WHERE uid=7").fetchone())

    @patch.dict(m.os.environ,MAX_CHANNEL_ID="-123",MAX_CHANNEL_URL="")
    def test_link_and_free_optout(self):
        self.membership.return_value=False
        original=m.call
        with patch.object(m,"call",side_effect=lambda path,data=None: {"link":"https://max.ru/example"} if path=="/chats/-123" else original(path,data)):
            self.steps("!/start jobs_site")
            self.assertEqual(self.links,["https://max.ru/example"])
        self.c.execute("INSERT INTO mx_alerts VALUES(7,'jobs','{}',0)")
        self.steps("home","alerts","off=jobs")
        self.assertFalse(self.c.execute("SELECT 1 FROM mx_alerts WHERE uid=7").fetchone())

    def test_auto_resume_and_cancel(self):
        self.membership.return_value=False
        self.steps("!/start jobs_pin")
        self.assertIn("retry",self.buttons)
        def poll():
            self.c.execute("UPDATE mx_wait SET due=0")
            m.check_waiting(b,self.c)
        poll()
        self.assertIn("retry",self.buttons)
        self.membership.return_value=True
        poll()
        self.assertIn("prof=kalyan",self.buttons)
        self.steps("prof=kalyan","place=msk","exp=lt1","!5000")
        self.membership.return_value=False
        self.steps("schedule=any")
        self.assertIn("retry",self.buttons)
        self.membership.return_value=True
        poll()
        self.assertIn("view=1",self.buttons)
        self.membership.return_value=False
        self.steps("subjobs","home")
        self.membership.return_value=True
        poll()
        self.assertIn("salary",self.buttons)
        self.assertFalse(self.c.execute("SELECT 1 FROM mx_alerts WHERE uid=7").fetchone())

    def test_not_subscribed_alerts(self):
        self.membership.return_value=False
        with patch.object(m.time,"gmtime",return_value=m.time.struct_time((2026,12,28,12,0,0,0,362,0))), patch.object(m,"send") as send:
            m.alerts(b,self.c)
            self.membership.assert_called()
            send.assert_not_called()
        self.steps("!/start jobs_pin")
        self.c.execute("UPDATE mx_wait SET expires=0,due=0")
        self.membership.return_value=True
        m.check_waiting(b,self.c)
        self.assertIn("retry",self.buttons)
        self.assertFalse(self.c.execute("SELECT * FROM mx_wait").fetchall())


class ChannelApi(unittest.TestCase):
    @patch.dict(m.os.environ,MAX_CHANNEL_ID="-123")
    @patch.object(m,"call")
    def test_members(self,call):
        call.return_value={"members":[{"user_id":7}]}
        self.assertIs(m.membership(7),True)
        call.assert_called_with("/chats/-123/members?user_ids=7")
        call.return_value={"members":[]}
        self.assertIs(m.membership(7),False)
        call.return_value={"members":[{"user_id":77}]}
        self.assertIsNone(m.membership(7))
        call.side_effect=TimeoutError()
        self.assertIsNone(m.membership(7))
