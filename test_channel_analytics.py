import os
import unittest
from datetime import datetime
from unittest.mock import patch
import bot as b
import channel_analytics as ca
import posting as po

FRI = int(datetime(2026, 12, 25, 10, tzinfo=ca.PB.MSK).timestamp())
END = FRI - 36000
DAY = 86400


class Analytics(unittest.TestCase):
    def setUp(self):
        self.db = b.db_connect(":memory:")
        self.addCleanup(self.db.close)
        for ctx in (patch.dict(os.environ, SCHOOL_OWNER_ID="11"), patch.object(b, "ADMIN_IDS", {11, 12}),
                    patch.object(po, "MODE", "on"), patch.object(po, "B", b),
                    patch.object(po, "_qcols", set()), patch.object(b, "CHANNEL", "@example"),
                    patch("time.time", return_value=FRI)):
            ctx.start()
            self.addCleanup(ctx.stop)
        for name in ("tg", "edit", "send", "notify_subscribers"):
            ctx = patch.object(b, name)
            setattr(self, name, ctx.start())
            self.addCleanup(ctx.stop)
        self.tg.return_value = {"message_id": 88}

    def put(self, i, body=None, age=1, roles=None, cities=None):
        text = body or f"Повар {i} — 4500 ₽ + 5% от продаж + чаевые + премия\n⏰ 2/2, 5/2, подработка\nБез опыта"
        stamp = END - age
        self.db.execute("INSERT INTO posts(message_id,date,text,closed) VALUES(?,?,?,0)", (i,stamp,text))
        b.PB.store(self.db, i, stamp, text, dict(profs=roles or ["cook"], cities=cities or ["Москва"],
                                               kind="vacancy"), "rules")
        self.db.commit()

    def tap(self, data, uid=11, chat=None):
        b.on_callback(self.db, dict(id="cq", data=data, message_id=1,
            message={"chat":{"type":"private", "id":chat or uid}, "message_id":17}, **{"from":{"id":uid}}))

    def test_calendar_reposts_and_sources(self):
        self.put(1, "Повар", age=31*DAY)
        self.put(2, "Повар", age=20*DAY)
        self.put(3, "Повар 3", age=30*DAY)
        self.put(4, "Повар 3", age=DAY)
        self.put(5, age=0)
        data = ca.build(self.db, "roles")
        self.assertEqual((data["total"], data["matched"]), (1,1))
        self.assertEqual(data["groups"][0][1], [4])
        self.assertIn("25.11.2026–24.12.2026", data["text"])

    def test_six_reports(self):
        for i in range(1, 7):
            self.put(i, cities=["Москва", "Химки"])
        for topic, count in zip(ca.TOPICS, [1,2,3,1,1,2]):
            data = ca.build(self.db, topic)
            self.assertEqual(data["matched"], 6, topic)
            self.assertEqual(len(data["groups"]), count, data)
            self.assertNotIn("?", data["text"])
            self.assertTrue(all(len(ids)==6 for _,ids in data["groups"]))

    def test_separate_roles(self):
        self.put(1,"🍽 Официант — 300 ₽/час\n🍸 Бармен — 350 ₽/час\n📍 м. Тульская\n"
                 "Официант\n👤 Без опыта\nБармен\n👤 Опыт от года\n⏰ Подработка", roles=["bar","waiter"])
        self.assertIn("Официант", ca.build(self.db,"entry")["text"])
        self.assertNotIn("Бармен", ca.build(self.db,"entry")["text"])
        self.assertIn("Бармен", ca.build(self.db,"part")["text"])
        self.assertNotIn("Официант", ca.build(self.db,"part")["text"])
        self.assertEqual(len(ca.build(self.db,"roles")["groups"]), 2)

    def test_ambiguous_and_denials(self):
        self.put(1, "Повар, обучение на месте, чай бесплатно, скидка 20% на меню")
        self.put(2, "Без опыта не берём. Без чаевых. Подработки нет.")
        for topic in ["entry", "bonus", "part"]:
            self.assertEqual(ca.build(self.db, topic)["matched"], 0)

    def test_private_navigation_and_low_volume(self):
        self.tap("ca", uid=7)
        self.tap("ca:roles", chat=55)
        self.edit.assert_not_called()
        self.tap("ca")
        self.assertIn("10:00", str(self.edit.call_args))
        self.assertIn("ca:part", str(self.edit.call_args))
        self.put(1)
        self.tap("ca:roles")
        self.assertIn("хотя бы", str(self.edit.call_args))
        self.assertNotIn("ca:edit:", str(self.edit.call_args))
        self.tap("ca:edit:stale")
        self.assertFalse(po._get(self.db, 11))

    def report(self):
        for i in range(1, 15):
            self.put(i)
        self.tap("ca:roles")
        return self.edit.call_args.args[3]["inline_keyboard"][0][0]["callback_data"]

    def test_sources_editor_and_queue(self):
        action = self.report()
        token = action.split(":")[-1]
        self.tap(f"ca:sources:{token}:1")
        self.assertIn("https://t.me/example/", str(self.edit.call_args))
        self.tap(f"ca:view:{token}")
        self.tap(action)
        draft = po._get(self.db,11)
        self.assertTrue(draft["analytics"])
        self.assertNotIn("Проверить источники", draft["original"])
        self.assertFalse(any(c.kwargs.get("chat_id") == b.CHANNEL for c in self.tg.call_args_list))
        po.set_time(self.db,11,11,"d",FRI+3600)
        row = self.db.execute("SELECT * FROM post_queue").fetchone()
        self.tg.return_value = {"message_id":99,"text":draft["original"]}
        with patch.object(b.PB, "parse_post") as parse:
            po._publish_q(self.db,row)
            b.analyze_post(self.db,99,force=True)
            parse.assert_not_called()
        self.notify_subscribers.assert_not_called()
        self.assertEqual(ca.build(self.db,"roles")["total"],14)

    def test_keeps_existing_draft(self):
        action = self.report()
        po._set(self.db,11,{"text":"Мой черновик"})
        self.tap(action)
        self.assertEqual(po._get(self.db,11), {"text":"Мой черновик"})

    def test_reminder_only_owner_once_per_friday(self):
        for now in [FRI-1, FRI-DAY, FRI+DAY]:
            ca.tick(b,self.db,now)
        self.send.assert_not_called()
        for now in [FRI, FRI+1, FRI+3600, FRI+7*DAY+3600]:
            ca.tick(b,self.db,now)
        self.assertEqual([x.args[0] for x in self.send.call_args_list], [11,11])
        self.assertIn("Открыть аналитику", str(self.send.call_args))

    def test_no_owner_no_fallback(self):
        for raw in ["", "13", "11,12", "-11"]:
            with patch.dict(os.environ,SCHOOL_OWNER_ID=raw):
                ca.tick(b,self.db)
        self.send.assert_not_called()

    def test_uncertain_reminder(self):
        self.send.side_effect = b.TgUncertain("timeout")
        with self.assertRaises(b.TgUncertain):
            ca.tick(b,self.db)
        ca.tick(b,self.db, FRI+3600)
        self.send.assert_called_once()
