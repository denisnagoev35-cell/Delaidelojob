import json
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import bot
import anketa as AN
import delivery as DL
import podbor as PB

class ReliabilityTest(unittest.TestCase):
    def setUp(self):
        self.c=bot.db_connect(":memory:")
        AN.init(bot)
        bot.IV.init(bot)
        now=int(time.time())
        self.c.execute("INSERT INTO users(id,source,first_seen,last_seen) VALUES(1,'direct',?,?)",(now,now))
        self.c.commit()
        self.q={"prof":"cook","place":"msk","salary":0,"exp":"none","schedule":"any"}
        self.d={"prof":"cook","name":"Test","place":"msk","consent":now,"exp":"none","salary":0}

    def tearDown(self):
        self.c.close()

    def old_profile(self):
        self.c.execute("INSERT INTO anketa(user_id,data,created,chat_id,message_id,active) VALUES(1,?,?,'chat',10,1)",(json.dumps(self.d),int(time.time())))
        self.c.commit()

    def test_new_anketa_funnel_records_real_successes_only(self):
        with patch.object(AN,"MODE","on"), patch.object(bot,"send"), patch.object(bot,"edit"):
            AN.start(self.c,1,1)
            AN.callback(self.c,{"from":{"id":1}},1,1,5,"an:ok")
            AN.preview(self.c,1,1,self.d)
        self.assertEqual(bot.anketa_funnel(self.c),"Открыли 1 → начали 1 → заполнили 1 → опубликовали 0")
        with patch.object(AN,"MODE","on"),patch.object(AN,"post",side_effect=bot.TgError("timeout")),patch.object(bot,"send"):
            self.assertFalse(AN.publish(self.c,1,1,self.d))
        self.assertEqual(bot.anketa_funnel(self.c),"Открыли 1 → начали 1 → заполнили 1 → опубликовали 0")
        with patch.object(AN,"MODE","on"),patch.object(AN,"post",return_value={"message_id":20}),patch.object(bot,"send"),patch.object(bot,"member",return_value=True),patch.object(AN,"emp_notify"),patch.object(AN,"fresh_after_publish"),patch.object(bot,"ADMIN_IDS",set()):
            AN.publish(self.c,1,1,self.d)
            AN.start(self.c,1,1)
        self.assertEqual(bot.anketa_funnel(self.c),"Открыли 1 → начали 1 → заполнили 1 → опубликовали 1")
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM events WHERE type='anketa_open'").fetchone()[0],1)

    def test_failed_profile_replacement_preserves_old_and_draft(self):
        self.old_profile()
        with patch.object(AN,"MODE","on"),patch.object(AN,"post",side_effect=bot.TgError("timeout")),patch.object(bot,"send") as send,patch.object(bot,"tg") as tg,patch.object(AN,"emp_notify") as notify:
            self.assertFalse(AN.publish(self.c,1,1,self.d))
            self.assertNotIn("Анкета опубликована",send.call_args.args[1])
            self.assertFalse(tg.called)
            self.assertFalse(notify.called)
        self.assertEqual([tuple(r) for r in self.c.execute("SELECT id,active,message_id FROM anketa")],[(1,1,10)])
        self.assertEqual(AN.st_get(self.c,"an:1")["prof"],"cook")
        self.assertFalse(self.c.execute("SELECT * FROM anketa_attempt").fetchall())

    def test_successful_replacement_activates_new_before_old_removal(self):
        self.old_profile()
        def delete(method,**kw):
            self.assertEqual(method,"deleteMessage")
            self.assertEqual(AN.my_anketa(self.c,1)["message_id"],20)
            return True
        with patch.object(AN,"MODE","on"),patch.object(AN,"post",return_value={"message_id":20}),patch.object(bot,"tg",side_effect=delete) as tg,patch.object(bot,"send") as send,patch.object(bot,"member",return_value=True),patch.object(AN,"emp_notify"),patch.object(AN,"fresh_after_publish"),patch.object(bot,"ADMIN_IDS",set()),patch.object(bot,"podbor_allowed",return_value=False):
            AN.publish(self.c,1,1,self.d)
            self.assertEqual(tg.call_count,1)
            self.assertIn("Анкета опубликована",send.call_args.args[1])
        self.assertEqual([tuple(r) for r in self.c.execute("SELECT id,active,message_id FROM anketa ORDER BY id")],[(1,0,10),(2,1,20)])
        self.assertFalse(AN.st_get(self.c,"an:1"))
        self.assertFalse(self.c.execute("SELECT * FROM anketa_cleanup").fetchall())
        self.assertFalse(self.c.execute("SELECT 1 FROM events WHERE type='anketa_created'").fetchone())

    def test_failed_old_removal_is_retried(self):
        self.old_profile()
        self.c.execute("INSERT INTO anketa(user_id,data,created,active) VALUES(1,?,0,0)",(json.dumps(self.d),))
        with patch.object(bot,"tg",side_effect=bot.TgError("timeout")):
            AN.activate_publication(self.c,1,2,"chat",20)
        self.assertEqual(AN.my_anketa(self.c,1)["message_id"],20)
        self.assertEqual(self.c.execute("SELECT message_id FROM anketa_cleanup").fetchone()[0],10)
        self.c.execute("UPDATE anketa_cleanup SET next_try=0")
        with patch.object(bot,"tg",return_value=True) as tg:
            AN.cleanup_tick(self.c)
            self.assertEqual(tg.call_count,1)
        self.assertFalse(self.c.execute("SELECT * FROM anketa_cleanup").fetchall())

    def test_uncertain_profile_blocks_duplicate_and_can_be_recovered(self):
        self.old_profile()
        with patch.object(AN,"MODE","on"),patch.object(AN,"post",side_effect=bot.TgUncertain("lost")) as post,patch.object(bot,"send"),patch.object(bot,"ADMIN_IDS",set()):
            self.assertFalse(AN.publish(self.c,1,1,self.d))
            self.assertFalse(AN.publish(self.c,1,1,self.d))
            self.assertEqual(post.call_count,1)
        self.assertEqual(AN.my_anketa(self.c,1)["id"],1)
        self.assertEqual(self.c.execute("SELECT status FROM anketa_attempt").fetchone()[0],"uncertain")
        with patch.object(bot,"send"),patch.object(bot,"tg",return_value=True),patch.object(AN,"emp_notify"):
            AN.recover_admin(self.c,99,["2","20"])
        self.assertEqual(AN.my_anketa(self.c,1)["message_id"],20)
        self.assertFalse(self.c.execute("SELECT * FROM anketa_attempt").fetchall())

    def test_restart_marks_publication_inflight_uncertain(self):
        self.c.execute("INSERT INTO anketa_attempt VALUES(1,12,'chat','sending',1)")
        AN.recover_publications(self.c)
        self.assertEqual(self.c.execute("SELECT status FROM anketa_attempt").fetchone()[0],"uncertain")

    def vacancy_setup(self):
        mid=100
        t=int(time.time())
        body="Повар, Москва, ставка 5 000 ₽, без опыта"
        self.c.execute("INSERT INTO posts(message_id,date,text,tags,closed) VALUES(?,?,?,?,0)",(mid,t,body,""))
        PB.store(self.c,mid,t,body,{"profs":["cook"],"cities":["Москва"],"sal_min":5000,"unit":"shift","noexp":1,"kind":"vacancy"},"rules")
        self.c.execute("INSERT INTO subs(user_id,query,active,created) VALUES(1,?,1,?)",(json.dumps(self.q),t))
        self.c.commit()
        return self.c.execute("SELECT * FROM subs WHERE user_id=1").fetchone(),self.c.execute("SELECT v.*,p.text FROM vac v JOIN posts p USING(message_id)").fetchone()

    def test_failed_vacancy_send_retries_from_durable_queue_once(self):
        sub,r=self.vacancy_setup()
        with patch.object(bot,"msk_now",return_value=time.gmtime(13*3600)),patch.object(bot,"member",return_value=True),patch.object(bot,"send",side_effect=bot.TgError("timeout")):
            self.assertEqual(bot.deliver(self.c,sub,r),"error")
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM sub_queue").fetchone()[0],1)
        self.assertFalse(DL.seen(self.c,"vac",1,100))
        with patch.object(bot,"send") as send:
            self.assertEqual(bot.send_digest(self.c,1,force=True),1)
            self.assertEqual(bot.send_digest(self.c,1,force=True),0)
            self.assertEqual(bot.deliver(self.c,sub,r,force=True),"duplicate")
            self.assertEqual(send.call_count,1)
        self.assertFalse(self.c.execute("SELECT * FROM sub_queue").fetchall())

    def test_uncertain_vacancy_send_is_not_repeated(self):
        sub,r=self.vacancy_setup()
        with patch.object(bot,"send",side_effect=bot.TgUncertain("lost")):
            self.assertEqual(bot.deliver(self.c,sub,r,force=True),"uncertain")
        self.assertEqual(self.c.execute("SELECT status FROM mail_delivery WHERE kind='vac'").fetchone()[0],"uncertain")
        with patch.object(bot,"send") as send:
            self.assertEqual(bot.deliver(self.c,sub,r,force=True),"duplicate")
            self.assertEqual(bot.send_digest(self.c,1,force=True),0)
            self.assertFalse(send.called)

    def test_restart_never_resends_inflight_delivery(self):
        with tempfile.TemporaryDirectory() as t:
            path=t+"/bot.sqlite"
            db=bot.db_connect(path)
            DL.claim(db,"vac",1,[100])
            db.close()
            db=bot.db_connect(path)
            self.assertEqual(db.execute("SELECT status FROM mail_delivery").fetchone()[0],"uncertain")
            self.assertEqual(DL.claim(db,"vac",1,[100]),[])
            db.close()

    def employer_setup(self):
        self.old_profile()
        self.c.execute("INSERT INTO emp_subs(user_id,query,active) VALUES(2,?,1)",(json.dumps({"prof":"cook","place":"msk"}),))
        self.c.commit()
        return self.c.execute("SELECT * FROM emp_subs").fetchone(),self.c.execute("SELECT * FROM anketa").fetchone()

    def test_failed_employer_delivery_and_digest_keep_queue(self):
        sub,r=self.employer_setup()
        with patch.object(bot,"msk_now",return_value=time.gmtime(13*3600)),patch.object(bot,"send",side_effect=bot.TgError("timeout")),patch.object(AN,"public_text",return_value="candidate"):
            self.assertEqual(AN.emp_deliver(self.c,sub,r,self.d),"error")
            with self.assertRaises(bot.TgError):
                AN.emp_digest(self.c,2)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM emp_queue").fetchone()[0],1)
        with patch.object(bot,"send") as send:
            self.assertEqual(AN.emp_digest(self.c,2),1)
            self.assertEqual(AN.emp_digest(self.c,2),0)
            self.assertEqual(AN.emp_deliver(self.c,sub,r,self.d,force=True),"duplicate")
            self.assertEqual(send.call_count,1)

    def test_employer_digest_rechecks_query(self):
        sub,r=self.employer_setup()
        self.c.execute("INSERT INTO emp_queue VALUES(2,1,1)")
        self.c.execute("UPDATE emp_subs SET query=? WHERE user_id=2",(json.dumps({"prof":"bar","place":"msk"}),))
        with patch.object(bot,"send") as send:
            self.assertEqual(AN.emp_digest(self.c,2),0)
            self.assertFalse(send.called)

    def test_failed_digest_slot_retries_only_failed_user(self):
        t=int(time.time())
        for uid in (1,2):
            self.c.execute("INSERT INTO subs(user_id,query,active,created) VALUES(?,'{}',1,?)",(uid,t))
            self.c.execute("INSERT INTO sub_queue VALUES(?,?,?)",(uid,100+uid,t))
        calls=[]
        def sender(con,uid):
            calls.append(uid)
            if uid==1 and calls.count(uid)==1:
                raise bot.TgError("timeout")
        with patch.object(DL.time,"time",return_value=t):
            DL.run_slot(self.c,"vac","slot","digest_slot","sub_queue","subs",sender)
            DL.run_slot(self.c,"vac","slot","digest_slot","sub_queue","subs",sender)
        self.assertEqual(calls,[1,2])
        with patch.object(DL.time,"time",return_value=t+301):
            DL.run_slot(self.c,"vac","slot","digest_slot","sub_queue","subs",sender)
        self.assertEqual(calls,[1,2,1])
        self.assertFalse(self.c.execute("SELECT * FROM mail_jobs").fetchall())

    def test_non_idempotent_api_does_not_retry_lost_response(self):
        conn=Mock()
        conn.sock=object()
        conn.getresponse.side_effect=OSError("lost")
        with patch.object(bot,"_conn",return_value=conn),patch.object(bot.time,"sleep"):
            with self.assertRaises(bot.TgUncertain):
                bot.tg("sendMessage",chat_id=1,text="hello")
        self.assertEqual(conn.request.call_count,1)

    def test_connect_failure_before_send_can_retry(self):
        failed=Mock(); failed.sock=None; failed.connect.side_effect=OSError("offline")
        good=Mock(); good.sock=object(); good.getresponse.return_value.read.return_value=b'{"ok":true,"result":{"message_id":42}}'
        with patch.object(bot,"_conn",side_effect=[failed,good]),patch.object(bot.time,"sleep"):
            self.assertEqual(bot.tg("sendMessage",chat_id=1,text="hello")["message_id"],42)
        failed.request.assert_not_called()
        good.request.assert_called_once()

    def test_digest_overflow_keeps_items_not_actually_displayed(self):
        sub,r=self.vacancy_setup()
        t=int(time.time())
        for mid in range(101,112):
            body=f"Повар, Москва, ставка 5 000 ₽, кафе {mid}, без опыта"
            self.c.execute("INSERT INTO posts(message_id,date,text,tags,closed) VALUES(?,?,?,?,0)",(mid,t,body,""))
            PB.store(self.c,mid,t,body,{"profs":["cook"],"cities":["Москва"],"sal_min":5000,"unit":"shift","noexp":1,"kind":"vacancy"},"rules")
        for mid in range(100,112):
            self.c.execute("INSERT INTO sub_queue VALUES(1,?,?)",(mid,t))
        with patch.object(bot,"send") as send:
            self.assertEqual(bot.send_digest(self.c,1,force=True),10)
            self.assertEqual(self.c.execute("SELECT COUNT(*) FROM sub_queue").fetchone()[0],2)
            self.assertIn("Ещё 2",send.call_args.args[1])
            self.assertEqual(bot.send_digest(self.c,1,force=True),2)
            self.assertEqual(send.call_count,2)
        self.assertFalse(self.c.execute("SELECT * FROM sub_queue").fetchall())

    def test_employer_digest_overflow_not_discarded(self):
        self.c.execute("INSERT INTO emp_subs(user_id,query,active) VALUES(2,'{}',1)")
        for aid in range(1,13):
            self.c.execute("INSERT INTO anketa(id,user_id,data,created,active) VALUES(?,?,?,1,1)",(aid,100+aid,json.dumps(self.d)))
            self.c.execute("INSERT INTO emp_queue VALUES(2,?,1)",(aid,))
        with patch.object(bot,"send") as send:
            self.assertEqual(AN.emp_digest(self.c,2),10)
            self.assertEqual(self.c.execute("SELECT COUNT(*) FROM emp_queue").fetchone()[0],2)
            self.assertEqual(AN.emp_digest(self.c,2),2)
            self.assertEqual(send.call_count,2)
        self.assertFalse(self.c.execute("SELECT * FROM emp_queue").fetchall())

    def test_test_mailing_preview_does_not_touch_real_queue(self):
        sub,r=self.vacancy_setup()
        self.c.execute("INSERT INTO sub_queue VALUES(1,999,1)")
        with patch.object(bot.PB,"match",return_value=([(r,[])],[])),patch.object(bot,"send") as send:
            bot.on_testrass(self.c,{"from":{"id":1},"chat":{"id":1}})
            self.assertGreaterEqual(send.call_count,6)
        self.assertEqual([x[0] for x in self.c.execute("SELECT message_id FROM sub_queue")],[999])
        self.assertFalse(self.c.execute("SELECT * FROM mail_delivery").fetchall())

    def test_followup_known_error_retains_state_and_retries(self):
        self.old_profile()
        now=int(time.time())
        AN.st_set(self.c,"anf:1",{"aid":1,"q":self.q,"ts":now-21*3600})
        with patch.object(AN,"fresh_vacs",return_value=[{"message_id":100}]),patch.object(bot,"vac_line",return_value="vac"),patch.object(bot,"podbor_allowed",return_value=False),patch.object(bot,"send",side_effect=bot.TgError("timeout")):
            self.assertEqual(AN.followup_tick(self.c,force_uid=1),0)
        self.assertTrue(AN.st_get(self.c,"anf:1"))
        with patch.object(AN,"fresh_vacs",return_value=[{"message_id":100}]),patch.object(bot,"vac_line",return_value="vac"),patch.object(bot,"podbor_allowed",return_value=False),patch.object(bot,"send") as send:
            self.assertEqual(AN.followup_tick(self.c,force_uid=1),1)
            self.assertEqual(AN.followup_tick(self.c,force_uid=1),0)
            self.assertEqual(send.call_count,1)

    def test_delete_profile_data_even_if_public_cleanup_fails(self):
        self.old_profile()
        with patch.object(bot,"tg",side_effect=bot.TgError("timeout")):
            self.assertFalse(AN.delete_all(self.c,1))
        self.assertFalse(self.c.execute("SELECT * FROM anketa").fetchall())
        self.assertEqual(self.c.execute("SELECT message_id FROM anketa_cleanup").fetchone()[0],10)

    def test_delivery_failure_does_not_skip_other_subscribers(self):
        sub,r=self.vacancy_setup()
        self.c.execute("INSERT INTO subs(user_id,query,active,created) VALUES(2,?,1,1)",(json.dumps(self.q),))
        calls=[]
        def deliver(con,s,offer):
            calls.append(s["user_id"])
            self.assertEqual(con.execute("SELECT COUNT(*) FROM sub_queue").fetchone()[0],2)
            if s["user_id"]==1: raise bot.TgError("timeout")
        with patch.object(bot,"podbor_allowed",return_value=True),patch.object(bot,"deliver",side_effect=deliver):
            bot.notify_subscribers(self.c,100)
        self.assertEqual(calls,[1,2])

    def test_scheduled_publication_is_claimed_before_sending(self):
        import posting
        posting.init(bot)
        self.c.execute("INSERT INTO post_queue(uid,at,text,status) VALUES(1,1,'test','wait')")
        row=self.c.execute("SELECT * FROM post_queue").fetchone()
        def uncertain(con,text,fid):
            self.assertEqual(con.execute("SELECT status FROM post_queue").fetchone()[0],"sending")
            raise bot.TgUncertain("response lost")
        with patch.object(posting,"_to_channel",side_effect=uncertain) as post,patch.object(bot,"send"),patch.object(bot,"ADMIN_IDS",set()):
            posting._publish_q(self.c,row)
            posting._publish_q(self.c,row)
            self.assertEqual(post.call_count,1)
        self.assertEqual(self.c.execute("SELECT status FROM post_queue").fetchone()[0],"uncertain")
        self.c.execute("UPDATE post_queue SET status='sending'")
        posting.recover_publications(self.c)
        self.assertEqual(self.c.execute("SELECT status FROM post_queue").fetchone()[0],"uncertain")

    def test_digest_photo_does_not_reupload_after_unknown_response(self):
        import digest
        digest.init(bot)
        with patch.object(digest,"cover_id",return_value=("file-id","stamp")),patch.object(bot,"tg",side_effect=bot.TgUncertain("lost")),patch.object(digest,"upload_photo") as upload:
            with self.assertRaises(bot.TgUncertain):
                digest.send(self.c,1,"text")
            upload.assert_not_called()

    def test_uncertain_full_result_is_not_repeated(self):
        self.c.execute("INSERT INTO pending_full VALUES(1,1,'cook')")
        with patch.object(bot,"full_text",return_value="text"),patch.object(bot,"send",side_effect=bot.TgUncertain("lost")) as send:
            bot.complete_pending(self.c,1)
            bot.complete_pending(self.c,1)
            self.assertEqual(send.call_count,1)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM events WHERE type='full_uncertain'").fetchone()[0],1)

    def test_blocked_full_retained_until_private_unblock(self):
        self.c.execute("INSERT INTO pending_full VALUES(1,1,'cook')")
        self.c.commit()
        with patch.object(bot,"full_text",return_value="text"),patch.object(bot,"send",side_effect=bot.TgBlocked("blocked")) as send:
            bot.complete_pending(self.c,1)
            bot.complete_pending(self.c,1)
            self.assertEqual(send.call_count,1)
        self.assertTrue(bot.pending_blocked(self.c,1))
        self.assertTrue(self.c.execute("SELECT 1 FROM pending_full").fetchone())
        self.assertFalse(self.c.execute("SELECT 1 FROM events WHERE type='full'").fetchone())
        bot.handle(self.c,{"my_chat_member":{"chat":{"id":1,"type":"private"},"new_chat_member":{"status":"member"}}})
        with patch.object(bot,"full_text",return_value="text"),patch.object(bot,"send") as send:
            bot.complete_pending(self.c,1)
            bot.complete_pending(self.c,1)
            self.assertEqual(send.call_count,1)
        self.assertFalse(bot.pending_blocked(self.c,1))

    def test_transient_pending_failure_still_retries(self):
        self.c.execute("INSERT INTO pending_full VALUES(1,1,'cook')")
        self.c.commit()
        with patch.object(bot,"full_text",return_value="text"),patch.object(bot,"send",side_effect=bot.TgError("timeout")):
            with self.assertRaises(bot.TgError):
                bot.complete_pending(self.c,1)
        self.assertFalse(bot.pending_blocked(self.c,1))
        self.assertTrue(self.c.execute("SELECT 1 FROM pending_full").fetchone())

    def test_blocked_resume_stays_paused(self):
        self.c.execute("INSERT INTO subs(user_id,query,active,created,paused_at) VALUES(1,?,1,1,1)",(json.dumps(self.q),))
        self.c.commit()
        with patch.object(bot,"send_digest",return_value=0),patch.object(bot,"send",side_effect=bot.TgBlocked("blocked")) as send:
            bot.complete_pending(self.c,1)
            bot.complete_pending(self.c,1)
            self.assertEqual(send.call_count,1)
        self.assertTrue(bot.pending_blocked(self.c,1))
        self.assertEqual(tuple(self.c.execute("SELECT active,paused_at FROM subs").fetchone()),(1,1))
        self.assertFalse(self.c.execute("SELECT 1 FROM events WHERE type='sub_resume'").fetchone())


if __name__ == "__main__":
    unittest.main()
