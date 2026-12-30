import unittest
from unittest.mock import patch
import bot as b


class NavigationTests(unittest.TestCase):

    def test_geo_landing(self):
        with patch.object(b,"edit") as edit, patch.object(b,"podbor_allowed",return_value=True), patch.object(b,"member",return_value=True):
            for key,place in b.SITE_PLACES.items():
                b.pb_set(self.db,1,{})
                b.on_start(self.db,{"from":{"id":1},"chat":{"id":1},"text":"/start "+key+"-podbor"})
                self.assertIn("город уже выбран",edit.call_args.args[2])
                b.pb_callback(self.db,1,1,51,"pb:p:bar")
                st=b.pb_get(self.db,1)
                self.assertEqual((st["place"],st["step"]),(place,"e"))
                self.assertIn("pb:b:w",str(edit.call_args))
                b.pb_callback(self.db,1,1,51,"pb:b:w")
                self.assertIn("pb:w:msk",str(edit.call_args))
                b.pb_callback(self.db,1,1,51,"pb:w:any")
                self.assertEqual(b.pb_get(self.db,1)["place"],"any")

    def test_geo_preserves_previous(self):
        old=dict(done=True,prof="bar",place="msk",exp="none",salary=0,schedule="any")
        b.pb_set(self.db,1,old)
        with patch.object(b,"edit"),patch.object(b,"podbor_allowed",return_value=True),patch.object(b,"member",return_value=True):
            for _ in range(2):
                b.on_start(self.db,{"from":{"id":1},"chat":{"id":1},"text":"/start site_geo_klin-podbor"})
                self.assertEqual(b.pb_get(self.db,1)["_previous"],old)
            with patch.object(b,"pb_open"):
                b.on_start(self.db,{"from":{"id":1},"chat":{"id":1},"text":"/start site_geo_unknown-podbor"})
                self.assertEqual(b.pb_get(self.db,1),old)

    def test_courier_direct_and_old_salary_cards(self):
        with patch.object(b,"_answer"), patch.object(b,"member") as member, \
                patch.object(b,"edit") as edit, patch.object(b,"send") as send:
            actions = ["p:courier","f:courier"]
            for region in b.T.REGIONS:
                actions.append("r:courier:"+region)
                actions.extend(f"e:courier:{region}:{exp}" for exp in b.T.EXPERIENCE)
            for data in actions:
                b.on_callback(self.db,{"id":"q","from":{"id":1},"data":data,
                                       "message":{"chat":{"id":1},"message_id":51}})
                self.assertEqual(edit.call_args.args[:3],(1,51,b.salary_welcome()))
                self.assertNotIn("courier",str(edit.call_args))
                self.assertIn("p:bar",str(edit.call_args))
            self.assertEqual(edit.call_count,len(actions))
            send.assert_not_called()
            member.assert_not_called()
            b.pb_callback(self.db,1,1,51,"pb:p:courier")
            self.assertNotIn("courier",str(edit.call_args))
            self.assertIn("pb:p:bar",str(edit.call_args))

    def test_courier_website_entry(self):
        with patch.object(b,"send") as send, patch.object(b,"tg"):
            b.on_start(self.db,{"from":{"id":1},"chat":{"id":1},"text":"/start salary-courier-lt1"})
            self.assertEqual(send.call_args.args[1],b.salary_welcome())
            self.assertNotIn("courier",str(send.call_args))

    def test_application_cancel_before_and_after_consent(self):
        an = b.AN
        with patch.object(an,"MODE","on"), patch.object(b,"_answer"), patch.object(b,"edit") as edit, \
                patch.object(b,"send") as send:
            an.start(self.db,1,1,7)
            markup = edit.call_args.args[3]
            button = markup["inline_keyboard"][-1][0]
            self.assertEqual(button["callback_data"],"home:start")
            cq = {"id":"q","from":{"id":1},"data":button["callback_data"],
                  "message":{"chat":{"id":1},"message_id":7,"reply_markup":markup}}
            b.on_callback(self.db,cq)
            edit.assert_called_with(1,7,b.welcome(self.db,1),b.home_kb(self.db,1))
            self.assertFalse(an.waiting(self.db,1))
            an.callback(self.db,cq,1,1,8,"an:ok")
            an.callback(self.db,cq,1,1,7,"an:cancel")
            self.assertEqual(an.st_get(self.db,"an:1")["wait"],"name")
            an.callback(self.db,{},1,1,8,"an:cancel")
            self.assertIn("Заполнение отменено",edit.call_args.args[2])
            self.assertFalse(an.waiting(self.db,1))
            send.assert_not_called()

    def test_round_trip_in_one_telegram_message(self):
        screen = {"chat":{"id":1},"message_id":51,"text":"Меню"}
        def fake(method, **kw):
            self.assertEqual(method,"editMessageText")
            self.assertEqual((kw["chat_id"],kw["message_id"]),(1,51))
            screen.update(text=kw["text"],reply_markup=kw["reply_markup"])
            return screen
        def tap(action):
            options = [item["callback_data"] for row in screen["reply_markup"]["inline_keyboard"]
                       for item in row if "callback_data" in item]
            key = next((k for k in options if k == action or
                        (k.startswith("rc:") and action in k.split(":")[1:])),None)
            self.assertIsNotNone(key, (action,options))
            b.on_callback(self.db,{"id":"q","from":{"id":1},"message":screen,"data":key})
        with patch.object(b,"tg",side_effect=fake), patch.object(b,"_answer"), \
                patch.object(b,"podbor_allowed",return_value=True), patch.object(b,"member",return_value=True), \
                patch.object(b.RC,"MODE","on"):
            screen["reply_markup"]=b.home_kb(self.db,1)
            for action in ("salary:start","p:barista","r:barista:msk","e:barista:msk:lt1",
                           "rc:start:barista:msk:lt1","hour"):
                tap(action)
            b.RC.message(b,self.db,1,"350",52)
            for action in ("12","15","skip","jobs","result","jobs","pb:quick:rate:barista:msk:lt1","home:start","emp","home:start"):
                tap(action)
            self.assertEqual(screen["text"],b.welcome(self.db,1))
            self.assertEqual(b.RC.last(self.db,1)["rate"],350)

    def test_referral_uses_menu_but_preserves_announcement(self):
        iv = b.IV
        with patch.object(iv,"MODE","on"), patch.object(iv,"month_closed",return_value=False), \
                patch.object(b,"edit") as edit, patch.object(b,"send") as send:
            for source in ("menu","salary","jobs"):
                for action in ("open","terms","back"):
                    iv.callback(self.db,1,1,13,"iv:"+action+":"+source)
                    self.assertEqual(edit.call_args.args[:2],(1,13))
                self.assertIn("iv:home",str(edit.call_args))
            send.assert_not_called()
            iv.callback(self.db,1,1,13,"iv:open:ann")
            send.assert_called_once()

    def test_application_manual_entries_and_preview(self):
        an = b.AN
        def tap(action):
            an.callback(self.db, {"from":{"id":1,"username":"example"}},1,1,7,"an:"+action)
        def enter(text):
            self.assertTrue(an.on_message(self.db, {"chat":{"id":1},"from":{"id":1},"text":text}))
        with patch.object(an,"MODE","on"), patch.object(b,"send") as send, \
                patch.object(b,"edit",return_value={"message_id":7}) as edit:
            an.start(self.db,1,1,7)
            tap("ok")
            enter("123")
            enter("Анна")
            tap("p:other")
            enter("Сушист")
            tap("e:lt1")
            tap("w:mo")
            enter("???")
            enter("Химки")
            tap("s:4000")
            tap("g:"+next(iter(an.SCHED_NAMES)))
            enter("Люблю готовить")
            tap("skip:photo")
            tap("c:tg")
            self.assertIn("Проверь анкету",edit.call_args.args[2])
            self.assertIn("Химки",edit.call_args.args[2])
            tap("restart")
            self.assertEqual(an.st_get(self.db,"an:1")["wait"],"name")
            tap("cancel")
            self.assertFalse(an.waiting(self.db,1))
            self.assertTrue(all(c.args[:2]==(1,7) for c in edit.call_args_list))
            send.assert_not_called()

    def test_employer_city(self):
        an = b.AN
        with patch.object(b,"edit",return_value={"message_id":15}) as edit, patch.object(b,"send") as send:
            for action in ("ae:start","ae:p:bar","ae:w:mo"):
                an.emp_callback(self.db,1,1,15,action)
            for city in ("???","Химки"):
                an.emp_city(self.db,{"chat":{"id":1},"from":{"id":1},"text":city})
            self.assertEqual(an.st_get(self.db,"ae:1")["place"],"Химки")
            self.assertTrue(all(c.args[:2]==(1,15) for c in edit.call_args_list))
            send.assert_not_called()

    def setUp(self):
        self.db = b.db_connect(":memory:")
        self.addCleanup(self.db.close)
        for mod in (b.AN, b.IV, b.RM, b.PO, b.ZP):
            mod.init(b)
        b.touch_user(self.db, 1)

    def test_search_from_menu_and_manual_city(self):
        cq = {"id":"q", "from":{"id":1}, "data":"pb:start",
              "message":{"message_id":30, "text":"Меню", "chat":{"id":1},
                         "reply_markup":b.kb([[b.PODBOR_BTN],[("Меню","home:start")]])}}
        msg = {"chat":{"id":1},"from":{"id":1},"message_id":31}
        with patch.object(b,"_answer"), patch.object(b,"podbor_allowed",return_value=True), \
                patch.object(b,"send") as send, patch.object(b,"edit",return_value={"message_id":30}) as edit:
            b.on_callback(self.db,cq)
            self.assertEqual(edit.call_args.args[:2],(1,30))
            b.pb_callback(self.db,1,1,30,"pb:p:bar")
            b.pb_callback(self.db,1,1,30,"pb:w:mo")
            b.pb_city_text(self.db,msg,"???")
            self.assertIn("pb:b:w", str(edit.call_args))
            b.pb_city_text(self.db,msg,"Химки")
            self.assertIn("3/5", edit.call_args.args[2])
            self.assertTrue(all(c.args[:2]==(1,30) for c in edit.call_args_list))
            self.assertNotIn("city_mid", b.pb_get(self.db,1))
            send.assert_not_called()


    def press(self, action):
        b.on_callback(self.db, {"id":"q", "from":{"id":1}, "data":action,
            "message":{"chat":{"id":1,"type":"private"}, "message_id":51, "text":"Меню"}})

    def test_salary_navigation_and_city_exit(self):
        self.addCleanup(b.RC.clear, 1)
        with patch.object(b,"_answer"), patch.object(b,"member",return_value=True), \
                patch.object(b.RC,"MODE","on"), patch.object(b,"podbor_allowed",return_value=True), \
                patch.object(b,"edit",return_value={"message_id":51}) as edit:
            for action in ("pb:p:barista", "pb:w:mo"):
                self.press(action)
                self.assertIn("home:start", str(edit.call_args))
            self.press("home:start")
            st = b.pb_get(self.db,1)
            self.assertNotIn("wait",st)
            self.assertNotIn("city_mid",st)
            self.assertEqual(st["step"],"w")
            for action in ("p:barista","r:barista:mo","e:barista:mo:lt1","rc:start:barista:mo:lt1",
                           "nav:result:barista:mo:lt1","nav:exp:barista:mo","nav:region:barista"):
                self.press(action)
                self.assertNotIn("ищешь работу",edit.call_args.args[2])
                self.assertEqual(edit.call_args.args[3]["inline_keyboard"][-1][-1]["callback_data"],"home:start")
            self.assertNotIn(1,b.RC.sessions)
            self.assertEqual(self.db.execute("SELECT COUNT(*) FROM events WHERE type='result'").fetchone()[0],1)

    def test_compare_region_and_back(self):
        self.addCleanup(b.RC.clear, 1)
        with patch.object(b,"_answer"), patch.object(b,"member",return_value=True), \
                patch.object(b.RC,"MODE","on"), patch.object(b,"edit",return_value={"message_id":51}) as edit:
            self.press("rc:new:barista:mo:lt1")
            self.press("rc:"+b.RC.sessions[1]["token"]+":barista")
            self.assertIn("С вакансиями какого региона сравнить твою ставку?",edit.call_args.args[2])
            rows = edit.call_args.args[3]["inline_keyboard"]
            self.assertEqual([x["text"] for x in rows[-1]],["⬅️ Назад","🏠 В меню"])
            self.press(rows[-1][0]["callback_data"])
            self.assertEqual(b.RC.sessions[1]["step"],"prof")

    def test_draft_pause_and_resume_city(self):
        a = b.AN
        def enter(text):
            self.assertTrue(a.on_message(self.db, {"chat":{"id":1},"from":{"id":1},"text":text}))
        with patch.object(a,"MODE","on"), patch.object(b,"_answer"), \
                patch.object(b,"edit",return_value={"message_id":51}) as edit:
            self.press("an:ok")
            enter("Анна")
            self.press("an:p:other")
            enter("Сушист")
            self.press("an:back")
            self.assertEqual(a.st_get(self.db,"an:1")["wait"],"prof")
            enter("Сушист")
            self.press("an:e:lt1")
            self.press("an:w:mo")
            self.press("home:start")
            self.assertFalse(a.waiting(self.db,1))
            self.assertIn("Продолжить анкету", str(edit.call_args))
            self.press("an:start")
            self.assertEqual(edit.call_args.args[2],a.ASK_CITY)
            enter("Химки")
            self.press("an:back")
            d = a.st_get(self.db,"an:1")
            self.assertEqual((d["name"],d["prof_text"],d["wait"]),("Анна","Сушист","city"))
            self.press("an:cancel")
            self.assertFalse(a.st_get(self.db,"an:1"))

    def test_graduate_back_skips_prefilled_questions(self):
        a = b.AN
        with patch.object(a,"MODE","on"), patch.object(b,"_answer"), \
                patch.object(b,"edit",return_value={"message_id":51}) as edit:
            self.press("an:ok")
            d = a.st_get(self.db,"an:1")
            d.update(_graduate=True, prof="barista", exp="lt1")
            a.st_set(self.db,"an:1",d)
            for name in ("Анна","Ирина"):
                a.on_message(self.db,{"chat":{"id":1},"from":{"id":1},"text":name})
                self.assertEqual(edit.call_args.args[2],a.ASK_PLACE)
                self.press("an:back")
                self.assertEqual(edit.call_args.args[2],a.ASK_NAME)

    def test_quick_full_search_and_opt_in(self):
        with patch.object(b,"_answer"), patch.object(b,"podbor_allowed",return_value=True), \
                patch.object(b,"member",return_value=True), patch.object(b,"send"), \
                patch.object(b,"edit",return_value={"message_id":51}) as edit:
            self.press("e:cook:msk:lt1")
            self.press("f:cook")
            markup=b.final_kb(1,self.db,"cook")
            self.assertNotIn("Я работодатель",str(markup))
            self.assertNotIn("Подработка курьером",str(markup))
            self.assertIn("wk:ask:cook:msk",str(markup))
            self.press(markup["inline_keyboard"][0][0]["callback_data"])
            for fragment in ("Повар","Москва","До 1 года","минимум"):
                self.assertIn(fragment,edit.call_args.args[2])
            self.press("pb:s:5000")
            self.assertIn("график",edit.call_args.args[2])
            self.press("pb:g:shift")
            self.assertIn("5 000", edit.call_args.args[2])
            self.assertIsNone(self.db.execute("SELECT 1 FROM subs").fetchone())
            self.press(edit.call_args.args[3]["inline_keyboard"][0][0]["callback_data"])
            self.assertEqual(b.sub_state(self.db,1,b.pb_get(self.db,1)),"same")
            report="\n".join(b.RT.report(self.db,set(),{}))
            self.assertIn("Из полного разбора · 1 → 1 → 1 → 1",report)
            self.assertIn("Из сравнения ставок · 0 → 0 → 0 → 0",report)

    def test_quick_region_and_preserve_subscription(self):
        old=dict(prof="bar",exp="none",place="msk",salary=0,schedule="any",done=True)
        b.pb_set(self.db,1,old)
        with patch.object(b,"_answer"), patch.object(b,"podbor_allowed",return_value=True), \
                patch.object(b,"member",return_value=True), patch.object(b,"send"), \
                patch.object(b,"edit",return_value={"message_id":51}) as edit:
            self.press("sb:on")
            self.press("pb:quick:rate:cook:mo:lt1")
            self.assertIn("городе Подмосковья",edit.call_args.args[2])
            self.press("home:start")
            self.assertEqual(b.pb_get(self.db,1),old)
            self.press("pb:quick:rate:cook:mo:lt1")
            b.pb_city_text(self.db,{"chat":{"id":1},"from":{"id":1}},"Химки")
            self.assertIn("Химки",edit.call_args.args[2])
            self.assertIn("минимум",edit.call_args.args[2])
            self.press("pb:s:4000")
            self.press("pb:g:part")
            request = edit.call_args.args[3]["inline_keyboard"][0][0]["callback_data"]
            self.press(request)
            msg = edit.call_args.args
            self.assertIn("Химки",msg[2])
            self.assertIn("Бармен",msg[2])
            confirm, cancel = [r[0]["callback_data"] for r in msg[3]["inline_keyboard"][:2]]
            self.press(cancel)
            self.assertEqual(b.sub_state(self.db,1,old),"same")
            self.press("pb:s:6000")
            self.press(confirm)
            self.press(request)
            self.assertEqual(b.sub_state(self.db,1,old),"same")
            self.press("sb:on")
            self.press(edit.call_args.args[3]["inline_keyboard"][0][0]["callback_data"])
            self.assertEqual(b.sub_state(self.db,1,b.pb_get(self.db,1)),"same")
            self.assertEqual(b.pb_get(self.db,1)["place"],"Химки")

    def test_quick_back_to_full_without_repeating_questions(self):
        old = dict(prof="bar",exp="none",place="msk",salary=0,schedule="any",done=True)
        b.pb_set(self.db,1,old)
        with patch.object(b,"_answer"), patch.object(b,"podbor_allowed",return_value=True), \
                patch.object(b,"member",return_value=True) as member, patch.object(b,"edit") as edit:
            self.press("e:cook:msk:lt1")
            def back():
                self.press(edit.call_args.args[3]["inline_keyboard"][-1][0]["callback_data"])
            self.press("pb:quick:full:cook:msk:lt1")
            self.press("pb:s:4000")
            back()
            self.assertIn("минимум",edit.call_args.args[2])
            back()
            self.assertEqual(edit.call_args.args[2],b.full_text(self.db,"cook"))
            self.assertEqual(b.pb_get(self.db,1),old)
            self.press("pb:quick:full:cook:mo:lt1")
            b.pb_city_text(self.db,{"chat":{"id":1},"from":{"id":1}},"Химки")
            back()
            self.assertEqual(b.pb_get(self.db,1)["wait"],"city")
            back()
            self.assertEqual(b.pb_get(self.db,1),old)
            self.press("pb:quick:full:cook:msk:lt1")
            member.return_value=False
            self.press("pb:b:e")
            self.assertEqual(edit.call_args.args[2],b.T.NEED_SUB)
            self.assertEqual(self.db.execute("SELECT COUNT(*) FROM events WHERE type='full'").fetchone()[0],0)

    def test_quick_back_to_higher_rates(self):
        with patch.object(b,"_answer"), patch.object(b,"podbor_allowed",return_value=True), \
                patch.object(b.RC,"MODE","on"), patch.object(b,"member",return_value=True), \
                patch.object(b,"edit") as edit, patch.object(b.RC,"higher",return_value="Ставки выше"):
            b.RC.remember(self.db,1,dict(prof="cook",reg="msk",exp="lt1",rate=3000,
                unit="shift",hours=12,shifts=15,tips=None,revision="a"*16))
            self.press("pb:quick:rate:cook:msk:lt1")
            self.press(edit.call_args.args[3]["inline_keyboard"][-1][0]["callback_data"])
            self.assertEqual(edit.call_args.args[2],"Ставки выше")
            self.assertEqual(b.pb_get(self.db,1),{})

    def menu_simulator(self):
        for obj,key,value in [(b,"member",True),(b,"podbor_allowed",True),(b.AN,"allowed",True),
                              (b.AN,"emp_allowed",True),(b.IV,"enabled",True),(b.IV,"allowed",True),
                              (b.IV,"month_closed",False),(b,"_answer",None)]:
            p=patch.object(obj,key,return_value=value)
            p.start()
            self.addCleanup(p.stop)
        for mod in (b.IV,b.RC):
            p=patch.object(mod,"MODE","on")
            p.start()
            self.addCleanup(p.stop)
        b.RC.clear(1)
        self.addCleanup(b.RC.clear,1)
        screen={"chat":{"type":"private","id":1},"message_id":51,"text":"Меню",
                "reply_markup":b.home_kb(self.db,1)}
        def fake(method,**kw):
            self.assertEqual(method,"editMessageText")
            self.assertEqual((kw["chat_id"],kw["message_id"]),(1,51))
            screen.update(text=kw["text"],reply_markup=kw.get("reply_markup"))
            return screen
        p=patch.object(b,"tg",side_effect=fake)
        p.start()
        self.addCleanup(p.stop)
        def tap(*path):
            for target in path:
                choices=[x["callback_data"] for row in screen["reply_markup"]["inline_keyboard"]
                         for x in row if "callback_data" in x]
                self.assertTrue(all(len(x.encode())<=64 for x in choices))
                action=next((x for x in choices if x==target or target.endswith(":") and x.startswith(target)),None)
                self.assertIsNotNone(action,(target,choices))
                b.on_callback(self.db,{"id":"q","from":{"id":1},"message":screen,"data":action})
        return screen,tap

    def test_same_message_contextual_returns(self):
        screen,tap=self.menu_simulator()
        tap("salary:start","emp","ae:start","emp","salary:start","an:start","salary:start",
            "iv:open","iv:terms:menu","iv:back:menu","salary:start","pb:start","salary:start",
            "p:cook","r:cook:msk","e:cook:msk:lt1")
        preview=screen["text"]
        tap("restart","nav:result:cook:msk:lt1")
        self.assertEqual(screen["text"],preview)
        tap("rc:start:cook:msk:lt1","nav:result:cook:msk:lt1","f:cook")
        full=screen["text"]
        tap("rc:start:cook:msk:lt1","nav:full:cook","an:start","nav:full:cook")
        self.assertEqual(screen["text"],full)
        tap("wk:ask:cook:msk","wk:on:cook:msk","wk:off:cook:msk","nav:full:cook")
        self.assertEqual(screen["text"],full)
        tap("nav:result:cook:msk:lt1","nav:exp:cook:msk","nav:region:cook","salary:start","home:start")
        self.assertEqual(screen["text"],b.welcome(self.db,1))

    def test_search_submenus_and_mailing_in_place(self):
        screen,tap=self.menu_simulator()
        tap("pb:start","pb:p:cook","pb:w:msk","pb:e:lt1","pb:s:4000","pb:g:part")
        before=b.pb_get(self.db,1)
        tap("an:start","nav:jobs","iv:open:jobs","iv:terms:jobs","iv:back:jobs","nav:jobs",
            "pb:again","pb:p:bar","pb:b:p","nav:jobs")
        self.assertEqual(b.pb_get(self.db,1),before)
        for key in ("w","e","s","g"):
            tap("pb:c:"+key,"pb:b:")
            self.assertEqual(b.pb_get(self.db,1),before)
        tap("sb:want:","nav:jobs","sb:off","sb:edit")
        self.assertEqual(b.sub_state(self.db,1,b.pb_get(self.db,1)),"none")
        tap("home:start")
        self.assertEqual(screen["text"],b.welcome(self.db,1))

    def test_employer_back_to_place_and_filters(self):
        screen,tap=self.menu_simulator()
        tap("emp","ae:start","ae:p:cook","ae:w:msk","ae:on","ae:off",
            "ae:p:cook","ae:w:mo","ae:p:cook","ae:new","emp","home:start")
        self.assertFalse(b.AN.waiting(self.db,1))
        self.assertEqual(screen["text"],b.welcome(self.db,1))
