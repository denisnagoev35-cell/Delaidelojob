"""Public vacancy pipeline only. SQLite in memory, no API or Telegram calls."""
import json
import time
import unittest
from contextlib import ExitStack
from unittest.mock import patch

import bot as b
import podbor as pb
import vacancy_geo as geo


class VacancyGeo(unittest.TestCase):
    def setUp(self):
        self.db = b.db_connect(":memory:")
        self.addCleanup(self.db.close)
        stack = ExitStack()
        self.addCleanup(stack.close)
        for obj, key, value in [(b.ZP,"B",b),(b.DG,"B",b),(b.ZP,"MIN",1),(geo,"TOKEN","")]:
            stack.enter_context(patch.object(obj,key,value))
        self.ask = stack.enter_context(patch.object(b,"ask_admins"))
        stack.enter_context(patch.object(pb,"gpt_parse",return_value=None))
        self.q = dict(prof="bar",place="Красногорск",exp="none",salary=0,schedule="any")

    def add(self, n, addr):
        self.ask.reset_mock()
        body = "🍸 Бармен — 5 000 ₽ за смену\n📍 "+addr+"\n⏰ 2/2\n👤 Без опыта\n#бармен"
        b.save_post(self.db,dict(message_id=n,date=int(time.time())-10,text=body))
        return b.analyze_post(self.db,n,notify=True)["city"]

    def test_local(self):
        for i,(address,city) in enumerate([
            ("ТЦ «Авиапарк»","Москва"), ("ЖК «Красногорский»","Нахабино"),
            ("Патриаршие пруды","Москва"), ("Красногорский бульвар, 4","Красногорск"),
            ("«Кофе» · м. Митино, Павшинская пойма","Красногорск"),
            ("Химки, м. Белорусская","Химки"), ("МЦД Павшино","Красногорск"),
            ("ул. Тверская, 12",None), ("м. Котельники",None), ("«Москва»",None),
            ("ул. Ленина, 5",None), ("ул. Московская, 5",None)]):
            with self.subTest(address=address):
                self.assertEqual(self.add(i+1,address),city)
                self.assertEqual(self.ask.called,city is None)

    def test_restore(self):
        place = "ул. Тверская, 12"
        self.assertEqual(pb.restore_city(place,"Повар\nАдрес: Дубна, "+place),"Дубна, "+place)
        self.assertEqual(pb.restore_city(place,"Москва, "+place+"а"),place)
        self.assertEqual(pb.restore_city(place,"Москва, "+place+"\nДубна, "+place),place)

    def test_memory(self):
        address = "«Смена» · ул. Ленина, 5"
        self.assertIsNone(self.add(1,address))
        pb.set_field(self.db,1,manual=True,city="Химки")
        self.assertEqual(self.add(2,address),"Химки")
        self.ask.assert_not_called()
        self.assertIsNone(self.add(3,address+"а"))
        self.assertIsNone(self.add(4,address.replace("Смена","Чай")))
        pb.set_field(self.db,2,manual=True,city="Дубна")
        self.assertIsNone(self.add(5,address))
        self.assertEqual(b.analyze_post(self.db,1,notify=True,force=True)["city"],"Химки")

    def check_all(self):
        self.ask.assert_not_called()
        self.assertEqual(len(pb.match(self.db,self.q)[0]),1)
        self.assertFalse(pb.match(self.db,dict(self.q,place="msk"))[0])
        graduate = b.GR.query(dict(prof="bar",exp="none",reg="mo"))
        self.assertEqual(len(pb.match(self.db,graduate)[0]),1)
        self.assertIn("Красногорск",b.DG.build(self.db)[0])
        self.assertEqual(len(b.ZP.rows(self.db,"bar","mo")),1)
        self.assertFalse(b.ZP.rows(self.db,"bar","msk"))
        self.assertEqual(b.ZP.index_data(self.db,"mo")[1],1)
        groups = b.RC.snapshot(self.db)["groups"]
        self.assertIn("bar:mo:shift",groups)
        self.assertNotIn("bar:msk:shift",groups)
        for uid,place in [(1,"msk"),(2,"Красногорск")]:
            self.db.execute("INSERT INTO subs(user_id,query,active,created) VALUES(?,?,1,?)",
                            (uid,json.dumps(dict(self.q,place=place)),int(time.time())))
        with patch.object(b,"podbor_allowed",return_value=True),patch.object(b,"deliver") as deliver:
            b.notify_subscribers(self.db,1)
            deliver.assert_called_once()
            self.assertEqual(deliver.call_args.args[1]["user_id"],2)

    def test_all_consumers(self):
        self.add(1,"Павшинская пойма")
        self.check_all()

    def test_manual_wins(self):
        self.add(1,"Патриаршие пруды")
        pb.set_field(self.db,1,manual=True,city="Красногорск")
        b.analyze_post(self.db,1,notify=True,force=True)
        self.check_all()

    def test_geocoder(self):
        data = dict(street="Тестовая",street_type="ул",house="7",city="Красногорск",region_iso_code="RU-MOS",
                    fias_level="8",fias_actuality_state="0")
        with patch.object(geo,"TOKEN","mock"),patch.object(geo,"suggestions",return_value=[dict(data=data)]) as api:
            self.add(1,"«Кафе» · ул. Тестовая, 7")
            api.assert_called_once_with("ул. тестовая, 7")
            self.check_all()
            api.return_value=[dict(data=data),dict(data=dict(data,city="Химки"))]
            self.assertIsNone(self.add(2,"ул. Тестовая, 7"))
            api.side_effect=TimeoutError
            self.assertIsNone(self.add(3,"ул. Тестовая, 7"))
            self.assertTrue(self.ask.called)

    def test_two_sites_keep_separate(self):
        text = ("🍸 Бармен — 5 000 ₽ за смену\n📍 Павшинская пойма\n"
                "🍽 Официант — 4 000 ₽ за смену\n📍 ТЦ «Авиапарк»")
        offers = pb.structured_offers(text)
        self.assertEqual([(o["prof"],o["cities"]) for o in offers],
                         [("bar",["Красногорск"]),("waiter",["Москва"])])
        self.assertIsNone(geo.memory_key(pb.location_lines(text)))

    def test_existing(self):
        self.add(1,"Павшинская пойма")
        self.db.execute("UPDATE vac SET city=NULL,cities=NULL,geo_source=NULL")
        pb.backfill_locations(self.db)
        pb.backfill_locations(self.db)
        self.check_all()

    def test_mixed_metro_branches(self):
        for addr in ("м. Мякинино, Тульская и Белорусская", "м. Мякинино; Тульская; Белорусская",
                     "м. Мякинино / м. Тульская / м. Белорусская",
                     "м. Мякинино\n📍 м. Тульская\n📍 м. Белорусская"):
            with self.subTest(addr=addr):
                self.assertEqual(pb._location(["📍 "+addr])[0],["Красногорск","Москва"])
        self.add(475,"м. Мякинино, Тульская и Белорусская")
        self.ask.assert_not_called()
        for region in ("msk","mo"):
            self.assertEqual(len(b.ZP.rows(self.db,"bar",region)),1)
        self.assertEqual(len(b.ZP.rows(self.db,"bar")),1)
        for place in ("msk","Красногорск","mo"):
            self.assertEqual(len(pb.match(self.db,dict(self.q,place=place))[0]),1)
        self.assertFalse(pb.match(self.db,dict(self.q,place="Химки"))[0])
        self.assertIn("Белорусская",b.DG.build(self.db)[0])
        self.assertIn("Белорусская",b.vac_card(self.db,475))

    def test_restore_manual_city_only(self):
        self.add(475,"м. Мякинино, Тульская, Белорусская")
        pb.set_field(self.db,475,manual=True,city="Москва",unit="hour",sal_min=255,sal_max=335)
        with patch.object(b,"send") as send,patch.object(b,"notify_subscribers") as notify:
            b.on_admin(self.db,{"chat":{"id":1}},"/mesto 475 авто")
            self.assertIn("Белорусская",send.call_args.args[1])
            notify.assert_not_called()
        row=pb.get_vac(self.db,475)
        self.assertEqual(pb.row_cities(row),["Красногорск","Москва"])
        self.assertEqual(json.loads(row["manual"]),dict(unit="hour",sal_min=255,sal_max=335))
        self.add(476,"м. Тульская, м. Котельники")
        pb.set_field(self.db,476,manual=True,city="Москва")
        self.assertFalse(pb.restore_station_list(self.db,476))
        self.assertEqual(pb.get_vac(self.db,476)["city"],"Москва")

    def recipients(self):
        for uid,place in enumerate(("msk","Красногорск","mo","Химки","any"),1):
            self.db.execute("INSERT INTO subs(user_id,query,active,created) VALUES(?,?,1,?)",
                            (uid,json.dumps(dict(self.q,place=place)),int(time.time())))
        self.db.commit()
        with patch.object(b,"member",return_value=True),patch.object(b,"podbor_allowed",return_value=True), \
             patch.object(b,"msk_now",return_value=time.gmtime(12*3600)),patch.object(b,"send") as send:
            b.notify_subscribers(self.db,475)
            b.notify_subscribers(self.db,475)
            return sorted(call.args[0] for call in send.call_args_list)

    def test_delivery_multiple_branches(self):
        self.add(475,"Москва, м. Тульская\n📍 м. Мякинино\n📍 м. Белорусская")
        self.assertEqual(self.recipients(),[1,2,3,5])

    def test_manual_multiple_cities_survive(self):
        self.add(475,"ул. Центральная, 2")
        with patch.object(b,"send"):
            b.on_admin(self.db,{"chat":{"id":1}},"/mesto 475 Москва, Красногорск")
        b.analyze_post(self.db,475,force=True,use_gpt=False)
        self.assertEqual(self.recipients(),[1,2,3,5])

    def test_delivery_only_correct_role(self):
        body="🍸 Бармен — 5 000 ₽ за смену\n📍 м. Мякинино\n🍽 Официант — 4 000 ₽ за смену\n📍 м. Тульская\nБармен · 👤 Без опыта\nОфициант · 👤 Без опыта\n#бармен #официант"
        b.save_post(self.db,dict(message_id=475,date=int(time.time())-10,text=body))
        b.analyze_post(self.db,475,use_gpt=False)
        self.q["exp"]="1to3"
        self.assertEqual(self.recipients(),[2,3,5])

    def test_ochakovo_shift(self):
        body = "#хостес\n🛎 Хостес — 4 500 ₽ за смену + 10% + чай\n📍 Очаковское шоссе 5к3\n⭐ Подмена · 1 января · питание 2 раза"
        b.save_post(self.db,dict(message_id=821,date=int(time.time())-10,text=body))
        self.assertEqual(b.analyze_post(self.db,821,notify=True)["city"],"Москва")
        self.ask.assert_not_called()
        for i,addr in enumerate(("Очаковское ш., 5 к. 3","Очаковское шоссе, д. 5, корпус 3","«Кафе» · Очаковское шоссе 5к3")):
            self.assertEqual(self.add(830+i,addr),"Москва")
        self.assertEqual(self.add(840,"Химки, Очаковское шоссе 5к3"),"Химки")
        self.assertIsNone(self.add(841,"«Очаковское шоссе»"))

    def test_exact_block_and_road(self):
        data = dict(street="Тестовое",street_type="ш",house="5",block="3",block_type="к",
                    region_iso_code="RU-MOW",fias_level="8",fias_actuality_state="0")
        with patch.object(geo,"TOKEN","mock"), patch.object(geo,"suggestions") as api:
            api.return_value=[dict(data=data)]
            for address in ("Тестовое шоссе 5к3","Тестовое ш., д. 5, корп. 3","шоссе Тестовое 5 корпус 3"):
                self.assertEqual(geo.lookup(address,{}),"Москва")
            for changes in (dict(block="2"),dict(block_type="стр"),dict(house="6"),dict(street_type="ул")):
                api.return_value=[dict(data=dict(data,**changes))]
                self.assertIsNone(geo.lookup("Тестовое шоссе 5к3",{}))
