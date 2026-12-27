import json
import os
import unittest
from unittest.mock import patch, Mock
import bot as b
import posting as p
import digest as dg
import max_dialogs as mx
import max_delivery as out
import max_editions as ed


class Editions(unittest.TestCase):
    def setUp(self):
        self.c=b.db_connect(":memory:")
        self.addCleanup(self.c.close)
        self.root="https://max.ru/example_bot?start="
        mx.put(self.c,"mode","live")
        mx.put(self.c,"bot_url",self.root)
        for obj in [patch.dict(os.environ,MAX_BOT_TOKEN="test",MAX_CHANNEL_ID="-123"),
                    patch.object(p,"B",b),patch.object(dg,"B",b),patch.object(dg,"MODE","on"),
                    patch.object(b,"CHANNEL","@example"),patch.object(b,"BOT_USERNAME","test_bot"),
                    patch.object(b,"ADMIN_IDS",{8}),patch.object(out,"_active",{})]:
            obj.start()
            self.addCleanup(obj.stop)
        self.calls=[]
        self.warn=Mock()
        def request(url,data,**kw):
            self.assertNotIn("/pin",url)
            self.calls.append(json.loads(data))
            return {"message":{"body":{"mid":"mid."+str(len(self.calls))}}}
        mock=patch.object(out,"request",side_effect=request)
        self.req=mock.start()
        self.addCleanup(mock.stop)

    def finish(self):
        for _ in range(3):
            for f in list(out._active.values()):
                f.result(3)
            out.tick(self.c,p.download,self.warn)
        self.assertFalse(out._active)

    def test_digest(self):
        text='🔥 <b>Вакансии недели</b>\n<a href="https://t.me/example/15">Бармен</a>\n<a href="https://t.me/example/16">Повар</a>\n\n👉 Отклик и новые вакансии каждый день — @example'
        mx.put(self.c,"post:15","manual-8-44")
        mx.put(self.c,"url:manual-8-44","https://max.ru/jobs/123")
        with patch.object(dg,"build",return_value=(text,2)),patch.object(dg,"send",return_value={"message_id":88}) as send, \
             patch.object(dg,"repin",return_value=None) as repin,patch.object(b.IV,"attach_post_button"),patch.object(b,"send"), \
             patch.object(dg.os.path,"isfile",return_value=False):
            dg.run(self.c,manual_chat=8)
            with patch.object(dg,"MODE","test"),patch.object(dg,"to_admins"):
                dg.run(self.c)
            self.req.assert_not_called()
            dg.run(self.c)
            send.assert_called_with(self.c,b.CHANNEL,text)
            self.finish()
        post=self.calls[0]
        self.assertIn("https://max.ru/jobs/123",post["text"])
        self.assertIn("Повар · Telegram",post["text"])
        self.assertNotIn("@example",post["text"])
        self.assertIn("jobs_digest",str(post["attachments"]))
        repin.assert_called_once_with(self.c,88)
        key=self.c.execute("SELECT id FROM max_delivery").fetchone()[0]
        p._max_start(self.c,key,dict(kind="digest",text=text),None)
        self.finish()
        self.assertEqual(len(self.calls),1)
        p._max_start(self.c,"digest-2099-W01",dict(kind="digest",text=text),None)
        self.finish()
        self.assertEqual(len(self.calls),2)
        self.assertEqual(self.req.call_count,2)
        self.warn.assert_not_called()

    def test_index(self):
        text="#индекс\nИндекс зарплат HoReCa\nПосчитать свою вилку по опыту и району → @delaidelo24bot\n"+p.FOOTER
        draft=dict(kind="index",text=text,cover="gen",gen_fid="fid")
        with patch.object(p,"download",return_value=b"cover") as download,patch.object(out,"upload",return_value={"token":"pic"}):
            p._max_start(self.c,"manual-4-5",draft,p._cover_file(self.c,draft))
            self.finish()
        download.assert_called_once_with("fid",tries=1)
        post=self.calls[0]
        self.assertNotIn("t.me",post["text"])
        self.assertNotIn("@delaidelo24bot",post["text"])
        self.assertIn(self.root+"salary_index",str(post))
        self.assertEqual([x["type"] for x in post["attachments"]],["image","inline_keyboard"])
        self.assertEqual(draft["text"],text)

    def test_friday_queue(self):
        draft=dict(kind="button",original="📊 Общепит в цифрах\nМосква",original_entities=[],
                   button=["Открыть бота","https://t.me/test_bot?start=channel_post"])
        self.c.execute("ALTER TABLE post_queue ADD COLUMN draft TEXT")
        self.c.execute("INSERT INTO post_queue(uid,at,text,draft) VALUES(8,1,?,?)",(draft["original"],json.dumps(draft)))
        row=self.c.execute("SELECT * FROM post_queue").fetchone()
        with patch.object(p,"_publish_original",return_value={"message_id":42}) as pub, patch.object(p,"_after"),patch.object(p,"sample_final"):
            p._publish_q(self.c,row)
            p._publish_q(self.c,row)
            self.finish()
        pub.assert_called_once()
        self.assertEqual(len(self.calls),1)
        self.assertIn(self.root+"salary_friday",str(self.calls[0]))
        self.assertIn("t.me/test_bot",pub.call_args.args[1]["button"][1])
        custom=["Сайт","https://example.org/"]
        self.assertEqual(ed.adapt(self.c,b,"friday",draft["original"],custom,self.warn)[1],custom)
        self.assertIsNone(ed.kind({},"#бармен\nСмена в пятницу"))

    def test_digest_photo_and_lookup(self):
        import tempfile
        png=b"\x89PNG\r\n\x1a\ncover"
        with tempfile.TemporaryDirectory() as folder:
            filename=os.path.join(folder,"digest_cover.png")
            with open(filename,"wb") as stream:
                stream.write(png)
            out.prepare(self.c)
            self.c.execute("INSERT INTO max_delivery VALUES('queue-23','-123','','done',1,0,'mid.old')")
            self.c.execute("INSERT INTO post_queue(id,uid,at,text,status,message_id) VALUES(23,1,1,'vac','done',33)")
            original=self.req.side_effect
            def handle(url,data,**kw):
                if url.endswith("/messages/mid.old"):
                    return {"body":{"mid":"mid.old"},"url":"https://max.ru/example/123"}
                return original(url,data,**kw)
            self.req.side_effect=handle
            with patch.object(out,"upload",return_value={"token":"pic"}) as upload:
                p._max_start(self.c,"digest-2026-W52",dict(kind="digest",text='<a href="https://t.me/example/33">Хостес</a>'),filename)
                self.finish()
                upload.assert_called_once_with(png)
            self.assertIn('href="https://max.ru/example/123"',self.calls[0]["text"])
            self.assertNotIn("Telegram",self.calls[0]["text"])
            self.assertEqual(self.calls[0]["attachments"][0]["type"],"image")

    def test_png_upload(self):
        self.req.side_effect=[{"url":"https://upload.example.org"},{"token":"image"}]
        out.upload(b"\x89PNG\r\n\x1a\nimage")
        self.assertIn(b"image/png",self.req.call_args.args[1])

    def test_friday_manual(self):
        draft=dict(kind="button",original="📈 Общепит в цифрах",original_entities=[],
                   button=["Открыть бота","https://t.me/test_bot?start=channel_post"],original_photo="photo")
        draft["text"]=draft["original"]
        with patch.object(p,"download",return_value=b"cover"),patch.object(out,"upload",return_value={"token":"pic"}), \
             patch.object(p,"_check_len",return_value=True),patch.object(p,"guard",return_value=True), \
             patch.object(p,"_publish_original",return_value={"message_id":77}) as pub, patch.object(p,"_after"), \
             patch.object(p,"sample_final"),patch.object(p,"_markup"):
            p.publish(self.c,8,8,75,draft)
            self.finish()
        pub.assert_called_once()
        self.assertEqual(len(self.calls),1)
        self.assertIn(self.root+"salary_friday",str(self.calls[0]))
        self.assertEqual(self.calls[0]["attachments"][0]["type"],"image")

    def test_failure_goes_to_telegram_once(self):
        self.req.side_effect=TimeoutError()
        with patch.object(b,"send") as admin:
            p._max_start(self.c,"digest-2026-W52",dict(kind="digest",text="week"),None)
            for future in list(out._active.values()):
                future.result(3)
            for _ in range(2):
                out.tick(self.c,p.download,p._max_warning)
            admin.assert_called_once()
            self.assertEqual(admin.call_args.args[0],8)
            self.assertIn("проверь канал",admin.call_args.args[1])
            self.req.assert_called_once()
