import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import bot as b
import max_dialogs as mx


class Menu(unittest.TestCase):
    def setUp(self):
        self.c=b.db_connect(":memory:")
        self.addCleanup(self.c.close)
        self.c.executescript(mx.SCHEMA)
        p=patch.object(mx.api,"request")
        self.req=p.start()
        self.addCleanup(p.stop)
        self.sent={"message":{"body":{"mid":"mid.abc"}}}

    def test_edit_across_steps(self):
        self.req.side_effect=[self.sent,{"success":True},{"success":True}]
        mx.dialog(b,self.c,7,"home")
        with patch.object(mx.time,"sleep"):
            mx.dialog(b,self.c,7,"salary")
            mx.dialog(b,self.c,7,"home")
        for call in self.req.call_args_list[1:]:
            self.assertIn("message_id=mid.abc",call.args[0])
            self.assertEqual(call.kwargs["method"],"PUT")
            self.assertTrue(json.loads(call.args[1])["attachments"])
        self.assertIn("Кем хочешь",json.loads(self.req.call_args_list[1].args[1])["text"])

    def test_deleted(self):
        self.req.side_effect=[self.sent,HTTPError("",404,"",{},io.BytesIO()),{"message":{"body":{"mid":"new"}}}]
        mx.dialog(b,self.c,7,"home")
        mx.dialog(b,self.c,7,"jobs")
        self.assertEqual(json.loads(mx.get(self.c,"menu:7"))["mid"],"new")

    def test_expired_and_separate_notifications(self):
        mx.put(self.c,"menu:7",json.dumps({"mid":"old","created":mx.now()-604801}))
        self.req.return_value=self.sent
        mx.dialog(b,self.c,7,"home")
        mx.send(7,"Новая вакансия",[mx.HOME])
        mx.dialog(b,self.c,8,"home")
        self.assertTrue(all("user_id=" in call.args[0] for call in self.req.call_args_list))

    def test_timeout_does_not_duplicate(self):
        self.req.side_effect=[self.sent,TimeoutError()]
        mx.dialog(b,self.c,7,"home")
        with self.assertRaises(TimeoutError):
            mx.dialog(b,self.c,7,"jobs")
        self.assertEqual(self.req.call_count,2)
