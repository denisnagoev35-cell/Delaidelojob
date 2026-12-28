import sqlite3
import unittest
from unittest.mock import patch, Mock

import posting as p


class ManualCover(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE state(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE post_queue(id INTEGER PRIMARY KEY, text TEXT, at INTEGER,
                                    file_id TEXT, status TEXT, draft TEXT);
            INSERT INTO post_queue VALUES(4,'Vacancy',12345,'old','wait','{}');
        """)
        self.msg = {"from": {"id": 7}, "chat": {"id": 7},
                    "photo": [{"file_id": "small"}, {"file_id": "large"}]}
        for key in ("allowed", "enabled", "preview", "queue_one", "B", "make_cover"):
            obj = patch.object(p, key, Mock(), create=True)
            obj.start()
            self.addCleanup(obj.stop)
        self.addCleanup(p._cover_uploads.pop, 7, None)

    def click(self, data):
        p.callback(self.db, 7, 7, 11, data)

    def row(self):
        return self.db.execute("SELECT * FROM post_queue").fetchone()

    def test_draft(self):
        p._set(self.db, 7, dict(text="Vacancy", preview_mid=11, cover="gen",
                                gen_src="original", gen_fid="generated"))
        self.click("po:upload")
        p.on_message(self.db, self.msg)
        d = p._get(self.db, 7)
        self.assertEqual(p._cover_file(self.db, d), "large")
        self.assertEqual(d["text"], "Vacancy")
        p.refresh_cover(self.db, 7, 7)
        p.make_cover.assert_not_called()
        p.preview.assert_called_once()

    def test_queue(self):
        self.click("po:upload:4")
        p.on_message(self.db, dict(self.msg, caption="wrong"))
        self.assertEqual(self.row()["file_id"], "old")
        p.on_message(self.db, self.msg)
        self.assertEqual(tuple(self.row()), (4, "Vacancy", 12345, "large", "wait", "{}"))
        p.queue_one.assert_called_once()
        p.make_cover.assert_not_called()

    def test_stale(self):
        for change in ("status='sending'", "text='updated'", "at=456", "file_id='other'"):
            self.db.execute("UPDATE post_queue SET status='wait'")
            self.click("po:upload:4")
            self.db.execute("UPDATE post_queue SET " + change)
            p.on_message(self.db, self.msg)
            self.assertNotEqual(self.row()["file_id"], "large")

    def test_cancel_and_limit(self):
        self.click("po:upload:4")
        self.click("po:qone:4")
        self.assertNotIn(7, p._cover_uploads)
        self.db.execute("UPDATE post_queue SET text=?", ("x" * (p.CAPTION_MAX + 1),))
        self.click("po:upload:4")
        self.assertNotIn(7, p._cover_uploads)
