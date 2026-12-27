import json
import os
import sqlite3
import time
import unittest
from unittest.mock import patch, Mock
import posting as p
import max_delivery as mx


class Dual(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(p.QUEUE_SCHEMA)
        self.db.execute("CREATE TABLE state(key TEXT PRIMARY KEY,value TEXT)")
        for obj in [patch.dict(os.environ, MAX_BOT_TOKEN="test", MAX_CHANNEL_ID="-123"),
                    patch.object(p, "B", Mock(ADMIN_IDS=set())), patch.object(p, "enabled", return_value=True),
                    patch.object(p, "index_tick"), patch.object(p, "sample_final"),
                    patch.object(p, "_after"), patch.object(p, "guard", return_value=True),
                    patch.object(p, "_check_len", return_value=True), patch.object(p, "_set"),
                    patch.object(p, "_markup")]:
            obj.start()
            self.addCleanup(obj.stop)

        p.B.tg.return_value = {"message_id": 45}

    def finish(self):
        for f in list(mx._active.values()):
            f.result(3)
        p.tick(self.db)
        return self.db.execute("SELECT status FROM max_delivery").fetchone()[0]

    @patch.object(mx, "request", return_value={"message":{"body":{"mid":"ok"}}})
    def test_schedule(self, req):
        db = self.db
        db.execute("INSERT INTO post_queue(uid,at,text) VALUES(1,?,'old')", (int(time.time())+600,))
        p.tick(db)
        req.assert_not_called()
        db.execute("UPDATE post_queue SET text='new', at=?", (int(time.time()),))
        p.tick(db)
        self.assertEqual(self.finish(), "done")
        self.assertEqual(json.loads(req.call_args.args[1])["text"], "new")
        req.assert_called_once()
        p.B.tg.assert_called_once()

    @patch.object(mx, "request", side_effect=TimeoutError)
    def test_manual_uncertain(self, req):
        p.publish(self.db, 1, 1, 7, {"text":"hello"})
        self.assertEqual(self.finish(), "uncertain")
        self.assertEqual(self.db.execute("SELECT value FROM state WHERE key=\'mx:post:45\'").fetchone()[0],"manual-1-7")
        p.tick(self.db)
        req.assert_called_once()
        p.B.tg.assert_called_once()

    @patch.object(mx, "request", return_value={"message":{"body":{"mid":"ok"}}})
    @patch.object(p, "download", side_effect=[OSError(), b"photo"])
    @patch.object(mx, "upload", return_value={"photos":{"123":{"token":"cover"}}})
    def test_only_max_retries(self, upload, download, req):
        p.publish(self.db, 1, 1, 9, {"text":"hello","cover":"src","photo":"abc"})
        self.assertEqual(self.finish(), "wait")
        self.db.execute("UPDATE max_delivery SET due=0")
        p.tick(self.db)
        self.assertEqual(self.finish(), "done")
        p.B.tg.assert_called_once()
        req.assert_called_once()

    def test_only_confirmed_errors(self):
        mx.prepare(self.db)
        for status in ("done", "uncertain", "sending", "wait", "error"):
            self.db.execute("INSERT INTO max_delivery VALUES(?, '1','{}',?,1,0,'400')", (status,status))
            self.assertEqual(mx.retry_failed(self.db, status), int(status == "error"))
            self.assertFalse(mx.retry_failed(self.db, status))

    def test_api_reason(self):
        import io
        from urllib.error import HTTPError
        err = HTTPError("url", 400, "", {}, io.BytesIO(b'{"code":"bad","message":"invalid format test"}'))
        with patch.object(mx, "request", side_effect=err):
            self.addCleanup(err.close)
            self.assertEqual(mx.deliver("-1", {"body":{"attachments":[]}, "photo":None}, None),
                             ("error", "400 bad invalid format ***"))

    def test_photo(self):
        for result in [{"photos":{"1":{"token":"ok"}}}, {"token":"ok","extra":3}]:
            self.assertEqual(mx.photo_payload(result), {"token":"ok"})
        with self.assertRaises(ValueError):
            mx.photo_payload({"photos":{}})

    def test_payload_detail(self):
        import io
        from urllib.error import HTTPError
        err = HTTPError("url", 400, "", {}, io.BytesIO(b'{"code":"proto.payload","message":"errors.process.attachment.image.invalid"}'))
        self.addCleanup(err.close)
        with patch.object(mx, "request", side_effect=err):
            self.assertEqual(mx.deliver("-1", {"body":{}, "photo":None}, None),
                             ("error", "400 proto.payload errors.process.attachment.image.invalid"))

    @patch.object(mx, "request", return_value={"message":{"body":{"mid":"ok"}}})
    def test_old_silent_channel_job(self, req):
        job = {"body":{"text":"old","notify":False}, "photo":None}
        self.assertEqual(mx.deliver("-1", job, None), ("done","ok"))
        self.assertNotIn("notify", json.loads(req.call_args.args[1]))

    @patch.object(mx, "request", return_value={"message":{"body":{"mid":"ok"}}})
    def test_silent_telegram_only(self, req):
        p.publish(self.db, 1, 1, 8, {"text":"hello", "silent":True})
        self.assertEqual(self.finish(), "done")
        self.assertNotIn("notify", json.loads(req.call_args.args[1]))
        self.assertTrue(p.B.tg.call_args.kwargs["disable_notification"])

    def test_max_footer(self):
        p.B.BOT_USERNAME = "delaidelo24bot"
        body = {"text": p.vacancy_footer()}
        mx.placement_links(body)
        self.assertIn('href="https://max.ru/u/f9LHodD0cOJa2X3FkCZFdtSm9WNdEhfAhYIcLBftdOsDv7hVrxGX3hVvAB8"', body["text"])
        self.assertIn("t.me/delaidelo24bot?start=anketa", body["text"])
        self.assertIn("t.me/delaidelojob?direct", p.vacancy_footer())

    def test_legacy_and_keyboard(self):
        button = {"type":"link","url":"https://t.me/delaidelojob?direct"}
        body = {"text":"💼 Разместить вакансию: t.me/delaidelojob?direct",
                "attachments":[{"type":"inline_keyboard","payload":{"buttons":[[button]]}}]}
        mx.placement_links(body)
        self.assertEqual(body["text"], "💼 Разместить вакансию: " + mx.PLACEMENT_URL)
        self.assertEqual(button["url"], mx.PLACEMENT_URL)
