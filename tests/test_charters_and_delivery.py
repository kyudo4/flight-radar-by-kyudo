import json
import sys
import unittest
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scanner"))
import charter_scan as charter
import friends_scanner as radar
import gflights
import google_browser as browser
import rainbow
import telegram_delivery as delivery


BOARD = {"destination": "BKK", "link": rainbow.ROOT + "/tajlandia/bangkok"}
NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)
F = {"origins":["WAW"], "destinations":["HKT"], "from":"2027-01-30", "to":"2027-01-30",
     "cabins":["ECONOMY"], "budget_pln":1900, "max_stops":1, "max_duration_h":17}


def snapshot(*, one_way=True, people=None, price=1300, total=1300, min_price=1, direction="BKK",
             timetable_pending=False, include_scheduled=True, origin="WAW", day="2027-01-30",
             dep_clock="18:00", arr_clock="10:05", shift=None, duration="10:5"):
    # Minimal replica of the reference-table encoding used in the public HTML.
    vals = []
    def put(x):
        i = len(vals); vals.append(x); return i
    def obj(**fields): return put({k:put(v) for k,v in fields.items()})
    people = people if people is not None else [rainbow.ADULT]
    obj(skad=[], oneWay=one_way, wiek=[put(p) for p in people])
    start = obj(Iata=origin, Godzina=dep_clock)
    end = obj(Iata=direction, Godzina=arr_clock, Przesuniecie=shift)
    leg = put({"Wylot":start, "Przylot":end, "CzasLotu":put(duration), "Cena":put(price),
               "CenaRazem":put(total), "Pakiety":put([put("ticket")]), "NazwaPrzewoznika":put("LOT"),
               "KodPrzewoznikaIata":put("LO"), "NumerLotu":put("LO6515")})
    tickets = [leg] if include_scheduled else []
    if timetable_pending:
        tickets.append(put({**vals[leg], "CzasLotu":put(None), "NumerLotu":put(""),
                            "Wylot":obj(Iata="WAW", Godzina=""), "Przylot":obj(Iata=direction, Godzina="")}))
    group = obj(Data=day, Cena=min_price, Bilety=tickets)
    obj(wyloty=[group], przyloty=[])
    return '<script id="__NUXT_DATA__" type="application/json">'+json.dumps(vals)+'</script>'


def ticket(**opts):
    return rainbow.departures(snapshot(**opts), BOARD, date(2026,12,12))[0]


def onward(clock="2:05 PM", price=400, stops=0, flight_day="January 31"):
    return {"airline_name":"Example Air", "price_pln":price, "duration_h":1.5, "stops":stops,
            "rendered_card":True, "departure":f"{clock} on Sunday, {flight_day} → 3:35 PM"}


