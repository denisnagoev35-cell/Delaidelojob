import sqlite3
import unittest
from unittest.mock import patch
import bot as b
import retention as rt

D=rt.DAY
NOW=1800000000


class Report(unittest.TestCase):
    def setUp(self):
        self.db=b.db_connect(":memory:")
        self.addCleanup(self.db.close)

    def user(self,u,age=10,left=None,observed=0,inferred=0,source="ya_master",current=1):
        start=NOW-age*D
        self.db.execute("INSERT INTO users(id,source,first_seen) VALUES(?,?,?)",(u,source,start))
        end=None if left is None else start+left
        self.db.execute("""INSERT INTO membership(user_id,joined_at,first_left,inferred,observed_at,current)
                           VALUES(?,?,?,?,?,?)""",(u,start,end,inferred,NOW-observed*D,current))
        return start

    def event(self,u,t,k):
        self.db.execute("INSERT INTO events VALUES(?,?,?,?)",(t,u,k,"private"))

    def report(self,period="",skip=()):
        return "\n".join(rt.report(self.db,set(skip),b.YM.DIRECT_LABELS,period,NOW))

    def test_retention_parity_and_boundaries(self):
        for u,left in enumerate((0,D-1,D,3*D,7*D,14*D,30*D,None),1):
            self.user(u,40,left)
        self.user(11,40,inferred=1,current=0)
        self.user(12,40,observed=40)
        self.user(13,2)
        rows=self.db.execute("SELECT * FROM membership").fetchall()
        for n in (1,3,7,14,30):
            self.assertEqual(rt.kept(rows,n,NOW),b.MB.retention(self.db,n,NOW))
        text=self.report()
        self.assertIn("До 24 ч — 2",text)
        self.assertIn("30 суток и позже — 1",text)
        self.assertIn("Срок не подтверждён — 1",text)
        self.assertIn("7 дн. — 50,0% (4/8) · без подтверждения 2",text)
        self.assertIn("7 дн. — нет данных",self.report("неделя"))
        self.assertIn("Первое вступление за период — 1",self.report("месяц"))

    def test_events(self):
        start=self.user(1,left=2*D)
        self.user(2)
        self.user(3)
        for u in (1,2,3):
            self.event(u,start+3,"result")
        self.event(1,start+4,"podbor")
        self.event(1,start+D,"rate_result")
        self.event(1,start+3*D,"anketa_created")
        self.event(2,start+D,"full")
        self.event(3,start+5,"result")
        self.event(3,start+D,"result")
        self.event(3,start+7*D,"sub_sent")
        text=self.report()
        self.assertIn("Расчёт зарплаты — 3 · 1",text)
        self.assertIn("На день +1 — 66,7% (2/3)",text)
        self.assertIn("На день +7 — 0,0% (0/3)",text)
        self.assertIn("Только расчёт и разбор — 100,0% (2/2)",text)
        self.assertIn("Подборка — 0,0% (0/1)",text)
        self.assertIn("Сравнение ставок — 1",text.split("🚪")[1])
        self.assertNotIn("private",text)

    def test_delivery(self):
        for uid,active,paused in [(1,1,None),(2,1,NOW),(3,0,None),(4,1,None)]:
            self.db.execute("INSERT INTO subs(user_id,active,paused_at) VALUES(?,?,?)",(uid,active,paused))
            self.db.execute("INSERT INTO sub_queue VALUES(?,?,?)",(uid,81,NOW))
        self.db.executemany("INSERT INTO mail_delivery VALUES(?,?,?,?,?)",[
            ("vac",1,1,"sent",NOW),("vac",1,2,"sent",NOW),("vac",2,3,"uncertain",NOW),
            ("vac",4,4,"sent",NOW),("vac",3,5,"sent",NOW-10*D),("emp",2,8,"sent",NOW)])
        text=self.report("неделя",[4])
        self.assertIn("запросов 3 · активных 2 · выключено 1",text)
        self.assertIn("на паузе 1 · без паузы 1",text)
        self.assertIn("отправлено вакансий — 2 · получателей — 1",text)
        self.assertIn("В очереди активных запросов — 2",text)
        self.assertIn("Неясный исход отправки — 1",text)

    @patch("retention.time.time",return_value=NOW)
    def test_access_and_no_writes(self,clock):
        for u in (1,2,3):
            self.user(u,source=f"<user{u}>")
        b.set_pending_blocked(self.db,1,True)
        self.db.commit()
        self.db.execute("PRAGMA query_only=ON")
        with patch.object(b,"ADMIN_IDS",{1}),patch.object(b,"TESTER_IDS",{2}),patch.object(b,"send") as send,patch.object(b,"member") as check:
            def cmd(uid,kind="private",text="/retention"):
                b.handle(self.db,{"message":{"from":{"id":uid},"chat":{"id":uid,"type":kind},"text":text}})
            cmd(2)
            cmd(3)
            cmd(1,"group")
            send.assert_not_called()
            cmd(1)
            msg=send.call_args.args[1]
            self.assertIn("&lt;user3&gt;",msg)
            self.assertNotIn("user1",msg)
            self.assertNotIn("user2",msg)
            self.assertTrue(b.pending_blocked(self.db,1))
            for period in ("неделя","месяц"):
                cmd(1,text="/retention@bot "+period)
            self.assertEqual(send.call_count,3)
            check.assert_not_called()

    def test_moscow_midnight(self):
        start=self.user(1)
        midnight=(start+10800)//D*D-10800+D
        self.db.execute("UPDATE users SET first_seen=?",(midnight-1,))
        self.event(1,midnight-1,"start")
        self.event(1,midnight,"start")
        self.assertIn("На день +1 — 100,0% (1/1)",self.report())

    @patch("retention.time.time",return_value=NOW)
    def test_chunking(self,clock):
        for uid in range(1,151):
            self.user(uid,source="X"*75+str(uid))
        with patch.object(b,"ADMIN_IDS",{999}),patch.object(b,"send") as send:
            rt.send_report(b,self.db,{"from":{"id":999},"chat":{"type":"private","id":999}},"/retention")
            self.assertGreater(send.call_count,1)
            for call in send.call_args_list:
                msg=call.args[1]
                self.assertLessEqual(len(msg.encode("utf-16-le")),8192)
                self.assertEqual(msg.count("<b>"),msg.count("</b>"))

    def test_ordered_routes_cannot_mix_searches(self):
        for uid in (1,2,3):
            self.user(uid)
        def record(uid, route, step, age=0):
            self.db.execute("INSERT INTO events VALUES(?,?,?,?)",
                            (NOW-age,uid,"search_route",f"full:{route}:{step}"))
        for uid in (1,2):
            for route in ("a","b"):
                for step in ("start","shown","shown","click","requested"):
                    record(uid,route,step)
        record(3,"c","start",9*D)
        record(3,"c","shown")
        record(3,"d","start")
        record(3,"c","click")
        record(3,"d","requested")
        self.assertIn("Из полного разбора · 2 → 1 → 1 → 1",self.report("неделя",skip=(2,)))
        self.assertIn("Из полного разбора · 3 → 3 → 3 → 2",self.report())
