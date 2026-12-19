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
        self.add("школа <a> & b")
        self.assertEqual(self.db.execute("SELECT count(*) FROM school_links").fetchone()[0],1)
        self.send.assert_not_called()
        self.assertEqual([x.args[-1] for x in self.upload.call_args_list].count(None),1)
        for x in self.tg.call_args_list:
            if x.args[0].startswith("edit"):
                self.assertEqual(x.kwargs["message_id"],7)

    def test_all_presets_and_dedup(self):
        for sid,key in enumerate(sc.LABELS,1):
            payload=self.create(key)
            for n in range(2):
                self.call("/start "+payload,100+sid)
            u=b.get_user(self.db,100+sid)
            self.assertEqual((u["profession"],u["exp"],u["source"]),(key,"none","school_partner"))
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
