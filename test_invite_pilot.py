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

    def test_only_selected_admin_in_private_chat_can_create_link(self):
        with patch.object(bot, "ADMIN_IDS", {1, 2}), patch.dict(os.environ, {"INVITE_PILOT_ID": "1"}), \
                patch.object(bot, "tg", return_value={"invite_link": "https://t.me/+pilot"}) as tg, \
                patch.object(bot, "send") as send, patch.object(bot, "edit") as edit:
            invite.on_admin(self.db, 1, 1, "/priglas_test", [])
            self.assertIn("Получи 50 ₽", send.call_args.args[1])
            self.assertIn("Выплата от трёх засчитанных приглашений.", send.call_args.args[1])
            invite.callback(self.db, 2, 2, 10, "iv:pilot_get")
            invite.callback(self.db, 1, -100, 10, "iv:pilot_get")
            tg.assert_not_called()
            invite.callback(self.db, 1, 1, 10, "iv:pilot_get")
            invite.callback(self.db, 1, 1, 10, "iv:pilot_get")
            tg.assert_called_once()
            text, keyboard = edit.call_args.args[2:]
            self.assertIn("На проверке: 0", text)
            url = keyboard["inline_keyboard"][0][0]["url"]
            query = parse_qs(urlsplit(url).query)
            self.assertEqual(query["url"], ["https://t.me/+pilot"])
            self.assertIn("индексацию зарплат", query["text"][0])
            self.assertIn("https://t.me/+pilot", text)
            self.assertEqual(keyboard["inline_keyboard"][-1][0]["callback_data"], "iv:pilot_terms")
            invite.callback(self.db, 1, 1, 10, "iv:pilot_terms")
            terms, keyboard = edit.call_args.args[2:]
            self.assertIn("от трёх засчитанных приглашений", terms)
            self.assertEqual(keyboard["inline_keyboard"][0][0]["callback_data"], "iv:pilot_back")
            invite.callback(self.db, 1, 1, 10, "iv:pilot_back")
            self.assertIn("Получи 50 ₽", edit.call_args.args[2])
            tg.assert_called_once()

    def test_old_subscriber_with_historic_announcement_is_excluded(self):
        for uid in (1, 2):
            self.db.execute("INSERT INTO users(id,first_seen,last_seen,member) VALUES(?,1,1,1)", (uid,))
        bot.event(self.db, 1, "invite_ann")
        with patch.object(invite, "launch_ts", return_value=2):
            self.assertEqual([row["id"] for row in invite.old_candidates(self.db)], [2])
