import json
import os
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import bot
import digest
import invite
import posting


class InvitePilotTest(unittest.TestCase):
    def test_bot_button_and_pairs_from_editor(self):
        posting.init(bot)
        msg = {"from":{"id":1}, "chat":{"id":1}, "message_id":12, "text":"Сравни ставку"}
        with patch.object(bot,"ADMIN_IDS",{1}), patch.object(bot,"send"), patch.object(bot,"edit") as edit, \
                patch.object(bot,"tg") as tg, patch.object(posting,"guard",return_value=True), \
                patch.object(posting,"_after"), patch.object(posting,"sample_final"), \
                patch.object(invite,"MODE","on"), patch.object(bot,"BOT_USERNAME","example_bot"):
            for i, kind in enumerate(("bot","bot_share","bot_colleague","bot_share")):
                tg.return_value = {"message_id":30}
                posting.start(self.db,msg,force=True)
                posting.callback(self.db,1,1,20,"po:mode_button:12")
                action = "po:button_pick:12:"+kind
                self.assertIn(action,str(edit.call_args))
                posting.callback(self.db,1,1,20,action)
                preview = tg.call_args.kwargs["reply_markup"]["inline_keyboard"]
                first = {"text":"🤖 Перейти в бот","url":"https://t.me/example_bot?start=channel_post"}
                self.assertEqual(preview[0],[first])
                if kind != "bot":
                    self.assertEqual(preview[1][0]["callback_data"],"po:preview_button")
                if i == 1:
                    posting.callback(self.db,1,1,30,"po:original_cover")
                    posting.on_message(self.db,{"from":{"id":1},"chat":{"id":1},"photo":[{"file_id":"cover"}]})
                tg.reset_mock()
                tg.return_value = {"message_id":90+i, "chat":{"username":"example_channel"}}
                if i == 1:
                    posting.set_time(self.db,1,1,"d",int(time.time())+3600)
                    row = self.db.execute("SELECT * FROM post_queue WHERE status='wait'").fetchone()
                    posting._publish_q(self.db,row)
                    posting._publish_q(self.db,row)
                else:
                    posting.callback(self.db,1,1,30,"po:pub")
                calls = [c for c in tg.call_args_list if c.kwargs.get("chat_id")==bot.CHANNEL]
                self.assertEqual(calls[0].args[0],"sendPhoto" if i==1 else "sendMessage")
                self.assertEqual(calls[0].kwargs["reply_markup"]["inline_keyboard"],[[first]])
                self.assertEqual(len(calls),1 if kind=="bot" else 2)
                if kind=="bot":
                    continue
                self.assertEqual(calls[1].args[0],"editMessageReplyMarkup")
                rows = calls[1].kwargs["reply_markup"]["inline_keyboard"]
                self.assertEqual(rows[0],[first])
                url = rows[1][0]["url"]
                if kind=="bot_share":
                    self.assertTrue(url.startswith("https://t.me/share/url?"))
                    self.assertEqual(parse_qs(urlsplit(url).query)["url"],[f"https://t.me/example_channel/{90+i}"])
                    self.assertFalse(invite.published_post(self.db,90+i))
                else:
                    self.assertEqual(url,f"https://t.me/example_bot?start=ivpost_{90+i}")
                    self.assertTrue(invite.published_post(self.db,90+i))

    def test_share_edit_timeout_does_not_repeat_post(self):
        posting.init(bot)
        draft = {"kind":"button","original":"Пост","original_entities":[],
                 "button":["Бот","https://t.me/example_bot"],"share_post":True}
        with patch.object(bot,"tg",side_effect=[{"message_id":17,"chat":{"username":"example"}},
                                               bot.TgError("timeout")]) as tg, self.assertLogs(posting.log):
            sent = posting._publish_original(self.db,draft)
            self.assertTrue(sent["_button_warning"])
            self.assertEqual([c.args[0] for c in tg.call_args_list],["sendMessage","editMessageReplyMarkup"])

    def setUp(self):
        self.db = bot.db_connect(":memory:")
        self.addCleanup(self.db.close)
        cols = patch.object(posting, "_qcols", set())
        cols.start()
        self.addCleanup(cols.stop)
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
                reply_markup=bot.kb([[(invite.INDEX, "iv:index:123")]]),
            )
            invite.callback(self.db, 1, 1, 10, "iv:index:123")
            self.assertIn("Выплачиваем даже за одного", send.call_args.args[1])
            buttons = send.call_args.args[2]["inline_keyboard"]
            self.assertEqual(buttons[0][0]["callback_data"], "iv:get:post123")
            invite.callback(self.db, 1, 1, 11, buttons[1][0]["callback_data"])
            self.assertIn("Задать вопрос", str(edit.call_args))
            tg.return_value = {"invite_link":"https://t.me/+pilot"}
            invite.callback(self.db, 1, 1, 11, "iv:get:post123")
            self.assertIn("Отправить друзьям", str(edit.call_args))
            self.assertEqual(self.db.execute("SELECT COUNT(*) FROM inv_ann").fetchone()[0], 0)

    def test_auto_announcement_excludes_people_who_opened_a_post_offer(self):
        now = invite._now()
        for uid in (1, 2, 3, 4):
            self.db.execute("INSERT INTO users(id,first_seen,last_seen,member) VALUES(?,?,?,1)",
                            (uid, now - 4 * 86400, now))
            bot.MB.observe(self.db, uid, True, now-86400, previous=False)
        invite._st_set(self.db, "iv:v2", now-5*86400)
        invite._st_set(self.db, "iv:post:456", 1)
        bot.event(self.db, 1, "invite_post_seen", "456")
        bot.event(self.db, 2, "start", "ivpost_456")
        bot.event(self.db, 3, "start", "ivpost_999")
        with patch.object(invite, "launch_ts", return_value=now - 8 * 86400):
            self.assertEqual([row["id"] for row in invite.ann_due(self.db, now)], [3, 4])
            self.assertFalse(invite.ann_due(self.db, now - 2 * 86400))

    def test_digest_preview_offers_participation_only(self):
        with patch.object(bot, "ADMIN_IDS", {1}), patch.dict(os.environ, {"INVITE_PILOT_ID": "1"}), \
                patch.object(bot, "CHANNEL", "@delaidelojob"), patch.object(bot, "tg") as tg, \
                patch.object(bot, "send") as send:
            invite.on_admin(self.db, 1, 1, "/priglas_digest", ["456"])
            tg.assert_called_once_with(
                "copyMessage", chat_id=1, from_chat_id=bot.CHANNEL, message_id=456,
                reply_markup=bot.kb([[(invite.DIGEST, "iv:index:456")]]),
            )
            invite.callback(self.db, 1, 1, 10, "iv:index:456")
            self.assertNotIn("Просто поделиться", str(send.call_args))
            self.assertIn("iv:get:post456", str(send.call_args))
            self.assertIn("Не интересно", str(invite.ann_kb()))

    def test_public_announcement_and_sharing_use_the_approved_copy(self):
        with patch.object(bot, "send") as send:
            invite.send_ann(self.db, 1)
        self.assertIn("Сколько у тебя знакомых в общепите?",
                      send.call_args.args[1])
        self.assertIn("остаться на 7 дней", send.call_args.args[1])
        keyboard = invite.screen_kb({"link": "https://t.me/+pilot"})["inline_keyboard"]
        share, link_only = [parse_qs(urlsplit(row[0]["url"]).query) for row in keyboard[:2]]
        self.assertIn("сравнить свою зарплату", share["text"][0])
        self.assertEqual(link_only, {"url": ["https://t.me/+pilot"]})

    def test_public_post_entry_does_not_change_ordinary_announcement(self):
        with patch.object(invite, "MODE", "on"), patch.object(bot, "ADMIN_IDS", set()), \
                patch.object(bot, "tg") as tg, patch.object(bot, "send") as send, \
                patch.object(bot, "edit") as edit, patch.object(bot, "member") as member:
            self.assertFalse(invite.start_from_post(self.db, 1, 1, "ivpost_456"))
            invite.attach_post_button(self.db, 456, "Показать другу")
            tg.assert_called_once_with(
                "editMessageReplyMarkup", chat_id=bot.CHANNEL, message_id=456,
                reply_markup=bot.kb([[("Показать другу", f"https://t.me/{bot.BOT_USERNAME}?start=ivpost_456")]]),
            )
            member.return_value = True
            bot.on_start(self.db, {"from": {"id": 1}, "chat": {"id": 1}, "text": "/start ivpost_456"})
            self.assertIn("Выплачиваем даже за одного", send.call_args.args[1])
            self.assertIn("iv:get:post456", str(send.call_args))
            member.return_value = False
            invite.callback(self.db, 1, 1, 10, "iv:preview:get:456")
            self.assertIn("Подпишись", edit.call_args.args[2])
            self.assertIsNone(invite.get_link(self.db, 1))
            member.return_value = True
            tg.return_value = {"invite_link": "https://t.me/+live"}
            invite.callback(self.db, 1, 1, 10, "iv:preview:get:456")
            self.assertEqual(invite.get_link(self.db, 1)["link"], "https://t.me/+live")
            self.assertEqual(self.db.execute("SELECT COUNT(*) FROM inv_ann").fetchone()[0], 0)

    def test_post_button_is_added_to_digest_and_approved_salary_index(self):
        digest.init(bot)
        posting.init(bot)
        with patch.object(digest, "MODE", "on"), patch.object(digest, "build", return_value=("Обзор", 3)), \
                patch.object(digest, "send", return_value={"message_id": 45}), \
                patch.object(digest, "repin") as pin, patch.object(invite, "attach_post_button") as attach:
            digest.run(self.db)
            attach.assert_called_once_with(self.db, 45, invite.DIGEST, "digest")
            pin.assert_called_once_with(self.db, 45)
        with patch.object(posting, "_check_len", return_value=True), patch.object(posting, "guard", return_value=True), \
                patch.object(posting, "_cover_file"), patch.object(posting, "_to_channel", return_value={"message_id": 46}), \
                patch.object(posting, "_markup"), patch.object(posting, "_after"), patch.object(posting, "sample_final"), \
                patch.object(invite, "attach_post_button") as attach:
            posting.publish(self.db, 1, 1, 10, {"text": "Бармен\nУ нас индексация зарплат регулярно."})
            attach.assert_not_called()
            posting.publish(self.db, 1, 1, 10, {"text": "📊 <b>Индексация зарплат за ноябрь</b>\nДанные"})
            attach.assert_called_once_with(self.db, 46, invite.INDEX, "index")

    def test_post_editor_offers_referral_buttons_without_changing_original_text(self):
        posting.init(bot)
        text = "Обзор рынка"
        entities = [{"type": "bold", "offset": 0, "length": 5}]
        msg = {"from": {"id": 1}, "chat": {"id": 1}, "message_id": 12,
               "text": text, "entities": entities}
        with patch.object(bot, "ADMIN_IDS", {1}), patch.object(bot, "send"), \
                patch.object(bot, "edit") as edit, patch.object(bot, "tg") as tg, \
                patch.object(posting, "guard", return_value=True), patch.object(posting, "_after"), \
                patch.object(posting, "sample_final"), patch.object(invite, "attach_post_button") as attach:
            for kind, label in (("friend", invite.CTA), ("colleague", invite.ARTICLE)):
                tg.reset_mock()
                attach.reset_mock()
                tg.return_value = {"message_id": 30}
                posting.start(self.db, msg, force=True)
                posting.callback(self.db, 1, 1, 20, "po:mode_button:12")
                choices = edit.call_args.args[3]["inline_keyboard"]
                self.assertEqual([row[0]["text"] for row in choices[:2]],
                                 [invite.CTA, invite.ARTICLE])
                posting.callback(self.db, 1, 1, 20, f"po:button_pick:12:{kind}")
                preview = tg.call_args.kwargs
                self.assertEqual((preview["chat_id"], preview["text"], preview["entities"]),
                                 (1, text, entities))
                self.assertEqual(preview["reply_markup"]["inline_keyboard"][0][0]["text"], label)
                attach.assert_not_called()
                tg.return_value = {"message_id": 90}
                if kind == "friend":
                    posting.callback(self.db, 1, 1, 30, "po:pub")
                else:
                    posting.set_time(self.db, 1, 1, "d", int(time.time()) + 3600)
                    row = self.db.execute("SELECT * FROM post_queue WHERE status='wait'").fetchone()
                    posting._publish_q(self.db, row)
                attach.assert_called_once_with(self.db, 90, label)
                self.assertTrue(any(call.args == ("sendMessage",) and call.kwargs["chat_id"] == bot.CHANNEL
                                    and call.kwargs["text"] == text and call.kwargs["entities"] == entities
                                    for call in tg.call_args_list))

    def test_post_button_cover_is_previewed_and_kept_at_publication(self):
        posting.init(bot)
        sender = {"from": {"id": 1}, "chat": {"id": 1}}
        original = "🍽️ Обзор"
        entities = [{"type": "bold", "offset": 4, "length": 5}]
        msg = dict(sender, text=original, entities=entities)
        photo = dict(sender, photo=[{"file_id": "thumb"}, {"file_id": "cover-photo"}],
                     caption="Эта подпись не должна попасть в пост", forward_origin={"type": "channel"})
        with patch.object(bot, "ADMIN_IDS", {1}), patch.object(bot, "send"), \
                patch.object(bot, "tg") as tg, patch.object(posting, "_after"), \
                patch.object(invite, "attach_post_button") as attach:
            for button in ({"button": ["Открыть", "https://t.me/delaidelojob"]},
                           {"referral_button": "friend"}):
                tg.reset_mock()
                attach.reset_mock()
                tg.return_value = {"message_id": 30}
                posting._preview_original(self.db, 1, 1, msg, button)
                self.assertIn("po:original_cover", [
                    item.get("callback_data") for row in tg.call_args.kwargs["reply_markup"]["inline_keyboard"]
                    for item in row
                ])
                posting.callback(self.db, 1, 1, 30, "po:original_cover")
                posting.callback(self.db, 1, 1, 30, "po:back")
                self.assertNotIn("wait", posting._get(self.db, 1))
                posting.callback(self.db, 1, 1, 30, "po:original_cover")
                tg.return_value = {"message_id": 31}
                posting.on_message(self.db, photo)
                previews = [c.kwargs for c in tg.call_args_list if c.args == ("sendPhoto",)]
                self.assertEqual(len(previews), 1)
                self.assertEqual(previews[0]["chat_id"], 1)
                posting.callback(self.db, 1, 1, 30, "po:pub")
                attach.assert_not_called()
                self.assertFalse(any(c.kwargs["chat_id"] == bot.CHANNEL for c in tg.call_args_list))

                tg.return_value = {"message_id": 90}
                if "button" in button:
                    posting.callback(self.db, 1, 1, 31, "po:pub")
                else:
                    posting.callback(self.db, 1, 1, 31, "po:sched")
                    posting.callback(self.db, 1, 1, 31, f"po:at:d:{int(time.time()) + 3600}")
                    row = self.db.execute("SELECT * FROM post_queue WHERE status='wait'").fetchone()
                    self.assertEqual(row["file_id"], "cover-photo")
                    posting._publish_q(self.db, row)
                published, = [c.kwargs for c in tg.call_args_list
                              if c.args == ("sendPhoto",) and c.kwargs["chat_id"] == bot.CHANNEL]
                for payload in (previews[0], published):
                    self.assertEqual(payload["photo"], "cover-photo")
                    self.assertEqual(payload["caption"], original)
                    self.assertEqual(payload["caption_entities"], entities)
                if "button" in button:
                    self.assertEqual(published["reply_markup"], bot.kb([[tuple(button["button"])]]))
                    attach.assert_not_called()
                else:
                    attach.assert_called_once_with(self.db, 90, invite.CTA)

    def test_samples_export_only_contains_rewritten_vacancies(self):
        posting.init(bot)
        sender = {"from": {"id": 1}, "chat": {"id": 1}}
        vacancy = "Ищем бариста, смена 4 500 ₽, отклик @contact"
        with patch.object(bot, "ADMIN_IDS", {1}), patch.object(bot, "send"), \
                patch.object(bot, "tg", return_value={"message_id": 30}), patch.object(posting, "_after"), \
                patch.object(posting, "gpt_rewrite", return_value=None), \
                patch.object(posting, "_send_doc") as send_doc:
            posting._rewrite(self.db, 1, {"src": vacancy})
            for scheduled in (False, True):
                posting._preview_original(self.db, 1, 1, dict(sender, text="Пост с кнопкой"),
                                          {"button": ["Открыть", "https://t.me/delaidelojob"]})
                if scheduled:
                    posting.set_time(self.db, 1, 1, "d", int(time.time()) + 3600)
                    row = self.db.execute("SELECT * FROM post_queue WHERE status='wait'").fetchone()
                    posting._publish_q(self.db, row)
                else:
                    posting.callback(self.db, 1, 1, 30, "po:pub")
            posting.on_message(self.db, dict(sender, text="/obrazcy"))
            sample, = [json.loads(line) for line in send_doc.call_args.args[2].splitlines()]
            self.assertEqual(sample["src"], vacancy)
            self.assertEqual(sample["status"], "draft")

    def test_queued_old_announcement_stays_paused(self):
        self.db.execute("INSERT INTO users(id,first_seen,last_seen,member) VALUES(1,1,1,1)")
        invite._ann_mark(self.db, 1, "old")
        with patch.dict(os.environ, {"INVITE_OLD_ANNOUNCEMENTS": ""}):
            self.assertFalse(invite.ann_due(self.db))

    def test_regular_announcement_opens_in_the_same_message(self):
        with patch.object(invite, "MODE", "on"), \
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
