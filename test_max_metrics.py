import unittest
from unittest.mock import patch
import bot as b
import max_dialogs as mx
import max_metrics as m


class Stats(unittest.TestCase):
    def setUp(self):
        self.c=b.db_connect(":memory:")
        self.addCleanup(self.c.close)
        self.c.executescript(mx.SCHEMA)
        mx.put(self.c,"mode","live")
        self.t=1800000000

    def person(self,uid,source="salary_ya_direct",age=0):
        self.c.execute("INSERT INTO mx_people(uid,source,first_seen,last_seen) VALUES(?,?,?,?)",
                       (uid,source,self.t-age,self.t))

    def test_cohorts(self):
        for uid in (1,2,3):
            self.person(uid)
        self.person(4,"pilot")
        self.person(5,"pin",9*m.DAY)
        m.observe(self.c,1,True,self.t,first=True)
        m.observe(self.c,2,False,self.t,first=True)
        m.observe(self.c,3,False,self.t,first=True)
        for t in (1,2,3):
            m.observe(self.c,2,True,self.t+t)
            self.c.execute("INSERT INTO mx_events VALUES(2,?,'Расчёт')",(self.t+t,))
        for k in (1,2,3,4,1):
            m.step(self.c,2,k)
        r,src=m.cohorts(self.c,self.t-7*m.DAY,self.t+4)
        self.assertEqual(list(src),["salary_ya_direct"])
        self.assertEqual((r["users"],r["already"],r["joined"],r["active"],r["calc"],r[4]),(3,1,1,2,1,1))
        self.assertEqual(m.conversion(r),"33,3%")
        m.observe(self.c,1,False,self.t+5)
        m.observe(self.c,1,True,self.t+6)
        m.observe(self.c,2,False,self.t+7)
        r,_=m.cohorts(self.c,0,self.t+7)
        self.assertEqual((r["joined"],r["left"],r["kept"]),(1,1,0))

    def test_retention_rejoin_and_immature(self):
        t=self.t
        self.person(1)
        m.observe(self.c,1,False,t-5,first=True)
        m.observe(self.c,1,True,t)
        m.observe(self.c,1,True,t+3*m.DAY)
        m.observe(self.c,1,False,t+4*m.DAY)
        m.observe(self.c,1,True,t+5*m.DAY)
        r,_=m.cohorts(self.c,0,t+5*m.DAY)
        self.assertEqual((r["seen7"],r["kept3"],r["kept"],r["joined"]),(0,1,1,1))
        r,_=m.cohorts(self.c,0,t+7*m.DAY)
        self.assertEqual((r["seen7"],r["kept7"]),(1,0))

    def test_migration_timeout_and_retry(self):
        self.person(1)
        m.seed_existing(self.c,self.t)
        self.assertTrue(m.poll_one(self.c,lambda _:True,self.t))
        m.seed_existing(self.c,self.t)
        self.assertFalse(m.poll_one(self.c,lambda _:False,self.t+1))
        r,_=m.cohorts(self.c,0,self.t+1)
        self.assertEqual((r["joined"],r["already"],r["missing"],r["active"]),(0,0,1,1))
        m.observe(self.c,1,None,self.t+10)
        r,_=m.cohorts(self.c,0,self.t+11)
        self.assertEqual((r["unknown"],r["left"]),(1,0))
        m.poll_one(self.c,lambda _:True,self.t+311)
        r,_=m.cohorts(self.c,0,self.t+311)
        self.assertEqual((r["joined"],r["active"]),(0,1))

        m.observe(self.c,1,False,self.t+400)
        m.observe(self.c,1,True,self.t+500)
        r,_=m.cohorts(self.c,0,self.t+501)
        self.assertEqual(r["joined"],0)

    @patch.dict(mx.os.environ,MAX_BOT_TOKEN="test")
    @patch.object(b,"ADMIN_IDS",{55})
    @patch.object(b,"send")
    def test_period_private_and_chunking(self,send):
        self.person(1,"yesterday",2*m.DAY)
        for i in range(90):
            self.person(2+i,"campaign_"+str(i))
        msg={"text":"/maxstats день","from":{"id":55},"chat":{"id":-5}}
        with patch.object(mx,"now",return_value=self.t):
            mx.admin(b,self.c,msg)
            send.assert_not_called()
            msg["chat"]["id"]=55
            mx.admin(b,self.c,msg)
        self.assertGreater(send.call_count,1)
        parts=[x.args[1] for x in send.call_args_list]
        self.assertTrue(all(len(p)<3900 and p.count("<b>")==p.count("</b>") for p in parts))
        self.assertNotIn("yesterday","".join(parts))
        self.assertIn("campaign_89","".join(parts))

    @patch.object(mx,"call",return_value={})
    @patch.object(mx,"membership",side_effect=[False,True])
    def test_first_source_and_gate(self,member,call):
        mx.process(b,self.c,[22,"bot_started","salary_ya_direct","",None,""])
        mx.process(b,self.c,[22,"bot_started","jobs_site","",None,""])
        r,src=m.cohorts(self.c,0,mx.now())
        self.assertEqual(list(src),["salary_ya_direct"])
        self.assertEqual((r[1],r["joined"],r["kept"]),(1,1,1))
