import unittest
from unittest.mock import patch

import bot
import posting as p


PAY = "Совокупный доход от 150 000 ₽"
BODY = f"💰 {PAY}\n• Выплаты 2 раза в месяц\n• {PAY}"
POST = ("#официант\n<b>Официант — 2 500 ₽ + 1% KPI</b>\n📍 Москва\n"
        f"<blockquote expandable>{BODY}</blockquote>\n📩 Отклик: @testjob")


class DraftDetails(unittest.TestCase):
    def setUp(self):
        self.db = bot.db_connect(":memory:")
        self.addCleanup(self.db.close)
        for obj, key, value in [(bot, "ADMIN_IDS", {7}), (p, "B", bot), (p, "MODE", "on")]:
            self.enterContext(patch.object(obj, key, value))
        self.enterContext(patch.object(bot, "tg"))
        self.send = self.enterContext(patch.object(bot, "send", return_value={"message_id": 25}))
        self.photo = self.enterContext(patch.object(p, "send_photo", return_value={"message_id": 26}))
        self.original = dict(text=POST, src="source", by="gpt", preview_mid=11, cover="manual",
                             manual_fid="fid", silent=True, crit_ok="old", requeue_at=123)
        p._set(self.db, 7, self.original)

    def draft(self):
        return p._get(self.db, 7)

    def click(self, data="po:edit"):
        p.callback(self.db, 7, 7, 11, data)

    def button(self, row=0):
        return self.send.call_args.args[2]["inline_keyboard"][row][0]["callback_data"]

    def open_block(self, row=0):
        self.click()
        data = self.button(row)
        self.click(data)
        self.assertEqual(self.draft()["wait"], "details")
        return data

    def answer(self, text, **extra):
        msg = {"chat": {"id": 7, "type": "private"}, "from": {"id": 7},
               "message_id": 30, "text": text, **extra}
        self.assertTrue(p.on_message(self.db, msg))

    def test_remove_repeated_income_with_cover(self):
        self.open_block()
        self.assertEqual(self.send.call_args.args[1], BODY)
        fixed = BODY.rsplit("\n", 1)[0]
        self.answer(fixed)
        expected = dict(self.original, text=POST.replace(BODY, fixed), preview_mid=26)
        del expected["crit_ok"]
        self.assertEqual(self.draft(), expected)
        self.assertEqual(self.photo.call_args.args[3], expected["text"])

    def test_choose_second_and_ignore_double_tap(self):
        post = "<blockquote>Обычная</blockquote>\n<blockquote expandable>1</blockquote>\n" + POST
        p._set(self.db, 7, dict(self.original, text=post))
        data = self.open_block(1)
        self.click(data[:-1] + "0")
        self.answer("график 2/2")
        self.assertEqual(self.draft()["text"], post.replace(BODY, "график 2/2"))

    def test_entities(self):
        self.open_block()
        self.answer("💰 ABC < &", entities=[
            dict(type="expandable_blockquote", offset=0, length=10),
            dict(type="bold", offset=3, length=3)])
        self.assertEqual(self.draft()["text"], POST.replace(BODY, "💰 <b>ABC</b> &lt; &amp;"))

    def test_cancel_and_expired_button(self):
        data = self.open_block()
        cancel = self.button()
        self.click("po:pub")
        self.assertEqual(self.button(), cancel)
        self.click(cancel)
        self.assertEqual(self.draft(), dict(self.original, preview_mid=26))
        self.click()
        self.click(data)
        self.assertEqual(self.draft()["wait"], "edit")

    def test_invalid_input_retry(self):
        self.open_block()
        before = self.draft()
        for text, extra in [(" ", {}), ("💰" * 520, {}), ("📩 Отклик: @test", {}),
                            ("abc", dict(forward_origin={})), ("", dict(photo=[{}])),
                            ("abc", dict(reply_to_message={"message_id": 12}))]:
            self.answer(text, **extra)
            self.assertEqual(self.draft(), before)
        self.answer("✅ Питание")
        self.assertEqual(self.draft()["text"], POST.replace(BODY, "✅ Питание"))

    def test_failed_preview_keeps_draft(self):
        self.open_block()
        before = self.draft()
        with patch.object(p, "preview", side_effect=bot.TgError("test")):
            self.answer("правка")
        self.assertEqual(self.draft(), before)

    def test_no_expandable_quote(self):
        p._set(self.db, 7, dict(self.original, text=POST.replace(" expandable", "")))
        self.click()
        self.assertIsNone(self.send.call_args.args[2])
        self.assertEqual(self.draft()["wait"], "edit")

    def test_original_edit_still_available(self):
        self.click()
        self.answer("график 2/2")
        self.assertIn(BODY, self.draft()["text"])
        self.assertNotIn("detail_edit", self.draft())
