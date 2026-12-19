import io
import os
import unittest
from unittest.mock import patch
import bot as b
import schools as sc


class Schools(unittest.TestCase):
    def setUp(self):
        self.db = b.db_connect(":memory:")
        self.addCleanup(self.db.close)
        for key, p in [
            ("env", patch.dict(os.environ, SCHOOL_OWNER_ID="11")),
            ("admins", patch.object(b,"ADMIN_IDS",{11,22})),
            ("send", patch.object(b,"send")),
            ("doc", patch.object(b.PO,"_send_doc")),
            ("member", patch.object(b,"member")),
            ("tg", patch.object(b,"tg",side_effect=AssertionError("network"))),
        ]:
            setattr(self,key,p.start())
            self.addCleanup(p.stop)

    def call(self, text, uid=11, kind="private", chat=None):
        b.handle(self.db,{"message":{"chat":{"type":kind,"id":chat or uid},
                  "from":{"id":uid},"text":text,"message_id":7}})

    def create(self, role="бариста"):
        self.call("/schools add " + role + " Школа <A> & B")
        return "sch_" + self.db.execute("SELECT token FROM school_links ORDER BY id DESC").fetchone()[0]

    def test_owner_only(self):
        for uid, kind, chat in [(22,"private",22),(33,"private",33),(11,"private",22),(11,"group",-2)]:
            for cmd in (""," add бариста X"," 1"," off 1"," renew 1"," qr 1"):
                self.call("/schools"+cmd,uid,kind,chat)
        for val in ("","11,22","33","bad"):
            with patch.dict(os.environ,SCHOOL_OWNER_ID=val):
                self.call("/schools",33 if val=="33" else 11)
        self.send.assert_not_called()
        self.doc.assert_not_called()
        self.assertEqual(self.db.execute("SELECT count(*) FROM school_links").fetchone()[0],0)

    def test_all_presets_and_dedup(self):
        for sid,(name,key) in enumerate(sc.ROLES.items(),1):
            payload=self.create(name)
            self.assertIn("&lt;A&gt; &amp; B",self.send.call_args.args[1])
            self.assertEqual(payload,self.create(name.upper()))
            for n in range(2):
                self.call("/start "+payload,100+sid)
                self.assertNotIn("Школа",self.send.call_args.args[1])
            u=b.get_user(self.db,100+sid)
            self.assertEqual((u["profession"],u["exp"],u["source"]),(key,"none","school_partner"))
            self.assertEqual(tuple(sc.report(self.db,sid)),(1,1,0,0))
            self.assertNotIn(payload,str([tuple(x) for x in self.db.execute("SELECT * FROM events")]))

    def test_renew_and_invalid(self):
        old=self.create()
        self.call("/start "+old,42)
        self.call("/schools off 1")
        self.create()
        for bad in (old,old+"-bar-none","sch_bad"):
            self.call("/start "+bad,43)
            self.assertIsNone(b.get_user(self.db,43))
        self.call("/schools renew 1")
        self.assertIsNone(sc.resolve(self.db,old))
        self.call("/start "+self.create(),43)
        self.assertEqual(tuple(sc.report(self.db,1)),(2,2,0,0))

    def test_existing_users_and_overlapping_schools(self):
        a,b2=self.create(),self.create("официант")
        b.touch_user(self.db,55,"ya_direct")
        for uid in (55,56):
            self.call("/start "+a,uid)
            self.call("/start "+b2,uid)
            for ev in ("subscribed","anketa_pub")*2:
                b.event(self.db,uid,ev)
        self.assertEqual(b.get_user(self.db,55)["source"],"ya_direct")
        self.assertEqual(tuple(sc.report(self.db,1)),(2,1,1,1))
        self.assertEqual(tuple(sc.report(self.db,2)),(2,0,0,0))

    def test_public_demo_untracked(self):
        self.call("/start school_barmen-bar-none",80)
        self.assertEqual(b.get_user(self.db,80)["profession"],"bar")
        self.assertEqual(self.db.execute("SELECT count(*) FROM school_visits").fetchone()[0],0)

    def test_bad_arguments(self):
        for args in (" 0"," add курьер X"," add бармен "+("я"*65)," qr -1"," renew 8"," list -1"," off 1 2"):
            self.call("/schools"+args)
        self.doc.assert_not_called()

    def test_failed_qr(self):
        with patch.object(sc,"qr_png",side_effect=ImportError),self.assertLogs("ddbot"):
            p=self.create()
        self.assertIsNotNone(sc.resolve(self.db,p))
        self.assertIn("/schools qr 1",self.send.call_args.args[1])

    def test_code_roundtrip(self):
        try:
            import zxingcpp
            from PIL import Image
            import segno
        except ImportError:
            self.skipTest("optional offline QR decoder")
        p=self.create()
        uid,name,png,caption=self.doc.call_args.args
        self.assertEqual(uid,11)
        self.assertEqual(self.doc.call_args.kwargs["mime"],"image/png")
        url=zxingcpp.read_barcode(Image.open(io.BytesIO(png))).text
        self.assertEqual(url,f"https://t.me/{b.BOT_USERNAME}?start={p}")
        self.assertIn(url,caption)
        self.assertNotIn("Школа",caption)
