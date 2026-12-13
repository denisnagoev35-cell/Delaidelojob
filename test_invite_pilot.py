import os
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import bot
import invite


class InvitePilotTest(unittest.TestCase):
    def setUp(self):
        self.db = bot.db_connect(":memory:")
        self.addCleanup(self.db.close)
        invite.init(bot)

    def test_index_preview_is_private_and_opens_the_program(self):
        with patch.object(bot, "ADMIN_IDS", {1, 2}), patch.dict(os.environ, {"INVITE_PILOT_ID": "1"}), \
                patch.object(bot, "tg") as tg, patch.object(bot, "send") as send, \
                patch.object(bot, "edit") as edit, patch.object(invite, "allowed", return_value=True), \
                patch.object(bot, "CHANNEL", "@delaidelojob"):
            invite.on_admin(self.db, 2, 2, "/priglas_index", ["123"])
            invite.on_admin(self.db, -100, 1, "/priglas_index", ["123"])
            invite.callback(self.db, 2, 2, 10, "iv:index:123")
            tg.assert_not_called()
            send.assert_not_called()
            invite.on_admin(self.db, 1, 1, "/priglas_index", ["123"])
            tg.assert_called_once_with(
                "copyMessage", chat_id=1, from_chat_id=bot.CHANNEL, message_id=123,
                reply_markup=bot.kb([[("Поделиться с коллегой", "iv:index:123")]]),
            )
            invite.callback(self.db, 1, 1, 10, "iv:index:123")
            self.assertIn("Выплата от трёх засчитанных приглашений.", send.call_args.args[1])
            (details,), (skip,) = send.call_args.args[2]["inline_keyboard"]
            self.assertEqual(details["callback_data"], "iv:preview:back:123")
            self.assertEqual(skip["text"], "Просто поделиться")
            self.assertEqual(parse_qs(urlsplit(skip["url"]).query),
                             {"url": ["https://t.me/delaidelojob/123"]})
            invite.callback(self.db, 1, 1, 11, details["callback_data"])
            self.assertEqual(edit.call_args.args[:2], (1, 11))
            self.assertEqual(edit.call_args.args[3]["inline_keyboard"][0][0]["callback_data"],
                             "iv:preview:get:123")
            self.assertEqual(edit.call_args.args[3]["inline_keyboard"][-1][0]["callback_data"],
                             "iv:preview:anons:123")
            tg.return_value = {"invite_link": "https://t.me/+pilot"}
            invite.callback(self.db, 1, 1, 11, "iv:preview:get:123")
            menu = edit.call_args.args[3]["inline_keyboard"]
            invite.callback(self.db, 1, 1, 11, menu[-2][0]["callback_data"])
            self.assertEqual(edit.call_args.args[3]["inline_keyboard"][0][0]["callback_data"],
                             "iv:preview:back:123")
            invite.callback(self.db, 1, 1, 11, "iv:preview:back:123")
            self.assertEqual(edit.call_args.args[3]["inline_keyboard"], menu)
            invite.callback(self.db, 1, 1, 11, menu[-1][0]["callback_data"])
            self.assertEqual(edit.call_args.args[3]["inline_keyboard"], [[details], [skip]])
            self.assertEqual(self.db.execute("SELECT COUNT(*) FROM inv_ann").fetchone()[0], 0)

    def test_digest_preview_opens_sharing_for_the_digest_post(self):
        with patch.object(bot, "ADMIN_IDS", {1}), patch.dict(os.environ, {"INVITE_PILOT_ID": "1"}), \
                patch.object(bot, "CHANNEL", "@delaidelojob"), patch.object(bot, "tg") as tg, \
                patch.object(bot, "send") as send:
            invite.on_admin(self.db, 1, 1, "/priglas_digest", ["456"])
            tg.assert_called_once_with(
                "copyMessage", chat_id=1, from_chat_id=bot.CHANNEL, message_id=456,
                reply_markup=bot.kb([[("Показать другу", "iv:index:456")]]),
            )
            invite.callback(self.db, 1, 1, 10, "iv:index:456")
            share = send.call_args.args[2]["inline_keyboard"][1][0]
            self.assertEqual(share["text"], "Просто поделиться")
            self.assertEqual(parse_qs(urlsplit(share["url"]).query),
                             {"url": ["https://t.me/delaidelojob/456"]})
            self.assertEqual(invite.ann_kb()["inline_keyboard"][0][1],
                             {"text": "Не интересно", "callback_data": "iv:no"})

    def test_public_announcement_and_sharing_use_the_approved_copy(self):
        with patch.object(bot, "send") as send:
            invite.send_ann(self.db, 1)
        self.assertIn("Зови друзей — получи 50 ₽ за каждого, кто останется в канале",
                      send.call_args.args[1])
        self.assertIn("останется в канале через 7 дней", send.call_args.args[1])
        keyboard = invite.screen_kb({"link": "https://t.me/+pilot"})["inline_keyboard"]
        share, link_only = [parse_qs(urlsplit(row[0]["url"]).query) for row in keyboard[:2]]
        self.assertIn("индексацию зарплат", share["text"][0])
        self.assertEqual(link_only, {"url": ["https://t.me/+pilot"]})

    def test_queued_old_announcement_stays_paused(self):
        self.db.execute("INSERT INTO users(id,first_seen,last_seen,member) VALUES(1,1,1,1)")
        invite._ann_mark(self.db, 1, "old")
        with patch.dict(os.environ, {"INVITE_OLD_ANNOUNCEMENTS": ""}):
            self.assertFalse(invite.ann_due(self.db))

    def test_regular_announcement_opens_in_the_same_message(self):
        with patch.object(invite, "allowed", return_value=True), \
                patch.object(bot, "send") as send, patch.object(bot, "edit") as edit:
            invite.callback(self.db, 1, 1, 10, "iv:more")
            self.assertEqual(edit.call_args.args[:2], (1, 10))
            send.assert_not_called()

    def test_old_subscriber_with_historic_announcement_is_excluded(self):
        for uid in (1, 2):
            self.db.execute("INSERT INTO users(id,first_seen,last_seen,member) VALUES(?,1,1,1)", (uid,))
        bot.event(self.db, 1, "invite_ann")
        with patch.object(invite, "launch_ts", return_value=2):
            self.assertEqual([row["id"] for row in invite.old_candidates(self.db)], [2])
