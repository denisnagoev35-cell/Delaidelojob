import io
import os
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import bot as b
import schools as sc


class Schools(unittest.TestCase):
    def setUp(self):
        self.db = b.db_connect(":memory:")
        self.addCleanup(self.db.close)
        for key,p in [
            ("env",patch.dict(os.environ,SCHOOL_OWNER_ID="11")),
            ("zp",patch.object(b.ZP,"B",b)),
            ("admins",patch.object(b,"ADMIN_IDS",{11,22})),
            ("send",patch.object(b,"send")),
            ("upload",patch.object(sc,"upload",return_value={"message_id":7,"photo":[{"file_id":"logo"}]})),
            ("member",patch.object(b,"member")),
            ("tg",patch.object(b,"tg")),
        ]:
            setattr(self,key,p.start())
            self.addCleanup(p.stop)

    def call(self,text,uid=11,kind="private",chat=None):
        b.handle(self.db,{"message":{"chat":{"type":kind,"id":chat or uid},
                  "from":{"id":uid},"text":text,"message_id":17}})

    def action(self,op):
        st=sc.session(self.db,11)
        i=next(i for i,x in enumerate(st["actions"]) if x[0]==op)
        return f"sc:{st['nonce']}:{i}"

    def click(self,data,uid=11,mid=7,kind="private"):
        b.handle(self.db,{"callback_query":{"data":data,"id":"q","from":{"id":uid},
              "message":{"chat":{"type":kind,"id":uid},"message_id":mid}}})

    def go(self,op):
        self.click(self.action(op))

    def add(self,name="Школа <A> & B"):
        self.call("/schools")
        self.go("add")
        self.go("name")
        self.call(name)

    def create(self,role="barista"):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO school_links(title,normalized,prof,token) VALUES('A','a',?,?)",
                            (role,role))
        sid=self.db.execute("SELECT id FROM school_links WHERE prof=?",(role,)).fetchone()[0]
        pid=sc.issue(self.db,sid,os.urandom(8).hex())
        return "sch_"+self.db.execute("SELECT token FROM school_passes WHERE id=?",(pid,)).fetchone()[0]

    def test_owner_only(self):
        for uid,kind,chat in [(22,"private",22),(33,"private",33),(11,"private",22),(11,"group",-2)]:
            self.call("/schools",uid,kind,chat)
        for val in ("","11,22","33","bad"):
            with patch.dict(os.environ,SCHOOL_OWNER_ID=val):
                self.call("/schools",33 if val=="33" else 11)
        self.upload.assert_not_called()
        self.send.assert_not_called()
        self.call("/schools")
        data=self.action("add")
        for uid,mid,kind in [(22,7,"private"),(11,8,"private"),(11,7,"group"),(33,7,"private")]:
            self.click(data,uid,mid,kind)
        self.assertEqual(self.action("add"),data)

    def test_one_card_back_stale_and_revoke(self):
        self.add()
        self.assertIn("&lt;A&gt; &amp; B",self.tg.call_args.kwargs["caption"])
        data=self.action("issue")
        self.click(data)
        self.click(data)
        self.assertEqual(self.db.execute("SELECT count(*) FROM school_passes").fetchone()[0],1)
        self.go("confirm")
        self.go("back")
        self.go("back")
        self.go("passes")
        self.go("pass")
        self.go("confirm")
        self.go("revoke")
        self.assertEqual(self.db.execute("SELECT revoked FROM school_passes").fetchone()[0],1)
        self.go("back")
        self.assertEqual(sc.session(self.db,11)["stack"][-1][0],"passes")
        self.go("root")
        self.assertEqual([x.args[-1] for x in self.upload.call_args_list].count(None),1)
        # add() explicitly sends /schools again.
        self.add("школа <a> & b")
        self.assertEqual(self.db.execute("SELECT count(*) FROM school_links").fetchone()[0],1)
        self.send.assert_not_called()
        self.assertEqual([x.args[-1] for x in self.upload.call_args_list].count(None),2)
        for x in self.tg.call_args_list:
            if x.args[0].startswith("edit"):
                self.assertEqual(x.kwargs["message_id"],7)

    def test_all_presets_and_dedup(self):
        for sid,key in enumerate(sc.LABELS,1):
            payload=self.create(key)
            for n in range(2):
                self.call("/start "+payload,100+sid)
            u=b.get_user(self.db,100+sid)
            self.assertEqual((b.GR.active(self.db,100+sid)["prof"],u["exp"],u["source"]),(key,None,"school_partner"))
            self.assertEqual(tuple(sc.report(self.db,sid)),(1,1,0,0))
            self.assertNotIn(payload,str([tuple(x) for x in self.db.execute("SELECT * FROM events")]))

    def test_replay_different_user_and_malformed(self):
        a,b2=self.create(),self.create()
        self.assertNotEqual(a,b2)
        self.call("/start "+a,42)
        for bad in (a,a+"-bar-none","sch_bad"):
            self.call("/start "+bad,43)
            self.assertIsNone(b.get_user(self.db,43))
        self.call("/start "+b2,43)
        self.assertEqual(tuple(sc.report(self.db,1)),(2,2,0,0))
        with self.db:
            self.db.execute("UPDATE school_passes SET revoked=1")
        self.assertIsNone(sc.claim(self.db,a,42))

    def test_racing_accounts(self):
        with tempfile.TemporaryDirectory() as d:
            path=os.path.join(d,"db")
            db=b.db_connect(path)
            db.execute("INSERT INTO school_links(title,normalized,prof,token) VALUES('A','a','bar','a')")
            self.assertEqual(sc.issue(db,1,"same"),sc.issue(db,1,"same"))
            payload="sch_"+db.execute("SELECT token FROM school_passes").fetchone()[0]
            db.close()
            barrier=threading.Barrier(2)
            def run(uid):
                db=sqlite3.connect(path)
                try:
                    barrier.wait(timeout=5)
                    return bool(sc.claim(db,payload,uid))
                finally:
                    db.close()
            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(sum(pool.map(run,[20,21])),1)

    def test_existing_users_and_overlapping_schools(self):
        b.touch_user(self.db,55,"ya_direct")
        for uid in (55,56):
            self.call("/start "+self.create(),uid)
            self.call("/start "+self.create("waiter"),uid)
            for ev in ("subscribed","anketa_pub")*2:
                b.event(self.db,uid,ev)
        self.assertEqual(b.get_user(self.db,55)["source"],"ya_direct")
        self.assertEqual(tuple(sc.report(self.db,1)),(2,1,1,1))
        self.assertEqual(tuple(sc.report(self.db,2)),(2,0,0,0))

    def test_public_demo_untracked(self):
        self.call("/start school_barmen-bar-none",80)
        self.assertEqual(b.get_user(self.db,80)["profession"],"bar")
        self.assertEqual(self.db.execute("SELECT count(*) FROM school_visits").fetchone()[0],0)

    def test_missing_qr_and_invalid_name(self):
        self.add("!*")
        self.assertEqual(sc.session(self.db,11)["stack"][-1][0],"name")
        self.call("Курс")
        with patch.object(sc,"qr_png",side_effect=ImportError):
            self.go("issue")
        self.assertIn("?start=sch_",self.tg.call_args.kwargs["caption"])

    def test_code_roundtrip(self):
        try:
            import zxingcpp
            from PIL import Image
            import segno
        except ImportError:
            self.skipTest("optional offline QR decoder")
        self.add()
        self.go("issue")
        _,fields,png,mid=self.upload.call_args.args
        self.assertEqual(mid,7)
        url=zxingcpp.read_barcode(Image.open(io.BytesIO(png))).text
        self.assertIn(url,fields["media"]["caption"])
        self.assertTrue(sc.claim(self.db,url.split("start=")[1],42))

    def graduate(self,role="barista"):
        self.call("/start "+self.create(role),51)
        self.member.return_value=True
        return b.GR.active(self.db,51)

    def press(self,g,op):
        self.click(b.GR.key(g,op),51)

    @patch.object(b,"edit")
    def test_graduate_nested_return(self,edit):
        g=self.graduate()
        self.press(g,"set:salary:lt1:msk")
        self.press(g,"jobs:full")
        for op in ("alerts:jobs:full","adjust:alerts:jobs:full","exp:alerts:lt1:jobs:full",
                   "set:alerts:lt1:msk:jobs:full","jobs:full","adjust:jobs:full","jobs:full","full"):
            self.assertIn(b.GR.key(g,op),str(edit.call_args.args[3]))
            self.press(g,op)

    @patch.object(b,"edit")
    def test_graduate_navigation(self,edit):
        before=b.home_kb(self.db,52)
        b.pb_set(self.db,51,{"prof":"courier","done":True})
        g=self.graduate()
        self.assertEqual(len(edit.call_args.args[3]["inline_keyboard"]),7)
        for op in ("jobs","exp:jobs:lt1","set:jobs:lt1:msk","salary","full","jobs:full","alerts","tips","index","home"):
            edit.reset_mock()
            self.press(g,op)
            self.assertEqual(edit.call_args.args[:2],(51,7))
            self.assertNotIn("курьер",str(edit.call_args.args).lower())
            self.assertNotIn("pb:start",str(edit.call_args.args))
        self.press(g,"main")
        self.assertIn("Кабинет выпускника",str(edit.call_args.args))
        self.assertIsNone(b.GR.active(self.db,51))
        self.assertEqual(before,b.home_kb(self.db,52))
        self.assertEqual(b.pb_get(self.db,51)["prof"],"courier")
        self.press(g,"enter")
        self.assertEqual(b.GR.active(self.db,51)["exp"],"lt1")

    @patch.object(b,"edit")
    def test_private_graduate(self,edit):
        g=self.graduate()
        edit.reset_mock()
        self.click(b.GR.key(g,"enter"),52)
        self.click(b.GR.key(g,"enter"),51,kind="group")
        self.db.execute("UPDATE school_passes SET revoked=1")
        self.press(g,"enter")
        edit.assert_not_called()
        self.assertIsNone(b.GR.active(self.db,51))

    @patch.object(b,"edit")
    def test_multiple_schools(self,edit):
        first=self.graduate("bar")
        self.press(first,"set:salary:gt3:mo")
        second=self.graduate("waiter")
        self.assertIsNone(second["exp"])
        self.press(second,"main")
        self.press(second,"choose")
        self.assertEqual(len(edit.call_args.args[3]["inline_keyboard"]),3)
        self.press(first,"enter")
        self.assertEqual(b.GR.active(self.db,51)["exp"],"gt3")
        self.press(first,"tips")
        self.assertIn("техкартам",edit.call_args.args[2])

    @patch.object(b.AN,"MODE","on")
    @patch.object(b.AN,"B",b)
    @patch.object(b,"edit")
    def test_shared_form(self,edit):
        g=self.graduate()
        for op in ("set:profile:1to3:mo","form","consent"):
            self.press(g,op)
        d=b.AN.st_get(self.db,"an:51")
        self.assertEqual((d["prof"],d["exp"]),("barista","1to3"))
        self.press(g,"profile")
        self.assertEqual(d,b.AN.st_get(self.db,"an:51"))
        self.call("Денис",51)
        self.assertIn(b.AN.ASK_PLACE,edit.call_args.args[2])

    def post(self,n,role="barista",city="Москва",noexp=1):
        import time
        now=int(time.time())
        title="Тест "+str(n)
        self.db.execute("INSERT INTO posts(message_id,date,text,tags,closed) VALUES(?,?,?,'',0)",(n,now,title))
        b.PB.store(self.db,n,now,title,dict(prof=role,city=city,noexp=noexp,kind="vacancy",title=title,sal_min=3000,unit="shift"),"rules")
        b.notify_subscribers(self.db,n)

    @patch.object(b,"edit")
    def test_graduate_alerts(self,edit):
        import time
        g=self.graduate()
        self.press(g,"set:alerts:none:msk")
        self.press(g,"on")
        self.post(101)
        self.post(102,"bar")
        self.post(103,city="Химки")
        self.post(104,noexp=0)
        self.post(105)
        self.db.execute("UPDATE posts SET closed=1 WHERE message_id=105")
        self.press(g,"jobs")
        self.assertIn("/101",edit.call_args.args[2])
        for n in range(102,106):
            self.assertNotIn("/"+str(n),edit.call_args.args[2])
        self.press(g,"main")
        self.send.reset_mock()
        with patch.object(b,"msk_now",return_value=time.gmtime(0)):
            b.GR.tick(b,self.db)
        self.send.assert_not_called()
        with patch.object(b,"msk_now",return_value=time.gmtime(43200)):
            b.GR.tick(b,self.db)
            self.send.assert_called_once()
            self.assertIn("/101",self.send.call_args.args[1])
            self.assertTrue(b.DL.seen(self.db,"vac",51,101))
            b.notify_subscribers(self.db,101)
            self.db.execute("UPDATE grad_profiles SET next_try=0")
            b.GR.tick(b,self.db)
            self.send.assert_called_once()
        self.press(g,"stop")
        self.assertFalse(b.GR.lookup(self.db,51,g["pid"])["alerts"])

    @patch.object(b,"edit")
    def test_subscriptions_independent(self,edit):
        import time
        g=self.graduate("waiter")
        self.db.execute("""INSERT INTO subs(user_id,query,active,created,day,sent_today)
                         VALUES(51,'{"prof":"bar"}',1,1,'',0)""")
        before=tuple(self.db.execute("SELECT * FROM subs").fetchone())
        self.press(g,"set:alerts:none:mo")
        self.press(g,"on")
        self.post(201,"waiter")
        self.post(202,"waiter","Химки")
        self.assertEqual([r[0] for r in self.db.execute("SELECT message_id FROM grad_queue")],[202])
        self.member.return_value=False
        self.send.reset_mock()
        with patch.object(b,"msk_now",return_value=time.gmtime(43200)):
            b.GR.tick(b,self.db)
            self.member.return_value=True
            self.db.execute("UPDATE grad_profiles SET next_try=0")
            self.db.execute("UPDATE school_links SET active=0")
            b.GR.tick(b,self.db)
        self.send.assert_not_called()
        self.assertIsNone(self.db.execute("SELECT * FROM grad_queue").fetchone())
        self.assertEqual(before,tuple(self.db.execute("SELECT * FROM subs").fetchone()))

    @patch.object(b,"podbor_allowed",return_value=True)
    @patch.object(b,"edit")
    def test_comparison_school_routes(self,edit,allowed):
        g=self.graduate()
        self.press(g,"set:salary:lt1:msk")
        s=dict(prof="barista",reg="msk",exp="lt1",rate=3000,hours=12,shifts=20,
               unit="shift",tips=500,step="done",revision="a"*16,screen_id=7)
        b.RC.prompt(b,self.db,51,s)
        self.assertIn(b.GR.key(g,"full"),str(edit.call_args.args[3]))
        b.RC.advance(b,self.db,51,s,"jobs")
        self.assertIn(b.GR.key(g,"jobs"),str(edit.call_args.args[3]))
        self.press(g,"main")
        b.RC.advance(b,self.db,51,s,"jobs")
        self.assertIn("pb:quick:rate:barista:msk:lt1",str(edit.call_args.args[3]))

    @patch.object(b,"edit")
    def test_grad_index_and_gate(self,edit):
        g=self.graduate()
        with patch.object(b.ZP,"index_data",return_value=([
                dict(prof="bar",cells=["111"]*3,unit="hour"),
                dict(prof="barista",cells=["345","456","567"],unit="hour")],10)):
            self.press(g,"index")
            self.assertIn("345 ₽ в час",edit.call_args.args[2])
            self.assertNotIn("111",edit.call_args.args[2])
        self.press(g,"set:salary:none:msk")
        self.member.return_value=None
        self.press(g,"full")
        self.assertIn("Проверить подписку",str(edit.call_args.args[3]))
        self.call("/start",51)
        self.assertIn("Вакансии для начинающих",str(edit.call_args.args[3]))

    def test_repeated_command_posts_fresh_card_then_edits_only_that_card(self):
        self.call("/schools")
        stale = self.action("add")
        self.go("add")
        self.go("name")
        self.upload.return_value = {"message_id":19,"photo":[{"file_id":"logo"}]}
        self.call("/schools")
        self.assertEqual(self.upload.call_count,2)
        self.assertIsNone(self.upload.call_args.args[-1])
        self.assertEqual(sc.session(self.db,11)["mid"],19)
        self.click(stale,mid=7)
        self.assertEqual(sc.session(self.db,11)["stack"],[["list",0]])
        self.click(self.action("add"),mid=19)
        self.assertEqual(sc.session(self.db,11)["stack"][-1][0],"add")
        self.assertEqual(self.upload.call_count,2)
        self.assertEqual(self.tg.call_args.kwargs["message_id"],19)

    def guide_screen(self, edit, g, action):
        edit.reset_mock()
        self.press(g, "tips" + (":" + action if action else ""))
        edit.assert_called_once()
        uid, mid, text, markup = edit.call_args.args
        self.assertEqual((uid, mid), (51, 7))
        self.assertLess(len(text.encode("utf-16-le"))//2, 4096)
        actions = []
        for row in markup["inline_keyboard"]:
            for button in row:
                cb = button["callback_data"]
                self.assertTrue(cb.startswith(b.GR.key(g,"")))
                self.assertLessEqual(len(cb.encode()),64)
                actions.append(cb.split(":",2)[2])
        return text, actions

    @patch.object(b,"edit")
    def test_interview_content_and_navigation(self,edit):
        import interview
        for role, book in interview.BOOKS.items():
            g = self.graduate(role)
            self.member.reset_mock()
            self.member.return_value=False
            def open_page(action):
                return self.guide_screen(edit,g,action)
            _,buttons = open_page("")
            self.assertEqual(len(buttons),8)
            self.assertEqual(buttons[-1],"home")
            self.assertEqual(len(book.CARDS),15)
            self.assertEqual(len(set(card[3] for card in book.CARDS)),15)
            for i,card in enumerate(book.CARDS):
                self.assertEqual(len(card),8)
                self.assertEqual(len(set(card[4:7])),3)
                topic=i//3
                self.assertIn(f"tips:topic:{topic}", open_page("topics")[1])
                self.assertIn(f"tips:ask:{i}", open_page(f"topic:{topic}")[1])
                q,buttons = open_page(f"ask:{i}")
                self.assertIn(card[0],q)
                self.assertNotIn(card[1],q)
                self.assertIn(f"tips:answer:{i}", buttons)
                a,buttons = open_page(f"answer:{i}")
                self.assertIn(card[1],a)
                self.assertIn(f"tips:ask:{i}",buttons)
            for i,(title,body,tip) in enumerate(book.PAGES):
                text,buttons = open_page(f"page:{i}")
                for value in (title,body,tip):
                    self.assertIn(value,text)
                self.assertIn("tips",buttons)
                self.assertIn(f"tips:page:{i^1}",buttons)
            for invalid in ("page:-1","topic:15","ask:999","answer:","pick","why:99:x"):
                open_page(invalid)
            self.member.assert_not_called()

    @patch.object(b,"edit")
    def test_interview_quiz_all_roles(self,edit):
        import json
        for role,score in (("barista",10),("bar",0),("waiter",6)):
            g=self.graduate(role)
            def tap(data):
                return self.guide_screen(edit,g,data.removeprefix("tips:"))
            def state():
                return self.db.execute("SELECT attempt,plan,answers FROM graduate_practice WHERE pass_id=?",(g["pid"],)).fetchone()
            text,buttons=tap("quiz")
            self.assertIn("tips:begin:first",buttons)
            text,buttons=tap("begin:first")
            token,raw,_=state()
            plan=json.loads(raw)
            self.assertEqual(len(set(n for n,order in plan)),10)
            self.assertEqual(sorted(n//3 for n,order in plan),[0,0,1,1,2,2,3,3,4,4])
            for i,(index,order) in enumerate(plan):
                card=b.GR.interview.BOOKS[role].CARDS[index]
                self.assertIn(card[3],text)
                self.assertEqual(sorted(order),[0,1,2])
                pick=buttons[order.index(0 if i<score else 1)]
                feedback,nav=tap(pick)
                self.assertIn(card[7],feedback)
                self.assertEqual(len(state()[2]),i+1)
                if i==0:
                    tap(pick)
                    tap("begin:first")
                    tap("pick:"+token+":1:8")
                    self.assertEqual(len(state()[2]),1)
                    self.assertIn("Ответ уже учтён",tap(nav[1])[0])
                    tap("quiz")
                    self.assertEqual(state()[0],token)
                text,buttons=tap(nav[0])
            self.assertIn(f"{score} из 10",text)
            self.assertEqual(len([s for s in buttons if ":why:" in s]),10-score)
            if score<10:
                note,nav=tap(buttons[0])
                self.assertIn("Лучший вариант",note)
                self.assertIn("💬",tap(nav[0])[0])
            tap("quiz")
            tap("begin:"+token)
            self.assertNotEqual(state()[0],token)
            tap(pick)
            self.assertEqual(state()[2],"")

    @patch.object(b,"edit")
    def test_interview_permissions_and_isolation(self,edit):
        g=self.graduate()
        b.pb_set(self.db,51,{"prof":"courier","done":True})
        self.press(g,"tips:begin:first")
        token=self.db.execute("SELECT attempt FROM graduate_practice").fetchone()[0]
        action=f"tips:pick:{token}:0:0"
        self.click(b.GR.key(g,action),52)
        self.click(b.GR.key(g,action),51,kind="group")
        self.press(g,"main")
        self.press(g,action)
        self.press(g,"enter")
        other=self.graduate("waiter")
        self.press(g,action)
        self.press(other,"tips:begin:first")
        self.press(other,action)
        self.db.execute("UPDATE school_passes SET revoked=1")
        edit.reset_mock()
        self.press(other,"tips")
        edit.assert_not_called()
        self.assertEqual(self.db.execute("SELECT count(*) FROM graduate_practice WHERE answers=''").fetchone()[0],2)
        self.assertEqual(b.pb_get(self.db,51)["prof"],"courier")
        self.assertFalse(self.db.execute("SELECT 1 FROM grad_profiles WHERE alerts=1").fetchone())

    def test_owner_remove_school_and_recreate(self):
        g=self.graduate()
        self.press(g,"set:alerts:none:msk")
        self.press(g,"on")
        self.post(201)
        other=self.graduate("waiter")
        self.press(other,"main")
        self.press(g,"enter")
        self.db.execute("INSERT INTO subs(user_id,query,active,created,day,sent_today) VALUES(51,'{}',1,1,'',0)")
        spare=self.create()
        self.call("/schools")
        self.go("school")
        self.go("confirm_school")
        stale=self.action("remove_school")
        for uid,kind,mid in [(22,"private",7),(11,"group",7),(11,"private",99)]:
            self.click(stale,uid,mid,kind)
        self.go("back")
        self.click(stale)
        self.assertTrue(b.GR.active(self.db,51))
        self.go("confirm_school")
        remove=self.action("remove_school")
        self.click(remove)
        self.click(remove)
        self.assertIsNone(b.GR.lookup(self.db,51,g["pid"]))
        self.assertIsNone(sc.claim(self.db,spare,51))
        self.assertIsNone(self.db.execute("SELECT * FROM grad_queue").fetchone())
        self.assertEqual(self.db.execute("SELECT active FROM subs").fetchone()[0],1)
        self.assertEqual(b.GR.return_rows(self.db,51)[0][0][1],b.GR.key(other,"enter"))
        self.press(other,"enter")
        self.assertEqual(b.GR.active(self.db,51)["prof"],"waiter")
        self.assertEqual(sc.report(self.db,1)[0],1)
        self.add("A")
        sid=sc.session(self.db,11)["stack"][-1][1]
        self.assertNotEqual(sid,1)
        self.assertEqual(sc.report(self.db,sid)[0],0)
        self.assertIsNone(sc.claim(self.db,spare,51))
        self.assertIsNone(sc.issue(self.db,1,"closed"))
        self.go("issue")

    def test_delete_unused_revoked_and_bound_passes(self):
        for state in ("free","revoked","active"):
            with self.subTest(state=state):
                token=self.create()
                if state=="active":
                    self.call("/start "+token,51)
                    g=b.GR.active(self.db,51)
                    self.press(g,"set:alerts:none:msk")
                    self.press(g,"on")
                    self.post(202)
                self.call("/schools")
                self.go("school")
                self.go("passes")
                self.go("pass")
                if state=="revoked":
                    self.go("confirm")
                    self.go("revoke")
                self.go("confirm_delete")
                old=self.action("remove_pass")
                self.go("back")
                self.click(old)
                self.go("confirm_delete")
                self.assertEqual(sc.session(self.db,11)["stack"][-1][0],"confirm_delete")
                self.go("remove_pass")
                self.assertIsNone(sc.claim(self.db,token,51))
                self.assertFalse(any(row[0]=="pass" for row in sc.session(self.db,11)["actions"]))
                self.assertIsNone(self.db.execute("SELECT * FROM grad_queue").fetchone())
        self.assertEqual(self.db.execute("SELECT count(*) FROM removed_school_passes").fetchone()[0],3)

    def test_reconfirm_when_activated(self):
        first=self.create()
        second=self.create()
        self.call("/schools")
        self.go("school")
        self.go("confirm_school")
        self.assertTrue(sc.claim(self.db,first,70))
        self.go("remove_school")
        self.assertEqual(self.db.execute("SELECT active FROM school_links").fetchone()[0],1)
        self.go("school")
        self.go("passes")
        self.go("pass")
        self.go("confirm_delete")
        self.assertTrue(sc.claim(self.db,second,71))
        self.go("remove_pass")
        self.assertTrue(sc.claim(self.db,second,71))
        self.go("confirm_delete")
        self.go("remove_pass")
        self.assertIsNone(sc.claim(self.db,second,71))
        self.assertTrue(sc.claim(self.db,first,70))

    def test_remove_last_on_next_page(self):
        for _ in range(7):
            self.create()
        self.call("/schools")
        self.go("school")
        self.go("passes")
        self.go("passes")
        self.go("pass")
        self.go("confirm_delete")
        self.go("remove_pass")
        st=sc.session(self.db,11)
        self.assertEqual(st["stack"][-1],["passes",1,0])
        self.assertEqual(sum(a[0]=="pass" for a in st["actions"]),6)
        self.assertEqual(self.upload.call_args_list[0].args[2],sc.header_png())
        self.assertTrue(sc.header_png().startswith(b"\x89PNG"))

    @patch.object(b,"edit")
    def test_practice_repeated_tap_and_invalid_state(self,edit):
        g=self.graduate()
        def screen(route):
            return self.guide_screen(edit,g,route.removeprefix("tips:"))
        for raw,answers in (("bad",""),("[]",""),("null",""),("3",""),("[null]","x")):
            self.db.execute("INSERT OR REPLACE INTO graduate_practice VALUES(?,?,?,?)",(g["pid"],"abc",raw,answers))
            self.assertIn("tips:begin:first",screen("quiz")[1])
        _,buttons=screen("begin:first")
        feedback=screen(buttons[0])
        self.assertEqual(screen(buttons[1]),feedback)
        self.db.execute("UPDATE graduate_practice SET answers='9'")
        self.assertIn("tips:begin:first",screen("quiz")[1])

    def demo_setup(self):
        b.SD.sessions.clear()
        self.addCleanup(b.SD.sessions.clear)
        self.send.return_value={"message_id":88}
        self.tg.return_value=True

    def demo_button(self,label):
        call=self.tg.call_args
        if call and call.args[0]=="editMessageText":
            kb=call.kwargs["reply_markup"]
        else:
            kb=self.send.call_args.args[2]
        buttons=[x for row in kb["inline_keyboard"] for x in row]
        self.assertTrue(all(x["callback_data"].startswith("sd:") and len(x["callback_data"])<=64 for x in buttons))
        return next(x["callback_data"] for x in buttons if label in x["text"])

    def original(self):
        return {r[0]:self.db.execute('SELECT * FROM "' + r[0] + '"').fetchall()
                for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'school_demo_%'")}

    def test_demo_owner_and_revocation(self):
        self.demo_setup()
        self.add()
        self.go("demo")
        self.click(self.action("demo_on"),uid=22)
        self.assertIsNone(b.SD.link(self.db,1))
        self.go("demo_on")
        token=b.SD.link(self.db,1)
        self.assertIn("start=demo_"+token,self.tg.call_args.kwargs["caption"])
        before=self.original()
        self.call("/start demo_"+token,77)
        self.assertIn("&lt;A&gt;",self.send.call_args.args[1])
        btn=self.demo_button("Вакансии")
        self.call("/start demo_"+token,78)
        self.click(btn,78,88)
        self.assertEqual(self.tg.call_args.args[0],"answerCallbackQuery")
        self.click(btn,77,89)
        self.assertEqual(self.tg.call_args.args[0],"answerCallbackQuery")
        self.click(btn,77,88)
        self.assertIn("Открытия — 2",b.SD.report(self.db,1))
        self.assertIn("Вакансии — 1",b.SD.report(self.db,1))
        back=self.demo_button("В кабинет")
        self.assertEqual(before,self.original())
        self.go("demo_refresh")
        self.assertIn("Открытия — 2",self.tg.call_args.kwargs["caption"])
        self.go("demo_off")
        self.click(back,77,88)
        self.assertEqual(self.tg.call_args.args[0],"answerCallbackQuery")
        self.go("demo_on")
        self.assertNotEqual(b.SD.link(self.db,1),token)
        self.call("/start demo_"+token,80)
        self.assertIn("недействительна",self.send.call_args.args[1])
        self.assertIsNone(b.get_user(self.db,80))

    def test_demo_production_isolation(self):
        self.demo_setup()
        g=self.graduate()
        self.press(g,"set:alerts:none:msk")
        self.press(g,"on")
        self.post(712)
        self.db.execute("INSERT INTO anketa(user_id,data,active) VALUES(51,'{}',1)")
        self.db.execute("INSERT INTO graduate_practice VALUES(?,?,?,?)",(g["pid"],"real","[]","012"))
        self.db.commit()
        b.AN.st_set(self.db,"an:51",{"consent":True,"step":"name"})
        b.set_pending_blocked(self.db,51,True)
        token=b.SD.link(self.db,1,True)
        before=self.original()
        self.member.reset_mock()
        def tap(label):
            self.click(self.demo_button(label),51,88)
            self.assertEqual(self.tg.call_args.args[0],"editMessageText")
            return self.tg.call_args.kwargs["text"]
        with patch.dict(b.RC.sessions,{51:{"screen_id":88,"rate":12345}}):
            self.call("/start demo_"+token,51)
            self.call("Тестовый ответ",51)
            self.assertIn("кнопки",self.send.call_args.args[1])
            self.tg.reset_mock()
            self.call("/start demo_"+token,51)
            self.assertIn("712",tap("Вакансии"))
            tap("Уведомления")
            tap("Включить")
            tap("Выключить")
            tap("В кабинет")
            tap("зарабатывать")
            tap("полный разбор")
            tap("К зарплате")
            tap("недоплачивают")
            tap("5 000")
            tap("В кабинет")
            tap("Индекс")
            tap("В кабинет")
            tap("Создать анкету")
            tap("глазами работодателя")
            tap("В кабинет")
            tap("Изменить опыт")
            tap("1–3")
            tap("Московская область")
            tap("Советы")
            tap("Проверить свои знания")
            tap("Начать тест")
            for n in range(10):
                tap("")
                text=tap("Дальше" if n<9 else "Мой результат")
            self.assertIn("Результат",text)
            tap("К тесту")
            tap("К справочнику")
            tap("В кабинет")
            tap("Завершить")
            self.assertEqual(b.RC.sessions[51],{"screen_id":88,"rate":12345})
        self.assertEqual(before,self.original())
        self.member.assert_not_called()
        self.assertTrue(b.GR.active(self.db,51)["alerts"])
        self.assertFalse(b.SD.foreground(51))

    def test_demo_all_roles_and_invalid_links(self):
        self.demo_setup()
        for role in ("bar","waiter","barista"):
            self.create(role)
            sid=self.db.execute("SELECT id FROM school_links WHERE prof=?",(role,)).fetchone()[0]
            token=b.SD.link(self.db,sid,True)
            self.tg.reset_mock()
            self.call("/start demo_"+token,71)
            self.click(self.demo_button("зарабатывать"),71,88)
            self.click(self.demo_button("полный разбор"),71,88)
            self.assertIn("Демоверсия",self.tg.call_args.kwargs["text"])
            self.assertTrue(sc.remove_school(self.db,sid,sc.summary(self.db,sid)))
            self.click(self.demo_button("В кабинет"),71,88)
            self.assertEqual(self.tg.call_args.args[0],"answerCallbackQuery")
        self.assertEqual(self.db.execute("SELECT count(*) FROM school_passes WHERE bound IS NOT NULL").fetchone()[0],0)
        self.assertIsNone(b.get_user(self.db,71))

    def test_demo_session_is_not_transferable_or_reusable(self):
        self.demo_setup()
        self.create()
        token=b.SD.link(self.db,1,True)
        before=self.original()
        self.call("/start demo_"+token,77)
        first=self.demo_button("Уведомления")
        self.call("/start demo_"+token,78)
        second=self.demo_button("Уведомления")
        self.click(first,77,88)
        self.click(self.demo_button("Включить"),77,88)
        self.assertIn("Выключить",str(self.tg.call_args))
        self.click(first,77,88)
        self.assertEqual(self.tg.call_args.args[0],"answerCallbackQuery")
        self.click(second,78,88)
        self.assertIn("Включить",str(self.tg.call_args))
        action=self.demo_button("Включить")
        with patch.object(b.SD.time,"monotonic",return_value=10**12):
            self.click(action,78,88)
        self.assertEqual(self.tg.call_args.args[0],"answerCallbackQuery")
        self.assertFalse(b.SD.sessions)
        self.call("/start demo_"+token,77)
        self.assertTrue(b.SD.foreground(77))
        self.assertEqual(before,self.original())
        self.member.assert_not_called()
