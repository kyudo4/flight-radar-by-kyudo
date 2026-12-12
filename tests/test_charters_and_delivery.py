import json
import sys
import unittest
from datetime import date, datetime, timezone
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
             timetable_pending=False, include_scheduled=True):
    # Minimal replica of the reference-table encoding used in the public HTML.
    vals = []
    def put(x):
        i = len(vals); vals.append(x); return i
    def obj(**fields): return put({k:put(v) for k,v in fields.items()})
    people = people if people is not None else [rainbow.ADULT]
    obj(skad=[], oneWay=one_way, wiek=[put(p) for p in people])
    start = obj(Iata="WAW", Godzina="18:00")
    end = obj(Iata=direction, Godzina="10:05")
    leg = put({"Wylot":start, "Przylot":end, "CzasLotu":put("10:5"), "Cena":put(price),
               "CenaRazem":put(total), "Pakiety":put([put("ticket")]), "NazwaPrzewoznika":put("LOT"),
               "KodPrzewoznikaIata":put("LO"), "NumerLotu":put("LO6515")})
    tickets = [leg] if include_scheduled else []
    if timetable_pending:
        tickets.append(put({**vals[leg], "CzasLotu":put(None), "NumerLotu":put(""),
                            "Wylot":obj(Iata="WAW", Godzina=""), "Przylot":obj(Iata=direction, Godzina="")}))
    group = obj(Data="2027-01-30", Cena=min_price, Bilety=tickets)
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
             patch.object(rainbow,"departures",return_value=[]), patch.object(charter.time,"sleep"), \
             patch.object(radar,"api") as api, patch.object(radar,"fetch_all_rows") as users, \
             patch.object(gflights,"fetch_gf") as gf:
            charter.run(catalog_only=True)
            users.assert_not_called(); gf.assert_not_called()
            self.assertEqual([c.args[1] for c in api.call_args_list],["charter_catalog"])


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
