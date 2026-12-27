import json
import unittest
from unittest.mock import patch
import bot as b
import max_dialogs as m


class Navigation(unittest.TestCase):
    def setUp(self):
        access=patch.object(m,"membership",return_value=True)
        self.membership=access.start()
        self.addCleanup(access.stop)
        self.c=b.db_connect(":memory:")
        self.addCleanup(self.c.close)
        self.c.executescript(m.SCHEMA)
        m.put(self.c,"mode","live")
        for obj,key,value in [(b.AN,"B",b),(b.ZP,"B",b),(b.AN,"MODE","on"),(b.AN,"EMP_MODE","on")]:
            p=patch.object(obj,key,value)
            p.start()
            self.addCleanup(p.stop)
        self.p=patch.object(m,"call",return_value={})
        self.call=self.p.start()
        self.addCleanup(self.p.stop)
        m.dialog(b,self.c,8,"home")

    def state(self):
        return json.loads(self.c.execute("SELECT dialog FROM mx_people WHERE uid=8").fetchone()[0])

    def tap(self,*actions):
        for key in actions:
            s=self.state()
            self.assertIn(key,s["allowed"])
            m.dialog(b,self.c,8,s["nonce"]+":"+key)
        return self.state()

    def write(self,text):
        m.dialog(b,self.c,8,text=text)

    def test_return_and_resume(self):
        self.tap("jobs","prof=cook","place=msk","exp=lt1")
        self.write("4500")
        s=self.tap("schedule=any","back","back")
        self.assertEqual(s["step"],"salary")
        self.write("4800")
        self.tap("schedule=shift","home","salary","prof=bar","home","jobs","resume")
        self.assertEqual(self.state()["salary"],4800)
        self.assertEqual(self.state()["schedule"],"shift")
        self.assertEqual(self.tap("home","salary","resume")["prof"],"bar")
        self.c.execute("UPDATE mx_draft SET saved=0")
        self.assertNotIn("resume",self.tap("home","jobs")["allowed"])

    def test_form(self):
        self.tap("form","consent","prof=bar","place=msk","exp=none","zero","schedule=shift")
        self.write("Анна")
        self.write("+70000000000")
        self.assertEqual(self.tap("back")["step"],"phone")
        self.assertEqual(self.tap("back")["step"],"name")
        self.assertEqual(self.tap("home","form","resume")["step"],"name")
        self.assertFalse(self.c.execute("SELECT * FROM anketa").fetchone())
        data=json.loads(self.c.execute("SELECT data FROM mx_draft").fetchone()[0])
        self.assertFalse({"name","phone"} & data.keys())

    def test_comparison(self):
        self.tap("salary","prof=cook","reg=msk","exp=none","compare","unit=hour")
        self.write("400")
        self.write("10")
        self.write("15")
        self.assertEqual(self.tap("back")["step"],"shifts")
        self.assertEqual(self.tap("back")["step"],"hours")
        self.assertEqual(self.tap("back")["step"],"rate")
        self.tap("back","back","same","back")
        self.assertEqual(self.state()["flow"],"salary")
        self.assertEqual(self.c.execute("SELECT count(*) FROM mx_events WHERE kind='Расчёт'").fetchone()[0],1)

    def test_alert_back(self):
        self.tap("employer","find","prof=bar","place=msk","subemp","back")
        self.assertIn("subemp",self.state()["allowed"])
        self.tap("home","alerts","off=employer","back")
        self.assertFalse(self.c.execute("SELECT * FROM mx_alerts").fetchone())

    def test_lower_max(self):
        m.put(self.c,"menu:8",json.dumps({"mid":"old","created":m.now()}))
        self.call.return_value={"message":{"body":{"mid":"new"}}}
        with patch.object(m.api,"request") as req:
            self.write("/menu")
            self.assertEqual(req.call_args.kwargs["method"],"DELETE")
            self.assertIn("message_id=old",req.call_args.args[0])
            self.assertEqual(json.loads(m.get(self.c,"menu:8"))["mid"],"new")

    def test_lower_tg(self):
        msg={"from":{"id":8},"chat":{"id":8},"message_id":50}
        with patch.object(b,"tg",return_value={"message_id":51}) as tg:
            b.after_input(msg,b.edit,8,49,"next",b.kb([[("Домой","home:start")]]))
            self.assertEqual([x.args[0] for x in tg.call_args_list],["sendMessage","deleteMessage"])
            self.assertEqual(tg.call_args.kwargs["message_id"],49)
        with patch.object(b,"tg",side_effect=b.TgUncertain("timeout")) as tg:
            with self.assertRaises(b.TgUncertain):
                b.after_input(msg,b.edit,8,49,"next",{"buttons":1})
            self.assertEqual(tg.call_count,1)

    def test_only_due_test_cards_are_removed(self):
        import max_check
        with patch.object(m,"now",return_value=1000):
            max_check.temporary(self.c,8,{"message_id":51})
            max_check.temporary(self.c,9,{"message":{"body":{"mid":"mid/a"}}},"max")
            max_check.temporary(self.c,8,{})
        with patch.object(b,"remove_prompt") as tg, patch.object(m.api,"request") as api:
            with patch.object(m,"now",return_value=1899):
                max_check.cleanup(b,self.c)
                tg.assert_not_called()
                api.assert_not_called()
                max_check.temporary(self.c,8,{"message_id":55})
            with patch.object(m,"now",return_value=1900):
                max_check.cleanup(b,self.c)
                max_check.cleanup(b,self.c)
                tg.assert_called_once_with(8,51)
                api.assert_called_once_with(m.api.API+"/messages?message_id=mid%2Fa",None,method="DELETE")
                self.assertEqual(self.c.execute("SELECT mid FROM mx_test_cleanup").fetchone()[0],"55")

    def test_tg_menu_command_no_form(self):
        with patch.object(b,"send") as send:
            b.bottom_menu(self.c,8)
            send.assert_called_once()
            self.assertEqual(send.call_args.args[0],8)
