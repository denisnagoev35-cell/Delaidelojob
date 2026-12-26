import unittest
import bot
import channel_exits as ce

START = 20000 * ce.DAY - ce.MSK


class ChannelExits(unittest.TestCase):
    def setUp(self):
        self.db = bot.db_connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("UPDATE state SET value=? WHERE key='channel_stats_since'", (str(START),))

    def post(self, mid, offset, text="Повар"):
        bot.save_post(self.db, dict(message_id=mid, date=START+offset, text=text))

    def leave(self, uid, offset):
        self.db.execute("INSERT INTO channel_only_events VALUES(?,?,0)", (START+offset,uid))

    def report(self, since=0):
        self.db.execute("PRAGMA query_only=ON")
        return "\n".join(ce.channel_report(self.db, {99}, since, START+2*ce.DAY+1))

    def test_overlap_replays_and_limits(self):
        self.post(1, 60)
        self.db.execute("INSERT INTO vac(message_id,prof) VALUES(1,'cook')")
        self.post(2, 120, "#индекс\nЕжемесячный отчёт")
        self.leave(1, 80)
        self.db.execute("INSERT INTO membership_events VALUES(1,?,0)", (START+80,))
        self.db.execute("INSERT INTO membership_events VALUES(1,?,1)", (START+90,))
        self.leave(1, 121)
        self.leave(2, 3720)
        self.leave(3, 3721)
        self.leave(99, 122)
        self.leave(5, -1)
        self.leave(6, 3*ce.DAY)
        s = self.report()
        self.assertIn("выходов 4 · человек 3", s)
        self.assertIn("Вакансии · 1 · 1 · 1,00", s)
        self.assertIn("Индекс зарплат · 1 · 2 · 2,00", s)
        self.assertIn("Вне окна — 1", s)
        self.assertIn("№2 ·", s)

    def test_digest_fallback_and_editorial(self):
        self.post(3, 1, "🔥 ТОП-10 вакансий недели в HoReCa Москвы и МО")
        self.post(4, 8000, "Рынок")
        self.db.execute("INSERT INTO state VALUES('editorial:4','1')")
        for ts in (3, 4000):
            self.db.execute("INSERT INTO events VALUES(?,0,'digest_pub','10')", (START+ts,))
            self.leave(1, ts+2)
        self.leave(2, 8100)
        s = self.report()
        self.assertIn("Дайджесты · 2 · 2 · 1,00", s)
        self.assertIn("Аналитика · 1 · 1 · 1,00", s)
        self.assertNotIn("№10", s)

    def test_partial_days_and_ties(self):
        for i in range(5):
            self.post(i+1, ce.DAY+10)
        self.leave(1, 1)
        self.leave(2, ce.DAY+10)
        self.leave(3, ce.DAY+11)
        self.leave(4, ce.DAY+21600)
        self.leave(5, 2*ce.DAY)
        s = self.report(START+2)
        self.assertIn("неоднозначно — 2", s)
        self.assertIn("06–12 ч — 1", s)
        self.assertIn("5–9 · 1 · 3 · 3,00", s)
        self.assertNotIn("0–4 ·", s)

    def test_zero_days_and_no_posts(self):
        self.leave(1, 20)
        s = self.report()
        self.assertIn("0–4 · 2 · 1 · 0,50", s)
        self.assertIn("Вне окна — 1", s)
        self.assertIn("Дайджесты · 0 · 0 · —", s)
