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
        p.tick(self.db)
        req.assert_called_once()
        p.B.tg.assert_called_once()

    @patch.object(mx, "request", return_value={"message":{"body":{"mid":"ok"}}})
    @patch.object(p, "download", side_effect=[OSError(), b"photo"])
    @patch.object(mx, "upload", return_value={"photos":{}})
    def test_only_max_retries(self, upload, download, req):
        p.publish(self.db, 1, 1, 9, {"text":"hello","cover":"src","photo":"abc"})
        self.assertEqual(self.finish(), "wait")
        self.db.execute("UPDATE max_delivery SET due=0")
        p.tick(self.db)
        self.assertEqual(self.finish(), "done")
        p.B.tg.assert_called_once()
        req.assert_called_once()
