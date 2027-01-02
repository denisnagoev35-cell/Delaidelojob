"""Private in-memory scenarios. No Telegram requests or live payouts."""
import unittest
from contextlib import ExitStack
from unittest.mock import patch
import bot
import invite as iv
import membership as mb


class Flow(unittest.TestCase):
    def setUp(self):
        self.db = bot.db_connect(":memory:")
        self.addCleanup(self.db.close)
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.t = 1800000000
        for obj, key, value in [(iv, "B", bot), (iv, "MODE", "on"), (iv, "_con", self.db),
                                (bot, "ADMIN_IDS", {99}), (bot, "CHANNEL", "@delaidelojob")]:
            stack.enter_context(patch.object(obj, key, value))
        self.send = stack.enter_context(patch.object(bot, "send"))
        self.edit = stack.enter_context(patch.object(bot, "edit"))
        self.tg = stack.enter_context(patch.object(bot, "tg", return_value={"invite_link":"https://t.me/+first"}))
        self.member = stack.enter_context(patch.object(bot, "member", return_value=True))
        stack.enter_context(patch.object(iv, "_now", return_value=self.t))
        self.clock = stack.enter_context(patch.object(bot, "msk_now"))
        self.clock.return_value.tm_hour = 14
        iv.start_immediate(self.db)
        self.add(1)

    def test_legacy_preview_filter_and_once(self):
        for uid in range(2, 8):
            self.add(uid,-3600)
        iv._ann_mark(self.db,2,"sent")
        iv._ann_mark(self.db,3,"sending")
        bot.event(self.db,4,"invite_open")
        bot.set_pending_blocked(self.db,5,True)
        self.assertEqual(iv.legacy_ids(self.db),[6,7])
        iv.legacy_admin(self.db,99,99,[])
        self.assertIsNone(iv._st_get(self.db,iv.LEGACY_KEY))
        iv.legacy_admin(self.db,99,99,["запуск"])
        bot.event(self.db,6,"invite_ann_no")
        self.send.reset_mock()
        self.clock.return_value.tm_hour = 21
        iv.legacy_tick(self.db)
        self.assertFalse(self.send.called)
        self.clock.return_value.tm_hour = 14
        for _ in range(3):
            iv.legacy_tick(self.db)
        self.assertEqual(self.send.call_count,1)
        self.assertEqual(self.send.call_args.args[0],7)
        iv.legacy_admin(self.db,99,99,["запуск"])
        self.assertEqual(iv._st_get(self.db,iv.LEGACY_KEY),"")

    def test_legacy_all_once_across_restart(self):
        for uid in range(2,34):
            self.add(uid,-3600)
        iv.legacy_admin(self.db,99,99,["запуск"])
        self.assertEqual(len(iv._st_get(self.db,iv.LEGACY_KEY).split()),32)
        for i in range(35):
            if i == 10:
                iv.start_immediate(self.db)
                iv.legacy_admin(self.db,99,99,["запуск"])
            iv.legacy_tick(self.db)
        self.assertCountEqual([c.args[0] for c in self.send.call_args_list if c.args[0]!=99],range(2,34))
        iv.reset_all(self.db)
        iv.legacy_admin(self.db,99,99,["запуск"])
        self.assertEqual(iv._st_get(self.db,iv.LEGACY_KEY),"")

    def test_legacy_skip_uncertain_duplicate_and_changed_membership(self):
        for uid in range(2,6):
            self.add(uid,-3600)
        iv._st_set(self.db,iv.LEGACY_KEY,"2 2 3 4 5")
        bot.event(self.db,5,"legacy20_sent")
        def verify(con,uid,ttl):
            if uid==4:
                bot.event(con,uid,"invite_open")
            return uid!=3
        self.member.side_effect=verify
        self.send.side_effect=bot.TgUncertain("timeout")
        for _ in range(6):
            iv.legacy_tick(self.db)
        self.send.assert_called_once()
        self.assertEqual(self.send.call_args.args[0],2)
        self.assertEqual(iv._st_get(self.db,iv.LEGACY_KEY),"")

    def test_legacy_stop(self):
        self.add(2,-3600)
        iv.legacy_admin(self.db,99,99,["запуск"])
        iv.legacy_admin(self.db,99,99,["стоп"])
        iv.legacy_admin(self.db,99,99,["запуск"])
        self.assertEqual(iv._st_get(self.db,iv.LEGACY_KEY),"")

    def test_mail_click_invalid_then_valid(self):
        bot.RM.init(bot)
        st={"done":True,"prof":"cook","place":"any","exp":"none","salary":0,"schedule":"any"}
        with patch.object(bot,"podbor_allowed",return_value=True), patch.object(bot,"pb_show"):
            for state in [{},st]:
                bot.pb_set(self.db,1,state)
                bot.on_callback(self.db,{"id":"test","from":{"id":1},"data":"sb:on","message":{"message_id":7,"chat":{"id":1}}})
        for name, count in (("mail_click",2),("mail_stale",1),("sub_on",1),("sub_ready",1)):
            self.assertEqual(self.db.execute("SELECT COUNT(*) FROM events WHERE type=?",(name,)).fetchone()[0],count,name)

    def add(self, uid, delta=0, baseline=False):
        first = self.t + delta
        self.db.execute("INSERT INTO users(id, first_seen, last_seen) VALUES(?,?,?)", (uid,first,first))
        mb.observe(self.db, uid, baseline, first, initial=True)
        if not baseline:
            mb.observe(self.db, uid, True, first+30, previous=False)

    def press(self, data, uid=1):
        iv.callback(self.db, uid, uid, 88, data)

    def link(self):
        self.press("iv:get:ann")
        return iv.get_link(self.db,1)

    def followup(self, elapsed=48*3600):
        with patch.object(iv, "_now", return_value=self.t+elapsed):
            iv.followup_tick(self.db)

    def test_first_invite_and_daytime_reminder_once(self):
        ln = self.link()
        self.assertIn("за каждого друга", self.edit.call_args.args[2])
        self.assertIn("Начнём с одного", self.edit.call_args.args[2])
        self.assertIn("iv:quiet", str(self.edit.call_args))
        self.followup(48*3600-1)
        self.clock.return_value.tm_hour = 20
        self.followup()
        self.send.assert_not_called()
        self.clock.return_value.tm_hour = 12
        self.followup(64*3600)
        self.press("iv:get:menu")
        self.followup(65*3600)
        self.send.assert_called_once()
        self.assertIn("за каждого друга", self.send.call_args.args[1])
        self.assertIn(iv.share_url(ln["link"]), str(self.send.call_args.args[2]))
        self.assertNotIn("iv:quiet", str(self.edit.call_args))

    def test_followup_opt_out_keeps_link(self):
        ln = self.link()
        self.press("iv:quiet")
        self.press("iv:get:menu")
        self.followup()
        self.send.assert_not_called()
        self.assertEqual(iv.get_link(self.db, 1)["id"], ln["id"])

    def test_followup_join_cancels_even_after_friend_leaves(self):
        ln = self.link()
        iv.register_join(self.db, ln, 51, True)
        self.assertIn("Кому ещё", iv.screen(self.db, ln))
        self.db.execute("UPDATE inv_joins SET status='left'")
        self.send.reset_mock()
        self.followup()
        self.send.assert_not_called()

    def test_followup_no_retry_after_uncertain_delivery(self):
        self.link()
        self.send.side_effect = bot.TgUncertain("timeout")
        self.followup()
        self.followup()
        self.send.assert_called_once()

    def test_followup_no_backfill_for_previous_participants(self):
        iv.create_link(self.db, 1, "old")
        self.press("iv:get:menu")
        self.followup()
        self.send.assert_not_called()

    def test_followup_suppression(self):
        self.link()
        self.followup(73*3600)
        with patch.object(iv, "MODE", "test"):
            self.followup()
        with patch.object(iv, "month_closed", return_value=True):
            self.followup()
        for state in (False, None):
            self.member.return_value = state
            self.followup()
        self.member.return_value = True
        bot.set_pending_blocked(self.db, 1, True)
        self.followup()
        bot.set_pending_blocked(self.db, 1, False)
        self.db.execute("INSERT INTO remind(user_id,status) VALUES(1,'optout')")
        self.followup()
        self.send.assert_not_called()

    def test_followup_join_during_membership_check(self):
        ln = self.link()
        def joined(*args):
            iv.register_join(self.db, ln, 56, True)
            return True
        self.member.side_effect = joined
        self.followup()
        self.send.assert_called_once()
        self.assertIn("Первый друг", self.send.call_args.args[1])

    def test_subscription_clock_and_no_backfill(self):
        self.add(2,-10000)
        self.add(3,baseline=True)
        self.assertIn(iv.CTA,str(bot.home_kb(self.db,1)))
        self.assertNotIn("iv:open:salary",str(bot.final_kb(1)))
        self.assertIn("iv:open:jobs",str(bot.pb_result_kb(uid=1)))
        self.assertFalse(iv.ann_due(self.db,self.t+30+45*60))
        self.assertFalse(iv.ann_due(self.db,self.t+30+86400-1))
        self.assertEqual([r["id"] for r in iv.ann_due(self.db,self.t+30+86400)], [1])
        iv.start_immediate(self.db)
        self.assertEqual(iv._st_get(self.db,"iv:v2"),str(self.t))

    def test_night_and_timeout_do_not_duplicate(self):
        with patch.object(iv,"_now",return_value=self.t+30+86400):
            self.clock.return_value.tm_hour = 22
            iv.ann_tick(self.db)
            self.send.assert_not_called()
            self.clock.return_value.tm_hour = 12
            self.send.side_effect = bot.TgError("timeout")
            iv.ann_tick(self.db)
            iv.ann_tick(self.db)
            self.send.assert_called_once()

    def test_early_entry_or_refusal_suppresses_announcement(self):
        for uid, action in enumerate(("open","open:salary","open:jobs","no","terms:ann"),1):
            if uid>1:
                self.add(uid)
            self.press("iv:"+action,uid)
        self.assertFalse(iv.ann_due(self.db,self.t+2*86400))
        self.assertNotIn(iv.CTA,str(bot.home_kb(self.db,4)))

    def test_personal_link_requires_membership_and_is_reused(self):
        self.member.return_value=False
        self.press("iv:get:menu")
        self.assertIsNone(iv.get_link(self.db,1))
        self.member.return_value=True
        ln=self.link()
        self.assertEqual(ln["id"],self.link()["id"])
        self.tg.assert_called_once()
        self.assertIn("Мой заработок",str(bot.home_kb(self.db,1)))
        self.press("iv:wallet")
        self.assertIn("История выплат",str(self.edit.call_args))
        self.press("iv:history")
        self.assertIn("Заявок пока нет",str(self.edit.call_args))

    def link_buttons(self):
        rows = self.edit.call_args.args[3]["inline_keyboard"]
        return {b["text"]: b.get("callback_data") for row in rows for b in row}

    def test_link_from_announcement_or_post_has_direct_home(self):
        self.link()
        for action in (None, "iv:link", "iv:back:link", "iv:get:menu"):
            if action:
                self.press(action)
            buttons = self.link_buttons()
            self.assertNotIn("⬅️ Назад", buttons)
            self.assertEqual(buttons["🏠 В меню"], "home:start")
            self.assertEqual(buttons["💰 Мой заработок"], "iv:wallet")
        iv.open_screen(self.db, 1, 1, 89, post_id=123)
        self.assertNotIn("⬅️ Назад", self.link_buttons())

    def test_link_retains_origin_through_terms(self):
        for src, target in (("jobs","nav:jobs"), ("salary","salary:start")):
            bot.parent_screen(self.db, 1, 88, "invite", target)
            self.press("iv:get:"+src)
            self.assertEqual(self.link_buttons()["⬅️ Назад"], target)
            self.press(self.link_buttons()["ℹ️ Условия и выплаты"])
            self.press(self.link_buttons()["⬅️ Назад"])
            self.assertEqual(self.link_buttons()["⬅️ Назад"], target)

    def test_wallet_link_terms_round_trip(self):
        self.link()
        bot.parent_screen(self.db, 1, 88, "invite", "nav:jobs")
        self.press("iv:wallet")
        self.press(self.link_buttons()["📤 Пригласить друзей"])
        self.assertEqual(self.link_buttons()["⬅️ Назад"], "iv:wallet")
        self.press(self.link_buttons()["ℹ️ Условия и выплаты"])
        self.press(self.link_buttons()["⬅️ Назад"])
        self.assertEqual(self.link_buttons()["⬅️ Назад"], "iv:wallet")
        self.press(self.link_buttons()["⬅️ Назад"])
        self.assertEqual(self.link_buttons()["⬅️ Назад"], "nav:jobs")

    def removal(self, ln):
        self.press("iv:wallet")
        self.press(self.link_buttons()["🗑 Удалить ссылку"])
        self.tg.reset_mock()
        self.tg.return_value={"is_revoked":True,"invite_link":ln["link"]}
        return self.link_buttons()["🗑 Да, удалить ссылку"]

    def pending_payment(self, details=True):
        ln=self.link()
        iv.register_join(self.db,ln,33,True)
        with patch.object(iv,"_in_channel",return_value=True):
            iv.check_due(self.db,self.t+7*86400)
            self.assertEqual(iv.start_payouts(self.db),1)
            if details:
                iv.on_message(self.db,{"from":{"id":1},"chat":{"id":1},"text":"+7 000 000-00-00 Банк"})
        return ln

    def test_cancel_deletion_and_ignore_replayed_confirmation(self):
        ln=self.pending_payment()
        yes=self.removal(ln)
        self.assertIn("100 ₽",self.edit.call_args.args[2])
        self.press(self.link_buttons()["⬅️ Отмена"])
        self.press(yes)
        self.tg.assert_not_called()
        self.assertEqual(iv.counts(self.db,ln["id"])["due"],100)
        self.assertEqual(iv.get_link(self.db,1)["id"],ln["id"])

    def test_delete_voids_submitted_and_pending_but_not_membership(self):
        self.send.return_value = {"message_id": 777}
        ln=self.pending_payment()
        iv.register_join(self.db,ln,34,True)
        yes=self.removal(ln)
        self.press(yes,2)
        self.tg.assert_not_called()
        self.press(yes)
        self.press(yes)
        self.edit.assert_any_call(99,777,"⛔ Заявка №1 отменена участником. Не переводить деньги.")
        self.tg.assert_called_once_with("revokeChatInviteLink",chat_id=bot.CHANNEL,invite_link=ln["link"])
        self.assertIsNone(iv.get_link(self.db,1))
        self.assertEqual(tuple(self.db.execute("SELECT status,phone,bank FROM inv_pay").fetchone()),("cancelled",None,None))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM inv_joins WHERE status='cancelled'").fetchone()[0],2)
        for action in ("paid","verify","rej","banok"):
            self.press("iv:"+action+":1",99)
            self.assertIn("отменена",self.edit.call_args.args[2])
        self.assertEqual(iv.start_payouts(self.db),0)
        self.assertFalse(iv.banned(self.db,1))
        self.tg.return_value={"invite_link":"https://t.me/+second"}
        new=self.link()
        self.assertEqual(new["cap"],28)
        self.assertEqual(iv.counts(self.db,new["id"])["joined"],0)
        self.assertEqual(iv.register_join(self.db,new,33,True),"dup")
        self.press(yes)
        self.assertEqual(iv.get_link(self.db,1)["id"],new["id"])

    def test_delete_while_waiting_for_bank(self):
        ln=self.pending_payment(False)
        self.assertTrue(iv.waiting(self.db,1))
        self.press(self.removal(ln))
        self.assertFalse(iv.waiting(self.db,1))
        self.assertEqual(iv.start_payouts(self.db),0)
        self.assertFalse(iv.on_message(self.db,{"from":{"id":1},"chat":{"id":1},"text":"+7 000 000-00-00 Банк"}))

    def test_delete_preserves_paid_and_cancels_unrequested(self):
        ln=self.pending_payment()
        with patch.object(iv,"_in_channel",return_value=True):
            self.press("iv:paid:1",99)
            iv.register_join(self.db,ln,34,True)
            iv.check_due(self.db,self.t+7*86400)
        self.press(self.removal(ln))
        c=iv.counts(self.db,ln["id"])
        self.assertEqual((c["paid"],c["due"]),(100,0))
        self.assertEqual(iv.start_payouts(self.db),0)

    def test_expired_or_changed_confirmation(self):
        ln=self.link()
        yes=self.removal(ln)
        with patch.object(iv,"_now",return_value=self.t+601):
            self.press(yes)
        self.tg.assert_not_called()
        yes=self.removal(ln)
        iv.register_join(self.db,ln,33,True)
        self.press(yes)
        self.tg.assert_not_called()
        self.assertEqual(iv.get_link(self.db,1)["id"],ln["id"])

    def test_revoke_error_keeps_payments_and_link(self):
        ln=self.pending_payment()
        yes=self.removal(ln)
        self.tg.side_effect=bot.TgUncertain("timeout")
        self.press(yes)
        self.assertEqual(iv.get_link(self.db,1)["id"],ln["id"])
        self.assertEqual(iv.counts(self.db,ln["id"])["due"],100)
        self.assertEqual(self.db.execute("SELECT status FROM inv_pay").fetchone()[0],"wait")

    def test_decline_allows_voluntary_return_only(self):
        self.press("iv:no")
        home = str(bot.home_kb(self.db,1))
        self.assertIn(iv.NEUTRAL,home)
        self.assertNotIn(iv.CTA,home)
        self.assertNotIn("iv:open:jobs",str(bot.pb_result_kb(uid=1)))
        self.assertNotIn("iv:open",str(bot.professions_kb(1,self.db,back=True)))
        self.assertFalse(iv.ann_due(self.db,self.t+2*86400))
        self.press("iv:open")
        self.assertEqual(self.link_buttons()["💸 Получить свою ссылку"],"iv:get:menu")
        self.press("iv:get:menu")
        self.assertIn("Мой заработок",str(bot.home_kb(self.db,1)))
        self.assertNotIn("iv:quiet",str(self.edit.call_args))
        self.followup()
        self.send.assert_not_called()

    def test_deleted_link_returns_quietly_including_legacy_deletions(self):
        ln=self.link()
        self.press(self.removal(ln))
        self.assertIn(iv.NEUTRAL,str(bot.home_kb(self.db,1)))
        self.db.execute("DELETE FROM inv_ann WHERE user_id=1")
        self.db.execute("DELETE FROM inv_followup WHERE user_id=1")
        self.assertIn(iv.NEUTRAL,str(bot.home_kb(self.db,1)))
        self.assertNotIn("iv:open:jobs",str(bot.pb_result_kb(uid=1)))
        self.tg.return_value={"invite_link":"https://t.me/+new"}
        self.press("iv:get:menu")
        self.assertNotEqual(iv.get_link(self.db,1)["id"],ln["id"])
        self.assertFalse(self.db.execute("SELECT 1 FROM inv_followup").fetchone())

    def test_admin_ban_blocks_reentry_even_after_statistics_reset(self):
        self.pending_payment()
        iv._st_set(self.db,"iv:post:45","digest")
        self.press("iv:ban:1",99)
        self.assertFalse(iv.banned(self.db,1))
        self.press("iv:banok:1",99)
        self.add(2)
        self.press("iv:no",2)
        for reset in (False,True):
            if reset:
                iv.reset_all(self.db)
            self.assertTrue(iv.banned(self.db,1))
            self.assertIn(iv.NEUTRAL,str(bot.home_kb(self.db,2)))
            home=str(bot.home_kb(self.db,1))
            for label in (iv.NEUTRAL,iv.CTA,"iv:wallet","iv:open"):
                self.assertNotIn(label,home)
            self.tg.reset_mock()
            self.edit.reset_mock()
            for action in ("iv:open","iv:wallet","iv:get:post45","iv:get:menu","iv:get:ann","iv:link"):
                self.press(action)
            self.edit.assert_not_called()
            self.assertTrue(iv.start_from_post(self.db,1,1,"ivpost_45"))
            self.assertIn("недоступна",self.send.call_args.args[1])
            with self.assertRaises(PermissionError):
                iv.create_link(self.db,1,"blocked")
            self.tg.assert_not_called()
            self.assertIsNone(iv.get_link(self.db,1))
            self.assertFalse(iv.ann_due(self.db,self.t+86400*2))

    def test_rejection_without_ban_keeps_access(self):
        self.pending_payment()
        self.press("iv:rej:1",99)
        self.assertFalse(iv.banned(self.db,1))
        self.assertIn("Мой заработок",str(bot.home_kb(self.db,1)))

    def test_terms_back_and_support(self):
        self.press("iv:terms:salary")
        self.assertIn("https://t.me/de1aide1o",str(self.edit.call_args))
        self.press("iv:back:salary")
        self.assertIn("iv:get:salary",str(self.edit.call_args))

    def test_post_attribution_excludes_admin_manual_demo(self):
        iv.attach_post_button(self.db,45,iv.DIGEST,"digest")
        for uid in (1,1,99):
            iv.start_from_post(self.db,uid,uid,"ivpost_45")
        self.press("iv:get:post45")
        ln=iv.get_link(self.db,1)
        iv.register_join(self.db,ln,101,True)
        iv.register_join(self.db,ln,-10,True,demo=1)
        for owner in (99,None):
            self.tg.return_value={"invite_link":"https://t.me/+"+str(owner)}
            other=iv.create_link(self.db,owner,"manual")
            iv.register_join(self.db,other,110+other["id"],True)
        result=iv.stats_line(self.db)
        for item in ("Из публикаций — 1","Дайджест — 1 / 1 / 1","№45 — 1","создано ссылок — 1","Вступили — 1"):
            self.assertIn(item,result)

    def test_rate_upgrade_preserves_old_joins_and_personal_link(self):
        db = self.db
        ln = self.link()
        db.execute("UPDATE inv_links SET price=50")
        db.execute("INSERT INTO inv_links(owner,price,link) VALUES(NULL,50,'custom')")
        db.execute("DROP TABLE inv_joins")
        db.executescript(iv.SCHEMA)
        db.execute("INSERT INTO inv_joins(user_id,link_id,joined_at,status) VALUES(2,?,?,'wait')",
                   (ln["id"], self.t))
        db.commit()
        iv.migrate_rewards(db)
        iv.migrate_rewards(db)
        active = iv.get_link(db, 1)
        self.assertEqual((active["price"], active["link"]), (100, ln["link"]))
        self.assertEqual(db.execute("SELECT price FROM inv_links WHERE owner IS NULL").fetchone()[0], 50)
        self.assertEqual(iv.register_join(db, active, 3, True), "wait")
        self.assertIn("На проверке — 150 ₽", iv.wallet(db, active))
        with patch.object(iv, "_in_channel", return_value=True):
            iv.check_due(db, self.t+7*86400)
            self.assertIn("150 ₽", iv.menu_btn(1, db)[0])
            self.assertEqual(iv.start_payouts(db), 1)
            self.assertEqual(db.execute("SELECT amount FROM inv_pay").fetchone()[0], 150)
            self.assertIn("к выплате сейчас — 150 ₽", iv.stats_line(db))

    def test_month_budget_and_copy(self):
        import posting
        self.assertEqual((iv.PRICE, iv.CAP, iv.MONTH_CAP, iv.MONTH_BUDGET), (100,30,100,10000))
        for label in (iv.CTA, iv.DIGEST, iv.INDEX, iv.ARTICLE, posting.BUTTON_CHOICES["friend"],
                      posting.BUTTON_CHOICES["colleague"], posting.BUTTON_CHOICES["bot_colleague"]):
            self.assertIn("3 000 ₽", label)
        for msg in (iv.announcement(), iv.terms_text()):
            self.assertIn("100 ₽", msg)
            self.assertIn("3 000 ₽", msg)
        ln = self.link()
        self.db.executemany("INSERT INTO inv_joins(user_id,joined_at,status,reward) VALUES(?,?,'ok',100)",
                            [(uid,self.t) for uid in range(1000,1099)])
        self.assertTrue(iv.month_closed(self.db, price=101))
        self.assertEqual(iv.register_join(self.db, ln, 4, True), "wait")
        self.assertEqual(iv.register_join(self.db, ln, 5, True), "month")

    def report(self, days=10, since=0):
        return iv.referral_report(self.db, since, "тест", self.t+days*86400)

    def test_private_stats_command_and_no_contact_data(self):
        self.link()
        self.send.reset_mock()
        iv.on_admin(self.db,1,1,"/priglas_stats",[])
        iv.on_admin(self.db,-23,99,"/priglas_stats",[])
        self.send.assert_not_called()
        with patch.object(bot.PO, "B", bot):
            bot.handle(self.db, {"message":{"chat":{"type":"private","id":99},"from":{"id":99},
                                         "text":"/priglas_stats неделя","message_id":501}})
        self.send.assert_called_once()
        uid,text=self.send.call_args.args[:2]
        self.assertEqual(uid,99)
        self.assertIn("за 7 дней",text)
        self.assertIn("Привели хотя бы одного — 0/1",text)
        self.assertIn("Из них привели второго — нет наблюдений",text)
        self.assertNotIn("https://",text)
        self.assertLess(len(text),3900)

    def test_channel_only_prior_departure_vs_genuine_first_join(self):
        ln=self.link()
        def change(uid, old, new, offset, with_link=False):
            cm={"chat":{"id":-100111,"username":"delaidelojob"},"date":self.t+offset,
                "old_chat_member":{"status":old,"user":{"id":uid}},
                "new_chat_member":{"status":new,"user":{"id":uid}}}
            if with_link:
                cm["invite_link"]={"invite_link":ln["link"]}
            bot.handle(self.db,{"chat_member":cm})
        change(55,"left","member",-300)
        change(55,"member","left",-200)
        change(55,"left","member",0,True)
        self.send.assert_not_called()
        change(56,"left","member",1,True)
        change(56,"left","member",1,True)
        self.send.assert_called_once()
        self.assertIsNone(bot.get_user(self.db,55))
        self.assertIsNone(bot.get_user(self.db,56))
        self.assertEqual(iv.counts(self.db,ln["id"])["repeat"],1)
        self.assertEqual(iv.counts(self.db,ln["id"])["waiting"],100)
        self.assertIn("Не засчитано повторных вступлений — 1",self.report())
        with patch.object(iv,"_in_channel",return_value=True):
            iv.check_due(self.db,self.t+604802)
            self.assertEqual(iv.start_payouts(self.db),1)
        self.assertEqual(self.db.execute("SELECT amount FROM inv_pay").fetchone()[0],100)

    def test_later_channel_event_does_not_disqualify_earlier_join(self):
        ln=self.link()
        self.db.execute("INSERT INTO channel_only_events VALUES(?,?,0)",(self.t+100,55))
        self.assertEqual(iv.register_join(self.db,ln,55,True,ts=self.t),"wait")

    def test_conversion_from_announcement_excludes_old_owners(self):
        self.add(2)
        self.link()
        with patch.object(bot.time,"time",return_value=self.t+20):
            iv.send_ann(self.db,1)
            iv.send_ann(self.db,2)
        self.tg.return_value={"invite_link":"https://t.me/+two"}
        with patch.object(iv,"_now",return_value=self.t+60):
            self.press("iv:get:ann",2)
        self.assertIn("После анонса получили первую ссылку — 1/2",self.report())

    def test_report_first_links_only_and_mature_window(self):
        ln=self.link()
        iv.register_join(self.db,ln,30,True,ts=self.t+10)
        iv.register_join(self.db,ln,31,True,ts=self.t+20)
        self.add(2)
        self.tg.return_value={"invite_link":"https://t.me/+two"}
        with patch.object(iv,"_now",return_value=self.t+86400):
            self.press("iv:get:menu",2)
        iv.register_join(self.db,ln,32,True,demo=1)
        self.assertIn("Привели первого за 48 ч — 1/1",self.report(2))
        self.assertIn("Ещё не прошло 48 ч — 1",self.report(2))
        self.assertIn("Привели хотя бы одного — 1/2",self.report(2))
        self.assertIn("Из них привели второго — 1/1",self.report(2))
        self.assertIn("Всего — 2",self.report(2))
        self.assertIn("Привели хотя бы одного — 0/1",self.report(3,self.t+1))
        self.assertIn("Привели первого за 48 ч — 1/2",self.report(3))

    def test_progress_message_click_attribution_and_dedupe(self):
        ln=self.link()
        self.send.return_value={"message_id":88}
        with patch.object(bot.time,"time",return_value=self.t):
            iv.register_join(self.db,ln,30,True)
            self.press("iv:link:walletlink")
            self.assertIn("После отметки — 0/1",self.report())
            self.press("iv:link")
            self.press("iv:link")
            self.assertIn("После отметки — 1/1",self.report())
            self.assertIn("Всего — 1",self.report())
            self.send.return_value={"message_id":89}
            with patch.object(iv,"_in_channel",return_value=True):
                iv.check_due(self.db,self.t+604800)
            self.assertIn("После проверки — 0/1",self.report())
            iv.callback(self.db,1,1,89,"iv:link")
            self.assertIn("После проверки — 1/1",self.report())

    def test_report_followup_window_and_link_identity(self):
        ln=self.link()
        with patch.object(bot.time,"time",return_value=self.t+2*86400):
            self.followup()
        iv.register_join(self.db,ln,31,True,ts=self.t+3*86400)
        self.assertIn("после напоминания — нет наблюдений",self.report(3))
        self.assertIn("после напоминания — 1/1",self.report(4))
        self.db.execute("UPDATE inv_joins SET joined_at=?",(self.t+4*86400+1,))
        self.assertIn("после напоминания — 0/1",self.report(5))

    def test_stats_paid_old_link_not_reattributed_after_reissue(self):
        ln=self.pending_payment()
        with patch.object(iv,"_in_channel",return_value=True):
            self.press("iv:paid:1",99)
        self.press(self.removal(ln))
        self.tg.return_value={"invite_link":"https://t.me/+other"}
        self.press("iv:get:menu")
        stats=iv.stats_line(self.db)
        self.assertIn("Из анонса привели — 1",stats)
        self.assertIn("Меню — 0 / 1 / 0",stats)
        self.db.execute("DELETE FROM state WHERE key LIKE 'iv:source:%'")
        self.assertIn("Из анонса привели — 1",iv.stats_line(self.db))
        self.assertIn("Получили первую ссылку за период — 1",self.report())
        self.assertIn("Выплаты за период — 100 ₽ · получателей — 1",self.report())
        self.assertNotIn("Банк",self.report())

    def test_report_uncertain_delivery_not_a_click(self):
        ln=self.link()
        with patch.object(bot.time,"time",return_value=self.t):
            self.send.side_effect=bot.TgUncertain("timeout")
            iv.register_join(self.db,ln,30,True)
        self.assertIn("Telegram не подтвердил отправку сообщений — 1",self.report())
        self.assertIn("После отметки — нет наблюдений",self.report())

    def test_report_excludes_admin_demo_manual_and_repeat(self):
        ln=self.link()
        iv.register_join(self.db,ln,1,True)
        iv.register_join(self.db,ln,-100,True,demo=1)
        self.add(3,baseline=True)
        iv.register_join(self.db,ln,3,True)
        for i,owner in enumerate((99,None)):
            self.tg.return_value={"invite_link":"https://t.me/+a"+str(i)}
            iv.register_join(self.db,iv.create_link(self.db,owner,"other"),90+i,True)
        self.assertIn("Всего — 0",self.report())
        self.assertIn("Получили первую ссылку за период — 1",self.report())

    def test_progress_exact_levels_no_extra_messages(self):
        ln = self.link()
        for n in range(1,31):
            self.send.reset_mock()
            uid = 200+n
            self.assertEqual(iv.register_join(self.db,ln,uid,True),"wait")
            self.assertEqual(iv.register_join(self.db,ln,uid,True),"dup")
            if n not in (1,3,5,10,20,30):
                self.send.assert_not_called()
                continue
            self.send.assert_called_once()
            owner,text,kb = self.send.call_args.args
            self.assertEqual(owner,1)
            self.assertIn("К выплате — 0 ₽",text)
            self.assertIn("На проверке — "+iv._rub(n*100),text)
            self.assertEqual("iv:link" in str(kb), n<30)
            self.assertEqual("🎯" in text,n<30)
            if n==1:
                self.assertIn("200 ₽",text)
            if n==3:
                self.assertIn("3 друга",text)
                self.assertIn("500 ₽",text)
                self.assertIn("ещё 2 приглашения",text)
                self.assertEqual(text.count("проверку"),1)
        self.press("iv:wallet")
        self.assertNotIn("📤 Пригласить друзей",self.link_buttons())
        self.assertNotIn(ln["link"],self.edit.call_args.args[2])
        self.assertIn("История выплат",self.edit.call_args.args[3]["inline_keyboard"][0][0]["text"])

    def test_progress_no_replay_after_exit_and_delivery_timeout(self):
        ln = self.link()
        self.send.side_effect = bot.TgUncertain("timeout")
        for uid in (51,52,53):
            iv.register_join(self.db,ln,uid,True)
        self.assertEqual(self.send.call_count,2)
        self.send.side_effect = None
        self.send.reset_mock()
        self.db.execute("UPDATE inv_joins SET status='left' WHERE user_id=52")
        iv.start_immediate(self.db)
        iv.register_join(self.db,ln,54,True)
        self.send.assert_not_called()

    def test_progress_pre_upgrade_milestone(self):
        ln = self.link()
        self.db.executemany("INSERT INTO inv_joins(user_id,link_id,status,reward) VALUES(?,?,'wait',100)",
                            [(uid,ln["id"]) for uid in range(10,15)])
        iv._st_set(self.db,"iv:levels_ready",None)
        iv.start_immediate(self.db)
        self.db.execute("UPDATE inv_joins SET status='left' WHERE user_id=10")
        iv.register_join(self.db,ln,15,True)
        self.send.assert_not_called()

    def test_progress_mixed_rates_and_batched_check(self):
        ln = self.link()
        for uid in (10,11):
            iv.register_join(self.db,ln,uid,True)
        self.db.execute("UPDATE inv_joins SET reward=50 WHERE user_id=10")
        self.send.reset_mock()
        with patch.object(iv,"_in_channel",return_value=True):
            iv.check_due(self.db,self.t+604800)
            iv.check_due(self.db,self.t+604800)
        self.send.assert_called_once()
        self.assertIn("Начислено 150 ₽",self.send.call_args.args[1])
        self.assertIn("К выплате — 150 ₽",self.send.call_args.args[1])
        iv.register_join(self.db,ln,12,True)
        text = self.send.call_args.args[1]
        self.assertIn("получится 250 ₽",text)
        self.assertIn("450 ₽ за 5 друзей",text)

    def test_progress_goal_after_first_and_second_payment(self):
        ln = self.pending_payment()
        with patch.object(iv,"_in_channel",return_value=True):
            self.send.reset_mock()
            self.press("iv:paid:1",99)
            self.press("iv:paid:1",99)
            self.send.assert_called_once()
            text = self.send.call_args.args[1]
            self.assertIn("первой выплатой",text)
            self.assertIn("Выплачено — 100 ₽",text)
            self.assertIn("К выплате — 0 ₽",text)
            iv.register_join(self.db,ln,34,True)
            iv.check_due(self.db,self.t+604800)
            iv.register_join(self.db,ln,35,True)
            text = self.send.call_args.args[1]
            for value in ("Выплачено — 100 ₽","К выплате — 100 ₽","На проверке — 100 ₽","получится 300 ₽","500 ₽ за 5"):
                self.assertIn(value,text)
            iv.start_payouts(self.db)
            iv.on_message(self.db,{"from":{"id":1},"chat":{"id":1},"text":"+7 000 000-00-00 Банк"})
            self.press("iv:paid:2",99)
            self.assertNotIn("первой выплатой",self.send.call_args.args[1])
            self.assertIn("Выплачено — 200 ₽",self.send.call_args.args[1])

    def test_progress_custom_cap_and_closed_month(self):
        ln = self.link()
        self.db.execute("UPDATE inv_links SET cap=4 WHERE owner=1")
        ln = iv.get_link(self.db,1)
        for uid in (10,11,12):
            iv.register_join(self.db,ln,uid,True)
        self.assertIn("400 ₽ за 4 друзей",self.send.call_args.args[1])
        iv.register_join(self.db,ln,13,True)
        self.assertIn("Все места",self.send.call_args.args[1])
        self.assertNotIn("iv:link",str(self.send.call_args.args[2]))
        self.db.execute("UPDATE inv_links SET cap=40 WHERE owner=1")
        with patch.object(iv,"month_closed",return_value=True), patch.object(iv,"_in_channel",return_value=True):
            iv.check_due(self.db,self.t+604800)
            self.assertNotIn("iv:link",str(self.send.call_args.args[2]))
            self.assertIn("Набор на этот месяц закрыт",self.send.call_args.args[1])
            self.press("iv:wallet")
            self.assertNotIn("📤 Пригласить друзей",self.link_buttons())

    def test_progress_reissued_link_no_second_first(self):
        ln = self.pending_payment()
        with patch.object(iv,"_in_channel",return_value=True):
            self.press("iv:paid:1",99)
            self.press(self.removal(ln))
            self.tg.return_value={"invite_link":"https://t.me/+second"}
            new=self.link()
            self.send.reset_mock()
            iv.register_join(self.db,new,55,True)
            self.send.assert_not_called()
            iv.check_due(self.db,self.t+604800)
            iv.start_payouts(self.db)
            iv.on_message(self.db,{"from":{"id":1},"chat":{"id":1},"text":"+7 000 000-00-00 Банк"})
            self.press("iv:paid:2",99)
            self.assertNotIn("первой выплатой",self.send.call_args.args[1])
            self.assertIn("Выплата отправлена",self.send.call_args.args[1])

    def test_progress_personal_cap_blocks_invites_after_payment(self):
        ln=self.pending_payment()
        self.db.execute("UPDATE inv_links SET cap=1 WHERE id=?", (ln["id"],))
        with patch.object(iv,"_in_channel",return_value=True):
            self.press("iv:paid:1",99)
        self.assertIn("первой выплатой",self.send.call_args.args[1])
        self.assertNotIn("iv:link",str(self.send.call_args.args[2]))
        self.assertNotIn("нового друга",self.send.call_args.args[1])

    def test_progress_no_real_levels_for_demo_or_manual_links(self):
        ln=self.link()
        iv.register_join(self.db,ln,-500,True,demo=1)
        self.tg.return_value={"invite_link":"https://t.me/+manual"}
        manual=iv.create_link(self.db,None,"manual")
        iv.register_join(self.db,manual,55,True)
        self.send.assert_not_called()
        self.assertIsNone(iv._st_get(self.db,"iv:level:1:1"))

    def test_progress_monday_moscow(self):
        # Sunday 21:01 UTC = Monday 00:01 Moscow, January 4, 2027.
        now = iv.calendar.timegm((2027,1,3,21,1,0))
        self.assertEqual(iv.next_collection(self.db,now),"04.01")
        iv._st_set(self.db,"iv:paid_week","2027-01")
        self.assertEqual(iv.next_collection(self.db,now),"11.01")

    def test_progress_no_assurance_existing_application(self):
        ln = self.pending_payment()
        iv.register_join(self.db,ln,34,True)
        with patch.object(iv,"_in_channel",return_value=True):
            iv.check_due(self.db,self.t+604800)
        self.assertIn("не входит",self.send.call_args.args[1])
        self.assertNotIn("Следующий сбор",self.send.call_args.args[1])

    def test_one_invite_verified_once_and_paid(self):
        ln=self.link()
        self.assertEqual(iv.register_join(self.db,ln,2,True),"wait")
        self.assertEqual(iv.register_join(self.db,ln,2,True),"dup")
        with patch.object(iv,"_in_channel",return_value=True):
            iv.check_due(self.db,self.t+7*86400-1)
            self.assertEqual(iv.start_payouts(self.db),0)
            iv.check_due(self.db,self.t+7*86400)
            self.assertEqual(iv.start_payouts(self.db),1)
            self.assertEqual(iv.start_payouts(self.db),0)
            self.assertTrue(iv.on_message(self.db,{"from":{"id":1},"chat":{"id":1},"text":"+7 000 000-00-00 Банк"}))
        self.press("iv:paid:1")
        self.assertEqual(self.db.execute("SELECT status FROM inv_pay").fetchone()[0],"wait")
        with patch.object(iv,"_in_channel",return_value=False):
            self.press("iv:paid:1",99)
            self.assertEqual(self.db.execute("SELECT status FROM inv_pay").fetchone()[0],"wait")
        with patch.object(iv,"_in_channel",return_value=True):
            self.press("iv:paid:1",99)
        self.assertEqual(tuple(self.db.execute("SELECT amount,status,phone,bank FROM inv_pay").fetchone()),(100,"paid",None,None))
        self.assertIn("Выплачено — 100 ₽",iv.wallet(self.db,ln))
        self.assertIn("к выплате сейчас — 0 ₽",iv.stats_line(self.db))

    def test_left_and_owner_checks(self):
        ln=self.link()
        for uid in (2,3):
            iv.register_join(self.db,ln,uid,True)
        with patch.object(iv,"_in_channel",side_effect=[False,True,False,None,True]):
            iv.check_due(self.db,self.t+604800)
            self.assertEqual(iv.counts(self.db,ln["id"])["left"],1)
            self.assertEqual(iv.start_payouts(self.db),0)
            self.assertEqual(iv.start_payouts(self.db),0)
            self.assertEqual(iv.start_payouts(self.db),1)

    def test_self_repeat_and_month_limit(self):
        ln=self.link()
        self.add(2,baseline=True)
        self.assertEqual(iv.register_join(self.db,ln,1,True),"self")
        self.assertEqual(iv.register_join(self.db,ln,2,True),"repeat")
        with patch.object(iv,"MONTH_CAP",1):
            self.assertEqual(iv.register_join(self.db,ln,3,True),"wait")
            self.assertEqual(iv.register_join(self.db,ln,4,True),"month")
            self.assertEqual(iv.month_used(self.db),1)

    def test_same_phone_flag(self):
        for uid in (1,2):
            self.db.execute("INSERT INTO inv_pay(owner,phone,status) VALUES(?,?,?)",(uid,"+70000000000","wait"))
        self.assertIn("номер СБП",str(iv.flags(self.db,1)))

    def test_numeric_channel_and_leave(self):
        ln=self.link()
        event={"chat":{"id":-100123},"old_chat_member":{"status":"left","user":{"id":2}},
               "new_chat_member":{"status":"member","user":{"id":2}},"invite_link":{"invite_link":ln["link"]}}
        with patch.object(bot,"CHANNEL","-100123"):
            iv.on_chat_member(self.db,event)
            self.assertEqual(iv.counts(self.db,ln["id"])["wait"],1)
            event["old_chat_member"],event["new_chat_member"]=event["new_chat_member"],event["old_chat_member"]
            iv.on_chat_member(self.db,event)
            self.assertEqual(iv.counts(self.db,ln["id"])["left"],1)

    def test_inferred_join_uses_first_confirmation(self):
        self.db.execute("INSERT INTO users(id,first_seen) VALUES(2,?)",(self.t,))
        mb.observe(self.db,2,False,self.t,initial=True)
        mb.observe(self.db,2,True,self.t+100,initial=False)
        self.assertEqual([x["id"] for x in iv.ann_due(self.db,self.t+86400+99)],[1])
        self.assertEqual([x["id"] for x in iv.ann_due(self.db,self.t+86400+100)],[1,2])

    def test_demo_cannot_trigger_automatic_payout(self):
        ln=self.link()
        iv.register_join(self.db,ln,-11,True,demo=1)
        iv.check_due(self.db,self.t+604800)
        self.assertEqual(iv.start_payouts(self.db),0)

    def test_referrer_from_previous_period(self):
        iv.attach_post_button(self.db,46,iv.INDEX,"index")
        with patch.object(bot.time,"time",return_value=self.t):
            self.press("iv:get:post46")
        iv.register_join(self.db,iv.get_link(self.db,1),2,True,ts=self.t+100)
        self.assertIn("Индексация — 0 / 0 / 1",iv.stats_line(self.db,self.t+1))
