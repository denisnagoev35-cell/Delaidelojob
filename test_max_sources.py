import unittest
from unittest.mock import patch
import bot as b
import max_dialogs as mx
import max_delivery as out


class Links(unittest.TestCase):
    def setUp(self):
        self.c=b.db_connect(":memory:")
        self.addCleanup(self.c.close)
        mx.put(self.c,"mode","live")
        with patch.object(mx,"call",return_value={"username":"test_bot"}):
            self.root=mx.refresh_link(b,self.c)

    @patch.dict(out.os.environ,ANKETA_MODE="on")
    def test_footer(self):
        old=f"https://t.me/{b.BOT_USERNAME.lstrip('@')}?start=anketa"
        body={"text":f'<a href="{old}">Оставить анкету</a>'}
        out.form_link(self.c,body)
        self.assertIn(self.root+"anketa_post",body["text"])
        mx.put(self.c,"mode","pilot")
        body={"text":f'<a href="{old}">Оставить анкету</a>'}
        out.form_link(self.c,body)
        self.assertIn(old,body["text"])

    @patch.object(mx,"dialog")
    def test_sources(self,dialog):
        for tag,action in [("anketa_post","form"),("salary_ya_direct","salary"),("jobs_pin","jobs"),("kandidaty_pin","employer")]:
            mx.process(b,self.c,[11,"bot_started",tag,"",None,""])
            dialog.assert_called_with(b,self.c,11,action,"",tag)

    @patch.object(b,"send")
    @patch.object(mx,"call",return_value={"username":"test_bot"})
    @patch.object(b.AN,"MODE","on")
    @patch.object(b.AN,"EMP_MODE","on")
    def test_private_pin(self,call,send):
        mx.links(b,self.c,123)
        pin,ads=send.call_args_list
        self.assertEqual(pin.args[0],123)
        self.assertIn(self.root+"anketa_pin",pin.args[1])
        self.assertIn(out.PLACEMENT_URL,pin.args[1])
        self.assertIn(self.root+"salary_ya_direct",ads.args[1])