class PublicCharterTest(unittest.TestCase):
    def test_calendar_minimum_is_not_a_ticket_price(self):
        leg = ticket(min_price=1)
        self.assertEqual(leg["price"],1300)
        self.assertEqual(leg["minutes"],605)
        self.assertTrue(leg["link"].startswith(rainbow.ROOT+"/"))
        self.assertEqual(rainbow.departures(snapshot(direction="DMK"), BOARD, NOW.date()), [])

    def test_round_trip_adult_counts_and_ambiguous_prices_fail_closed(self):
        for kwargs in ({"one_way":False}, {"people":[rainbow.ADULT,rainbow.ADULT]}, {"total":2600}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                rainbow.departures(snapshot(**kwargs), BOARD, NOW.date())
        self.assertEqual(rainbow.departures(snapshot(), BOARD, date(2027,2,1)), [])

    def test_an_unpublished_timetable_does_not_hide_other_flights_on_the_same_board(self):
        flights = rainbow.departures(snapshot(timetable_pending=True), BOARD, NOW.date())
        self.assertEqual([(leg["number"],leg["price"]) for leg in flights], [("LO6515",1300)])
        self.assertEqual(rainbow.departures(snapshot(timetable_pending=True, include_scheduled=False),
                                            BOARD, NOW.date()), [])

    def test_overnight_transfer_two_tickets_total_time_and_price(self):
        leg = ticket()
        self.assertEqual(charter.onward_days(leg), ("2027-01-31", "2027-02-01"))
        row = charter.connection(leg, "HKT", "2027-01-31", onward(), F)
        self.assertEqual((row["price"],row["minutes"],row["wait_minutes"],row["changes"]), (1700,935,240,1))
        self.assertEqual(row["onward"]["origin"], "BKK")
        self.assertNotEqual(row["leg"]["link"],row["onward"]["link"])

    def test_insufficient_buffer_date_budget_stops_exclusions_and_unknown_time_rejected(self):
        leg=ticket()
        for fl, filt in [(onward("2:04 PM"),F),(onward(flight_day="February 1"),F),
                         (onward(price=900),F),(onward(stops=1),F),(onward(),{**F,"max_duration_h":15}),
                         (onward(),{**F,"excluded_airlines":["example"]}),({**onward(),"rendered_card":False},F)]:
            with self.subTest(fl=fl,filt=filt):
                self.assertIsNone(charter.connection(leg,"HKT","2027-01-31",fl,filt))
        self.assertFalse(charter.onward_days({**leg,"arrive_time":"09:05"}))

    def test_onward_departure_written_without_minutes_is_supported(self):
        row = charter.connection(ticket(), "HKT", "2027-01-31", onward("3 PM"), F)
        self.assertEqual(row["onward"]["depart_at"], "2027-01-31T15:00:00+07:00")
        self.assertIsNone(charter.connection(ticket(), "HKT", "2027-01-31", onward("1 PM"), F))

    def test_unpriced_connection_is_a_lead_not_a_total(self):
        leg = ticket()
        rows = charter.build_results(F, {"BKK":[leg]}, {}, NOW)
        self.assertEqual([x["kind"] for x in rows], ["lead"])
        self.assertNotIn("price",rows[0])
        self.assertFalse(charter.build_results({**F,"direct_only":True},{"BKK":[leg]}, {}, NOW))
        self.assertFalse(charter.build_results({**F,"origins":["GDN"]},{"BKK":[leg]}, {}, NOW))
        self.assertFalse(charter.eligible({**F,"trip_type":"round_trip"}))
        self.assertFalse(charter.eligible({**F,"cabins":["BUSINESS"]}))

    def test_more_expensive_second_ticket_does_not_replace_cheaper_combination(self):
        rows = charter.build_results(F,{"BKK":[ticket()]},{("BKK","HKT","2027-01-31"):[
            onward(price=480),onward(price=410)]},NOW)
        self.assertEqual([(x["kind"],x["price"]) for x in rows],[("combined",1710)])

    def test_shared_daily_lookup_budget_rotates(self):
        keys = ["key-%d" % n for n in range(13)]
        pages = [charter.rotated(keys + keys, 4, s) for s in range(4)]
        self.assertTrue(all(len(p) == 4 for p in pages))
        self.assertEqual(set(sum(pages,[])), set(keys))

    def test_featured_keeps_only_future_departures_within_45_days(self):
        leg = ticket()
        rows = [{**leg,"depart_at":when,"price":p} for when,p in (
            ("2026-12-10T18:00:00+01:00",10), ("2027-02-20T18:00:00+01:00",30),
            ("2027-01-03T18:00:00+01:00",700), ("2026-12-20T18:00:00+01:00",500))]
        self.assertEqual([x["price"] for x in charter.featured(rows,NOW)], [500,700])

    def test_catalog_only_never_reads_accounts_or_queries_google(self):
        board = {**BOARD,"from_pln":1400}
        with patch.object(rainbow,"PublicSite"), patch.object(rainbow,"catalogue",return_value={"BKK":board}), \
             patch.object(rainbow,"arrival_boards",return_value={}), \
             patch.object(rainbow,"departures",return_value=[]), patch.object(charter.time,"sleep"), \
             patch.object(radar,"api",return_value=[]) as api, patch.object(radar,"fetch_all_rows") as users, \
             patch.object(gflights,"fetch_gf") as gf:
            charter.run(catalog_only=True)
            users.assert_not_called(); gf.assert_not_called()
            self.assertEqual([c.args for c in api.call_args_list],[("GET","charter_catalog"),("POST","charter_catalog")])


class InboundCharterTest(unittest.TestCase):
    PL = {"destination":"WAW", "link":rainbow.ROOT+"/polska/warszawa"}

    def back(self, **kw):
        opts = dict(origin="BKK", direction="WAW", day="2027-02-05", dep_clock="13:00",
                    arr_clock="18:00", duration="11:00", price=600, total=600)
        opts.update(kw)
        return rainbow.departures(snapshot(**opts), self.PL, NOW.date())

    def test_select_polish_airport_boards_from_selectable_cities_not_price_minima(self):
        table = [{"Klucz":1,"Miasta":2},"polska",[3,5],{"Klucz":4}, "WAW", {"Klucz":6,"CzyWKonfiguracji":7},"GDN",False]
        html='<script id="__NUXT_DATA__" type="application/json">'+json.dumps(table)+'</script>'
        self.assertEqual(list(rainbow.arrival_boards(html)), ["WAW"])
        self.assertNotIn("from_pln",rainbow.arrival_boards(html)["WAW"])

    def test_reverse_one_way_uses_original_price_and_departure_timezone(self):
        back, = self.back()
        self.assertEqual((back["origin"],back["destination"],back["price"],back["minutes"]),("BKK","WAW",600,660))
        self.assertEqual(back["depart_at"], "2027-02-05T13:00:00+07:00")
        self.assertIn("oneWay=true",back["link"]); self.assertIn("skad=BKK",back["link"])
        self.assertFalse(self.back(origin="KTW"))
        with self.assertRaises(ValueError): self.back(one_way=False)
        with self.assertRaises(ValueError): self.back(total=1200)

    def test_overnight_crossing_and_warsaw_dst(self):
        back, = self.back(origin="CUN",dep_clock="16:50",arr_clock="09:45",shift=1,duration="10:55")
        self.assertEqual((back["minutes"],back["depart_at"]),(655,"2027-02-05T16:50:00-05:00"))
        self.assertFalse(self.back(origin="CUN",dep_clock="16:50",arr_clock="09:45",shift=None,duration="10:55"))
        self.assertIsNone(rainbow.inbound_times("BKK",date(2027,3,28),time(0),time(2,30),None,500))

    def test_feeder_before_charter_to_poland(self):
        import radar_notices
        back,=self.back()
        f=dict(F,origins=["HKT"],destinations=["WAW"],to=back["date"],max_duration_h=20,max_stops=1)
        f["from"]=back["date"]
        board={"WAW":[back]}
        key=("HKT","BKK","2027-02-05")
        self.assertIn((back,key),list(charter.feeder_plan(f,board,NOW)))
        flight=dict(departure="7:30 AM on February 5, 2027",airline_name="Example",
                    stops=0,rendered_card=True,duration_h=1.5,price_pln=150)
        results=charter.build_results(f,board,{key:[flight]},NOW)
        self.assertEqual(len(results),1)
        item=results[0]
        self.assertEqual((item["kind"],item["price"],item["wait_minutes"],item["minutes"]),("feeder",750,240,990))
        self.assertIn("Czarter do Polski",radar_notices.charter_notice(item,NOW)[1])
        for patch in [dict(max_stops=0),dict(max_duration_h=16),dict(budget_pln=749),dict(direct_only=True)]:
            self.assertFalse(charter.build_results({**f,**patch},board,{key:[flight]},NOW))
        for departure in ("7:31 AM on February 5, 2027","7:30 AM on February 4, 2027"):
            self.assertFalse(charter.build_results(f,board,{key:[dict(flight,departure=departure)]},NOW))

    def test_inbound_matches_monitor_by_local_departure_and_actual_route(self):
        back, = self.back()
        f={**F,"origins":["BKK"],"destinations":["WAW"],"from":back["date"],"to":back["date"]}
        self.assertEqual(charter.build_results(f,{"WAW":[back]}, {}, NOW)[0]["kind"],"direct")
        self.assertEqual(charter.build_results({**f,"origins":["DMK"]},{"WAW":[back]}, {}, NOW),[])
        different, = self.back(duration="12:00")
        self.assertEqual((different["published_minutes"],different["minutes"]),(720,660))
        self.assertEqual(charter.build_results({**f,"max_duration_h":11},{"WAW":[different]}, {}, NOW),[])

    def test_round_trip_exact_endpoints_windows_total_price_and_each_direction(self):
        out=ticket(); back,=self.back()
        f={**F,"destinations":["BKK"],"trip_type":"round_trip","return_from":back["date"],"return_to":back["date"],
           "max_duration_h":11,"max_stops":0,"direct_only":True}
        boards={"BKK":[out],"WAW":[back]}
        self.assertTrue(charter.eligible(f))
        self.assertEqual(charter.board_requests(f,boards),{("BKK","WAW")})
        row, = charter.build_results(f,boards,{},NOW)
        self.assertEqual((row["kind"],row["price"],row["return_leg"]["price"]),("round_trip",1900,600))
        for filters, boardset in [({**f,"budget_pln":1899},boards), ({**f,"max_duration_h":10.5},boards),
                                  ({**f,"return_to":"2027-02-04"},boards), (f,{"BKK":[out]}),
                                  (f,{"WAW":[{**back,"origin":"DMK"}],"BKK":[out]}),
                                  ({**f,"excluded_airlines":["other"]},{"WAW":[{**back,"airline":"Other"}],"BKK":[out]})]:
            self.assertFalse(charter.build_results(filters,boardset,{},NOW))
        fast_back = {**back,"date":"2027-01-31","depart_at":"2027-01-31T02:00:00+07:00"}
        self.assertFalse(charter.build_results({**f,"return_from":fast_back["date"]},{"BKK":[out],"WAW":[fast_back]}, {},NOW))
        self.assertEqual(list(charter.first_legs(f,boards,NOW)),[])

    def test_budget_rotation_and_recent_prices_survive_only_unchecked_boards(self):
        arrivals = {k:{**self.PL,"destination":k} for k in ("WAW","GDN","KTW","KRK","POZ","WRO","RZE","LUZ","BZG")}
        plans = [charter.board_plan(["DJE","AGA"],arrivals,{("BKK","GDN"),("KTW","SGN")},i) for i in range(12)]
        self.assertTrue(all(len(p)==len(set(p))<=charter.MAX_BOARDS and "WAW" in p for p in plans))
        self.assertTrue(any("GDN" in p and "BKK" in p for p in plans))
        leg=self.back(day="2026-12-17")[0]
        previous=[{**arrivals["WAW"],"checked_at":(NOW-timedelta(hours=6)).isoformat(),"examples":[leg]},
                  {**arrivals["GDN"],"checked_at":(NOW-timedelta(hours=12)).isoformat(),"examples":[leg]}]
        rows={r["destination"]:r for r in charter.arrival_catalog(arrivals,{},previous,NOW)}
        self.assertEqual(rows["WAW"]["checked_at"],previous[0]["checked_at"]); self.assertEqual(rows["WAW"]["examples"],[leg])
        self.assertNotIn("examples",rows["GDN"])
        self.assertEqual(charter.arrival_catalog({"WAW":self.PL},{"WAW":[]},previous,NOW)[0]["examples"],[])
        self.assertEqual(charter.arrival_examples([leg,{**leg,"price":3000},{**leg,"origin":"DJE"}],NOW),
                         [leg,{**leg,"origin":"DJE"}])

    def test_scanner_persists_inbound_and_round_trip_for_the_right_monitors_without_google(self):
        fixed=datetime(2027,1,1,tzinfo=timezone.utc)
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None): return fixed
        out=ticket(); back,=self.back()
        mon1={**F,"origins":["BKK"],"destinations":["WAW"],"from":back["date"],"to":back["date"]}
        mon2={**F,"destinations":["BKK"],"trip_type":"round_trip","return_from":back["date"],"return_to":back["date"]}
        monitors=[{"id":name,"queue_generation":i,"filters":f} for i,(name,f) in enumerate([("in",mon1),("both",mon2)])]
        with patch.object(charter,"datetime",Clock), patch.object(rainbow,"PublicSite"), \
                patch.object(rainbow,"catalogue",return_value={"BKK":{**BOARD,"from_pln":800}}), \
                patch.object(rainbow,"arrival_boards",return_value={"WAW":self.PL}), \
                patch.object(rainbow,"departures",side_effect=lambda html,b,today: [back if b["destination"]=="WAW" else out]), \
                patch.object(charter.time,"sleep"), patch.object(radar,"fetch_all_rows",return_value=monitors), \
                patch.object(radar,"api",return_value=[]) as api, patch.object(gflights,"fetch_gf") as gf:
            charter.run()
            gf.assert_not_called()
        catalog=next(c.kwargs["body"] for c in api.call_args_list if c.args==("POST","charter_catalog"))
        self.assertEqual([(r["destination"],r["examples"][0]["origin"]) for r in catalog["arrivals"]],[("WAW","BKK")])
        batches=[c.kwargs["body"] for c in api.call_args_list if c.args==("POST","monitor_charters")]
        self.assertEqual([(b["monitor_id"],b["generation"],b["items"][0]["kind"],b["items"][0]["price"],b["partial"]) for b in batches],
                         [("in",0,"direct",600,False),("both",1,"round_trip",1900,False)])


