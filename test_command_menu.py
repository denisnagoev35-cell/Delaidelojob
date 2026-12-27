import unittest
from unittest.mock import patch
import bot as b


class CommandMenu(unittest.TestCase):
    def setUp(self):
        self.c=b.db_connect(":memory:")
        self.addCleanup(self.c.close)
        for obj,key,value in [(b,"ADMIN_IDS",{55,-99}),(b,"TESTER_IDS",{77}),(b.AN,"MODE","on")]:
            p=patch.object(obj,key,value)
            p.start()
            self.addCleanup(p.stop)

    @patch.object(b,"tg")
    def test_scopes_and_revocation(self,tg):
        b.configure_commands(self.c)
        public,admin=tg.call_args_list
        self.assertNotIn("scope",public.kwargs)
        self.assertEqual([x["command"] for x in public.kwargs["commands"]],["menu","anketa"])
        self.assertEqual(admin.kwargs["scope"],{"type":"chat","chat_id":55})
        names=[x["command"] for x in admin.kwargs["commands"]]
        self.assertNotIn("start",names)
        self.assertTrue({"menu","anketa","stats","maxstats","ochered","help"}<=set(names))
        with patch.object(b,"ADMIN_IDS",set()):
            b.configure_commands(self.c)
        tg.assert_called_with("deleteMyCommands",scope={"type":"chat","chat_id":55})

    @patch.object(b,"tg")
    def test_testers_and_failures(self,tg):
        with patch.object(b.AN,"MODE","test"):
            tg.side_effect=[True,b.TgError("unavailable"),True]
            b.configure_commands(self.c)
        public,admin,tester=tg.call_args_list
        self.assertEqual([x["command"] for x in public.kwargs["commands"]],["menu"])
        self.assertEqual(tester.kwargs["scope"]["chat_id"],77)
        self.assertEqual([x["command"] for x in tester.kwargs["commands"]],["menu","anketa"])

    @patch.object(b,"tg")
    def test_disabled(self,tg):
        with patch.object(b.AN,"MODE","off"):
            b.configure_commands(self.c)
        for item in tg.call_args_list:
            self.assertNotIn("anketa",[x["command"] for x in item.kwargs["commands"]])
