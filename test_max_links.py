import unittest
from unittest.mock import patch
import bot as b
import max_dialogs as mx
import max_delivery as out


class NativeLinks(unittest.TestCase):
    def setUp(self):
        self.c=b.db_connect(":memory:")
        self.addCleanup(self.c.close)
        self.c.executescript(b.PO.QUEUE_SCHEMA)
        out.prepare(self.c)

    def test_existing_schedule(self):
        self.c.execute("INSERT INTO post_queue(id,message_id,status) VALUES(210,321,'done')")
        self.c.execute("INSERT INTO max_delivery(id,status,result) VALUES('queue-210','done','mid.1')")
        url="https://max.ru/example/123"
        with patch.object(mx,"call",return_value={"url":url,"body":{"mid":"mid.1"}}) as get:
            self.assertEqual(mx.post_url(self.c,321),url)
            self.assertEqual(mx.post_url(self.c,321),url)
            get.assert_called_once_with("/messages/mid.1")

    def test_manual(self):
        mx.put(self.c,"post:34","manual-6-4")
        mx.put(self.c,"url:manual-6-4","https://max.ru/example/14")
        self.assertEqual(mx.post_url(self.c,34),"https://max.ru/example/14")
        self.assertIsNone(mx.post_url(self.c,35))
        self.assertFalse(out.valid_url("https://max.ru.example.com/14"))

    def test_regions(self):
        for reg,expected in [("msk","с Москвой"),("mo","с Московской областью")]:
            result=b.RC.report(dict(reg=reg,prof="bar",exp="none",unit="shift",hours=12,shifts=10,rate=4000),None)[0]
            self.assertIn("Сравнение "+expected,result)
            self.assertNotIn("month",result)
