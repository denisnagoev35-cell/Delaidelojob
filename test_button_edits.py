"""Editor regression tests with an in-memory queue and Telegram doubles."""
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import bot
import invite
import posting as p


class ButtonEdits(unittest.TestCase):
    def setUp(self):
        self.db = bot.db_connect(":memory:")
        self.addCleanup(self.db.close)
        p.init(bot)
        invite.init(bot)
        for obj, attr, value in [(bot, "ADMIN_IDS", {1, 2}), (bot, "CHANNEL", "@example"),
                                 (p, "MODE", "on"), (p, "_qcols", set()), (p, "_button_edits", {}),
                                 (invite, "MODE", "on")]:
            ctx = patch.object(obj, attr, value)
            ctx.start()
            self.addCleanup(ctx.stop)
        for obj, attr in [(bot, "tg"), (bot, "send"), (bot, "edit"), (p, "_after")]:
            ctx = patch.object(obj, attr)
            setattr(self, attr, ctx.start())
            self.addCleanup(ctx.stop)
        self.tg.return_value = {"message_id": 45, "chat": {"username": "example"}}
        self.base = {"from": {"id": 1}, "chat": {"id": 1}}
        self.msg = dict(self.base, message_id=10, text="Заголовок", entities=[dict(type="bold", offset=0, length=9)])

    def pick(self, kind):
        p.start(self.db, self.msg, force=True)
        self.tap("po:mode_button:10")
        data = "po:button_pick:10:" + kind
        self.assertIn(data, str(self.edit.call_args))
        self.tap(data)

    def tap(self, data, mid=45, uid=1):
        p.callback(self.db, uid, uid, mid, data)

    def row(self):
        return self.db.execute("SELECT * FROM post_queue").fetchone()

    def control(self, action, queue=False):
        d = p._queued_draft(self.row()) if queue else p._get(self.db, 1)
        for row in p._edit_rows(d, self.row()["id"] if queue else 0):
            for _, data in row:
                if data.endswith(":" + action):
                    return data
        self.fail(action)

    def write(self, **kw):
        self.assertTrue(p.on_message(self.db, dict(self.base, **kw)))

    def schedule(self):
        p.set_time(self.db, 1, 1, "d", int(time.time()) + 3600)

    def test_share_only_in_channel(self):
        self.pick("share")
        d = p._get(self.db, 1)
        self.assertNotIn("button", d)
        self.tg.reset_mock()
        p._publish_original(self.db, d)
        rows = self.tg.call_args.kwargs["reply_markup"]["inline_keyboard"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0]["text"], p.SHARE_LABEL)
        self.assertEqual(parse_qs(urlsplit(rows[0][0]["url"]).query)["url"], ["https://t.me/example/45"])
        self.assertEqual(self.tg.call_count, 2)
        self.assertFalse(invite.published_post(self.db, 45))

    def test_custom_with_share_and_photo(self):
        self.pick("custom")
        self.write(text="Проверить\nhttps://t.me/example_bot?start=test")
        self.tap(self.control("toggle"))
        self.tap("po:original_cover")
        self.write(photo=[{"file_id": "cover"}])
        self.tap(self.control("text"))
        entities = [{"type": "bold", "offset": 3, "length": 3}]
        self.write(text="💰 Три", entities=entities)
        d = p._get(self.db, 1)
        self.assertEqual(d["original"], "💰 Три")
        self.assertEqual(d["original_entities"], entities)
        self.assertEqual(d["text"], "💰 <b>Три</b>")
        self.assertEqual(d["original_photo"], "cover")
        self.assertTrue(d["share_post"])
        self.assertIn("start=test", d["button"][1])
        self.tap(self.control("toggle"))
        self.assertFalse(p._get(self.db, 1)["share_post"])

    def test_invalid_length_retry_and_cancel(self):
        self.pick("bot")
        self.tap("po:original_cover")
        self.write(photo=[{"file_id": "photo"}])
        self.tap(self.control("text"))
        self.write(text="я" * 1025)
        self.assertEqual(p._get(self.db, 1)["original"], self.msg["text"])
        self.write(text="Ок")
        self.tap(self.control("text"))
        self.tap(self.send.call_args.args[2]["inline_keyboard"][0][0]["callback_data"])
        self.assertNotIn(1, p._button_edits)
        self.assertEqual(p._get(self.db, 1)["original"], "Ок")

    def test_sound_preview_and_new_post(self):
        self.send.return_value = {"message_id": 45}
        p._set(self.db, 1, {"text": "Бариста", "src": "Бариста"})
        with patch.object(p, "checks", return_value=[]):
            p.preview(self.db, 1, 1)
        self.assertIn("🔔 Со звуком", str(self.send.call_args))
        self.tap("po:sound:0:1", mid=40)
        self.assertFalse(p._get(self.db, 1).get("silent"))
        self.tap("po:sound:0:1")
        self.assertIn("🔕 Без звука", str(self.tg.call_args))
        self.tap("po:sound:0:0")
        self.assertFalse(p._get(self.db, 1)["silent"])
        self.tap("po:sound:0:1")
        with patch.object(p, "guard", return_value=True):
            self.tap("po:pub")
        sent = [c for c in self.tg.call_args_list if c.args[0] == "sendMessage"]
        self.assertTrue(sent[-1].kwargs["disable_notification"])
        self.pick("bot")
        self.assertFalse(p._get(self.db, 1).get("silent"))

    def test_sound_queue_changes(self):
        self.pick("bot")
        self.tap("po:sound:0:1")
        self.schedule()
        row = self.row()
        self.assertTrue(p._queued_draft(row)["silent"])
        self.tap(f"po:sound:{row['id']}:0")
        self.assertFalse(p._queued_draft(self.row())["silent"])
        self.assertEqual(self.row()["at"], row["at"])
        self.tg.reset_mock()
        p._publish_q(self.db, row)
        sent = [c for c in self.tg.call_args_list if c.args[0] == "sendMessage"]
        self.assertFalse(sent[0].kwargs.get("disable_notification"))

    def test_index_stays_audible(self):
        for d in ({"kind": "index"}, {"text": "📊 Индексация зарплат"}):
            self.assertFalse(p._sound_rows(d))
            self.assertFalse(p._sound_params(dict(d, silent=True)))

    def test_silent_cached_and_uploaded_photo(self):
        p._to_channel(self.db, "Пост", "photo_id", disable_notification=True)
        self.assertTrue(self.tg.call_args.kwargs["disable_notification"])
        with patch.object(bot, "FastHTTPS") as http:
            conn = http.return_value
            conn.getresponse.return_value.read.return_value = b'{"ok":true,"result":{}}'
            p._upload_bytes(bot.CHANNEL, b"photo", "Пост", None, disable_notification=True)
            self.assertIn(b'name="disable_notification"\r\n\r\ntrue', conn.request.call_args.kwargs["body"])

    def test_scheduled_edits_and_stale_publish_snapshot(self):
        self.pick("bot_share")
        self.tap("po:sound:0:1")
        self.schedule()
        before = self.row()
        self.tap(self.control("photo", True))
        self.write(photo=[{"file_id": "new"}])
        self.tap(self.control("text", True))
        self.write(text="Новый текст")
        row = self.row()
        self.assertEqual(row["at"], before["at"])
        self.assertEqual(row["file_id"], "new")
        self.assertEqual(row["text"], "Новый текст")
        self.assertTrue(p._queued_draft(row)["share_post"])
        self.tg.reset_mock()
        p._publish_q(self.db, before)
        p._publish_q(self.db, before)
        calls = [c for c in self.tg.call_args_list if c.args[0] == "sendPhoto"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].kwargs["caption"], "Новый текст")
        self.assertTrue(calls[0].kwargs["disable_notification"])

    def test_stale_and_concurrent_changes(self):
        self.pick("bot")
        self.schedule()
        self.tap(self.control("text", True))
        toggle = self.control("toggle", True)
        self.tap(toggle, uid=2)
        self.write(text="Не сохранять")
        self.assertEqual(self.row()["text"], "<b>Заголовок</b>")
        self.tap(toggle)
        self.assertTrue(p._queued_draft(self.row())["share_post"])
        self.tap(self.control("text", True))
        self.db.execute("UPDATE post_queue SET status='sent'")
        self.write(text="Не менять")
        self.assertEqual(self.row()["text"], "<b>Заголовок</b>")

    def test_share_with_referral(self):
        self.pick("bot_colleague")
        self.tap(self.control("toggle"))
        p._publish_original(self.db, p._get(self.db, 1))
        rows = self.tg.call_args.kwargs["reply_markup"]["inline_keyboard"]
        self.assertEqual(len(rows), 3)
        self.assertIn("ivpost_45", rows[1][0]["url"])
        self.assertTrue(invite.published_post(self.db, 45))
        self.assertIn("share/url", rows[2][0]["url"])

    def test_replace_buttons_without_losing_text(self):
        self.pick("share")
        self.tap(self.control("buttons"))
        buttons = self.tg.call_args.kwargs["reply_markup"]["inline_keyboard"]
        data = next(row[0]["callback_data"] for row in buttons if row[0]["callback_data"].endswith(":custom"))
        self.tap(data)
        self.write(text="Неверно")
        self.assertIn(1, p._button_edits)
        self.write(text="Подробнее\nhttps://example.com")
        d = p._get(self.db, 1)
        self.assertEqual(d["button"][0], "Подробнее")
        self.assertTrue(d["share_post"])
        self.assertEqual(d["original_entities"], self.msg["entities"])