class ReliabilityTest(unittest.TestCase):
    def test_retrying_one_telegram_does_not_interrupt_next_recipient(self):
        def fake_api(method,path,**kwargs):
            if path == "rpc/claim_telegram_outbox":
                return [{"id":str(i),"chat_id":str(i),"message_text":"alert","attempts":n}
                        for i,n in enumerate([1,8,1])]
            return True
        with patch.object(delivery,"api",side_effect=fake_api), patch.object(delivery,"telegram",
                side_effect=[TimeoutError(), RuntimeError("unavailable"), {"ok":True}]):
            self.assertEqual(delivery.deliver_pending(), {"claimed":3,"sent":1,"retried":1,"dead":1})

    def test_no_return_placeholder_in_one_way_alert(self):
        msg=radar.alert_text({"travel_date":"2027-01-30","return_date":None,"aircraft":None,
                              "stops":1,"cabin":"PREMIUM_ECONOMY","price_pln":1300},3,"a")
        self.assertNotIn("None",msg); self.assertNotIn("0h 00m",msg); self.assertIn("Premium Economy",msg)

    def test_rendered_failure_is_not_replayed_by_outer_retry(self):
        with patch.object(gflights,"fetch_gf",side_effect=gflights.RenderedReadExhausted("cards")) as read:
            with self.assertRaises(gflights.SourceParseError):
                radar.fetch_task({"origin":"WAW","dest":"CMB","date":"2027-02-11","cabin":"business"})
            read.assert_called_once()

    def test_do_not_retry_an_already_rendered_card_rejected_by_max_duration(self):
        with patch.object(gflights,"verify_purchase_links") as check:
            self.assertIsNone(radar.recover_rendered_quality_candidate(
                {"rendered_card":True,"price_pln":1000,"duration_h":30},{},{"budget_pln":1500},{}))
            check.assert_not_called()

    def test_rendered_price_with_cents_or_currency_prefix(self):
        for label in ("From 1,299.50 PLN.", "From PLN 1,299.50."):
            row=browser.parse_card_label(label+" 1 stop flight with LOT. Leaves Warsaw at 4 PM and arrives at Bangkok at 11 AM. Total duration 13 hr.")
            self.assertEqual(row["price_pln"],1300)
