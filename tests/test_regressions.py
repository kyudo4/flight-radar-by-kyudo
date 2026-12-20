import json
import os
import sys
import unittest
import urllib.error
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import ANY, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scanner"))

import friends_scanner as scanner
import gflights
import google_browser
import google_parser
import rss
import telegram_feedback
import telegram_io
import telegram_delivery


class FlightRadarRegressionTests(unittest.TestCase):
    def test_full_monitor_is_materialized_per_route_and_date(self):
        monitor = {
            "id": "monitor-1",
            "filters": {
                "origins": ["POZ", "WAW"],
                "destinations": ["BKK", "SIN"],
                "from": "2026-09-01",
                "to": "2026-09-14",
                "cabin": "BUSINESS",
            },
        }
        items = scanner.monitor_combinations(monitor, as_of_date=date(2026, 8, 1))
        self.assertEqual(len(items), 56)
        self.assertEqual(len({(x["origin"], x["destination"], x["travel_date"]) for x in items}), 56)

    def test_edited_thailand_monitor_materializes_all_126_queries(self):
        monitor = {"id": "monitor-thailand", "filters": {
            "origins": ["WAW", "POZ", "GDN"],
            "destinations": ["BKK", "HKT", "DMK"],
            "from": "2026-10-20", "to": "2026-11-02",
            "cabins": ["ECONOMY"],
        }}
        items = scanner.monitor_combinations(monitor, as_of_date=date(2026, 10, 20))
        self.assertEqual(len(items), 126)

    def test_monitor_queue_shrinks_as_departure_dates_pass(self):
        monitor = {"id": "monitor-thailand", "filters": {
            "origins": ["WAW", "POZ", "GDN"],
            "destinations": ["BKK", "HKT", "DMK"],
            "from": "2026-10-20", "to": "2026-11-02",
            "cabins": ["ECONOMY"],
        }}
        for today, expected in ((date(2026, 10, 20), 126),
                                (date(2026, 10, 21), 117),
                                (date(2026, 10, 22), 108),
                                (date(2026, 11, 2), 9),
                                (date(2026, 11, 3), 0)):
            with self.subTest(today=today):
                items = scanner.monitor_combinations(monitor, as_of_date=today)
                self.assertEqual(len(items), expected)
                self.assertTrue(all(item["travel_date"] >= today.isoformat() for item in items))

    def test_monitor_date_windows_are_limited_to_fourteen_days(self):
        scanner_source = (ROOT / "scanner" / "friends_scanner.py").read_text()
        app = (ROOT / "site" / "app.js").read_text()
        schema = (ROOT / "supabase" / "schema.sql").read_text()
        migration = (ROOT / "supabase" / "migrations" / "20260804000300_max_monitor_date_window.sql").read_text()
        legacy_migration = (ROOT / "supabase" / "migrations" / "20260804000400_clamp_legacy_date_windows.sql").read_text()
        self.assertIn("MAX_MONITOR_DATE_WINDOW_DAYS = 14", scanner_source)
        self.assertIn("MAX_MONITOR_DATE_WINDOW_DAYS = 14", app)
        self.assertIn("validate_monitor_date_windows", schema)
        self.assertIn("maksymalnie 14 dni", schema)
        self.assertIn("validate_monitor_date_windows", migration)
        self.assertIn("to_date - from_date > 13", migration)
        self.assertIn("return_to_date - return_from_date > 13", migration)
        self.assertIn("update public.monitors", legacy_migration)
        self.assertIn("from_date + 13", legacy_migration)
        monitor = {"id": "monitor-too-wide", "filters": {
            "origins": ["POZ"], "destinations": ["BKK"],
            "from": "2026-09-01", "to": "2026-09-15", "cabin": "ECONOMY",
        }}
        self.assertEqual(scanner.monitor_combinations(monitor, as_of_date=date(2026, 8, 1)), [])

    def test_monitor_cap_keeps_full_date_windows_and_counts_only_valid_pairs(self):
        f = {"origins":["WAW"], "destinations":["FDF"], "trip_type":"round_trip",
             "from":"2027-03-01", "to":"2027-03-14", "return_from":"2027-04-01",
             "return_to":"2027-04-14", "cabins":["ECONOMY"]}
        for changes, count in [
            ({}, 196),
            ({"to":"2027-03-10", "return_to":"2027-04-10", "cabins":["FIRST","ECONOMY"]}, 200),
            ({"to":"2027-03-07", "return_from":"2027-03-06", "return_to":"2027-03-15",
              "cabins":["FIRST","ECONOMY","BUSINESS"]}, 201),
            ({"origins":["WAW","KTW","ORY","CDG"], "cabins":["FIRST","ECONOMY","BUSINESS"]}, 2352),
            ({"trip_type":"one_way", "origins":["WAW","KTW","ORY","CDG"],
              "cabins":["FIRST","ECONOMY","BUSINESS"]}, 168),
        ]:
            with self.subTest(count=count):
                monitor = {"id":"test", "filters":{**f, **changes}}
                self.assertEqual(scanner.monitor_combination_count(monitor["filters"]), count)
                items = scanner.monitor_combinations(monitor, as_of_date=date(2027, 2, 1))
                self.assertEqual(len(items), count if count <= 200 else 0)

    def test_monitor_materializes_each_selected_cabin(self):
        monitor = {
            "id": "monitor-multi-cabin",
            "filters": {
                "origins": ["POZ"], "destinations": ["BKK"],
                "from": "2026-09-01", "to": "2026-09-01",
                "cabins": ["BUSINESS", "FIRST"],
            },
        }
        items = scanner.monitor_combinations(monitor, as_of_date=date(2026, 8, 1))
        self.assertEqual({item["cabin"] for item in items}, {"business", "first"})
        self.assertEqual(len(items), 2)

    def test_round_trip_monitor_materializes_only_returns_after_departure(self):
        monitor = {
            "id": "monitor-round-trip",
            "filters": {
                "origins": ["POZ"], "destinations": ["BKK"],
                "from": "2026-09-01", "to": "2026-09-02",
                "return_from": "2026-09-03", "return_to": "2026-09-04",
                "trip_type": "round_trip", "cabins": ["BUSINESS"],
            },
        }
        items = scanner.monitor_combinations(monitor, as_of_date=date(2026, 8, 1))
        self.assertEqual(len(items), 4)
        self.assertTrue(all(item["trip_type"] == "round_trip" for item in items))
        self.assertEqual({item["return_date"] for item in items}, {"2026-09-03", "2026-09-04"})

    def test_round_trip_google_filter_has_two_legs(self):
        fake_filter = type("FakeFilter", (), {"as_b64": lambda self: b"round-trip-filter"})()
        with patch.object(gflights, "create_filter", return_value=fake_filter) as create:
            url = gflights.build_url("POZ", "BKK", "2026-09-01", return_date="2026-09-14")
        self.assertIn("round-trip-filter", url)
        kwargs = create.call_args.kwargs
        self.assertEqual(kwargs["trip"], "round-trip")
        self.assertEqual(len(kwargs["flight_data"]), 2)
        self.assertEqual(kwargs["flight_data"][1].date, "2026-09-14")

    def test_google_parser_reads_current_server_payload_instead_of_empty_html(self):
        segment = [None, None, "Qatar", "POZ", "Poznań Airport", "Bangkok", "BKK", None,
                   [6], None, [8, 30], 150, [], 1, "", [], 3, "A350", None, 0,
                   [2026, 9, 1], [2026, 9, 1]]
        payload = [None, None, None, [[[["business", ["Qatar Airways"], [segment]], [[0, 4500]]]]]]
        html = '<script class="ds:1">AF_initDataCallback({data:' + json.dumps(payload) + ',x:1})</script>'
        flights = google_parser.parse(html)
        self.assertEqual(len(flights), 1)
        self.assertEqual(flights[0]["price_pln"], 4500)
        self.assertEqual(flights[0]["stops"], 0)
        self.assertEqual(flights[0]["airline_name"], "Qatar Airways")

    def test_google_parser_finds_groups_after_payload_path_moves(self):
        segment = [None, None, "Qatar", "POZ", "Poznań Airport", "Bangkok", "BKK", None,
                   [6], None, [8, 30], 150, [], 1, "", [], 3, "A350", None, 0,
                   [2026, 9, 1], [2026, 9, 1]]
        groups = [[["business", ["Qatar Airways"], [segment]], [[0, 4500]]]]
        payload = [None, None, None, None, None, None, None, [groups]]
        html = '<script class="ds:1">AF_initDataCallback({data:' + json.dumps(payload) + ',x:1})</script>'
        flights = google_parser.parse(html)
        self.assertEqual(flights[0]["price_pln"], 4500)

    def test_google_parser_does_not_treat_empty_legacy_slot_as_final(self):
        segment = [None, None, "Qatar", "POZ", "Poznań Airport", "Bangkok", "BKK", None,
                   [6], None, [8, 30], 150, [], 1, "", [], 3, "A350", None, 0,
                   [2026, 9, 1], [2026, 9, 1]]
        groups = [[["business", ["Qatar Airways"], [segment]], [[0, 4500]]]]
        payload = [None, None, None, [], None, [groups]]
        html = '<script class="ds:1 rollout-a">AF_initDataCallback({data:' + json.dumps(payload) + ',x:1})</script>'
        flights = google_parser.parse(html)
        self.assertEqual(flights[0]["price_pln"], 4500)
        self.assertEqual(flights[0]["airline_name"], "Qatar Airways")

    def test_google_parser_does_not_report_no_flights_from_ambiguous_empty_slot(self):
        payload = [None, None, None, []]
        html = '<script class="ds:1">AF_initDataCallback({data:' + json.dumps(payload) + ',x:1})</script>'
        with self.assertRaises(google_parser.GoogleParseError) as context:
            google_parser.parse(html)
        self.assertNotIsInstance(context.exception, google_parser.GoogleNoFlights)
        self.assertIn("Nieprawidłowa struktura", str(context.exception))

    def test_google_parser_merges_separate_top_and_other_flight_groups(self):
        def row(airline, price, departure_hour):
            segment = [None, None, airline, "WAW", "Warsaw", "Manila", "MNL", None,
                       [departure_hour], None, [departure_hour + 17], 150, [], 1, "", [], 3,
                       "A350", None, 0, [2026, 10, 22], [2026, 10, 23]]
            return [["economy", [airline], [segment]], [[0, price]]]

        top_flights = [row("Etihad", 1450, 1)]
        other_flights = [row("Qatar Airways", 1650, 2)]
        payload = [None, None, None, [top_flights], None, [None, [other_flights]]]
        html = '<script class="ds:1">AF_initDataCallback({data:' + json.dumps(payload) + ',x:1})</script>'

        flights = google_parser.parse(html)

        self.assertEqual({flight["price_pln"] for flight in flights}, {1450, 1650})
        self.assertEqual({flight["airline_name"] for flight in flights}, {"Etihad", "Qatar Airways"})

    def test_google_parser_rejects_partial_card_set_instead_of_silent_loss(self):
        segment = [None, None, "Etihad", "WAW", "Warsaw", "Manila", "MNL", None,
                   [1], None, [18], 150, [], 1, "", [], 3, "A350", None, 0,
                   [2026, 10, 22], [2026, 10, 23]]
        valid = [["economy", ["Etihad"], [segment]], [[0, 1450]]]
        unreadable = [["economy", ["Qatar Airways"], []], [[0, 1650]]]
        payload = [None, None, None, [[valid, unreadable]]]
        html = '<script class="ds:1">AF_initDataCallback({data:' + json.dumps(payload) + ',x:1})</script>'

        with self.assertRaises(google_parser.GoogleParseError) as context:
            google_parser.parse(html)

        self.assertIn("niepełny zestaw ofert", str(context.exception))

    def test_unavailable_price_does_not_discard_priced_google_offers(self):
        segment = [None, None, "Etihad", "WAW", "Warsaw", "Manila", "MNL", None,
                   [1], None, [18], 150, [], 1, "", [], 3, "A350", None, 0,
                   [2027, 1, 5], [2027, 1, 6]]
        rows = [[["economy", ["Etihad"], [segment]], [[0, price]]]
                for price in (1450, None)]
        html = '<script class="ds:1">AF_initDataCallback({data:' + json.dumps([None, None, None, [rows]]) + ',x:1})</script>'
        self.assertEqual([flight["price_pln"] for flight in google_parser.parse(html)], [1450])
        expanded_callback = html.replace(",x:1}", ',sideChannel:{answer:[1,2]},x:1,extra:"rollout"}')
        self.assertEqual([flight["price_pln"] for flight in google_parser.parse(expanded_callback)], [1450])

    def test_one_way_rendered_results_keep_all_fares_without_reloads(self):
        cards = [{"airline_name": "Airline", "price_pln": price, "duration_h": 12,
                  "stops": 1, "_label": str(price)} for price in range(1400, 1410)]
        with patch.object(google_browser, "_page", return_value=object()), \
             patch.object(google_browser, "_load_cards", return_value=cards) as load:
            flights = google_browser.fetch_rendered("https://www.google.com/travel/flights")
        load.assert_called_once()
        self.assertEqual([flight["price_pln"] for flight in flights], list(range(1400, 1410)))
        self.assertTrue(all(not flight["purchase_link_verified"] for flight in flights))

    def test_google_parser_treats_null_hour_as_midnight(self):
        segment = [None, None, "Philippine Airlines", "BKK", "Bangkok", "Manila", "MNL", None,
                   [19, 30], None, [None, 5], 150, [], 1, "", [], 3, "A321", None, 0,
                   [2026, 10, 23], [2026, 10, 24]]
        payload = [None, None, None, [[[["economy", ["Philippine Airlines"], [segment]], [[0, 1450]]]]]]
        html = '<script class="ds:1">AF_initDataCallback({data:' + json.dumps(payload) + ',x:1})</script>'

        flight = google_parser.parse(html)[0]

        self.assertEqual(flight["departure"], "19:30 – 00:05")
        self.assertAlmostEqual(flight["duration_h"], 4 + 35 / 60, places=1)

    def test_rendered_google_card_parser_uses_accessible_flight_data(self):
        label = (
            "From 6,653 Polish zlotys round trip total. 2 stops flight with KLM and Air France. "
            "Operated by KLM Cityhopper. Leaves Gdansk Lech Walesa Airport at 6:05 AM on "
            "Wednesday, October 21 and arrives at Kansai International Airport at 9:40 AM on "
            "Thursday, October 22. Total duration 20 hr 35 min. Layover details. Select flight"
        )
        card = google_browser.parse_card_label(label)
        self.assertEqual(card["price_pln"], 6653)
        self.assertEqual(card["stops"], 2)
        self.assertAlmostEqual(card["duration_h"], 20 + 35 / 60, places=2)
        self.assertEqual(card["airline_name"], "KLM and Air France")
        self.assertIn("6:05 AM", card["departure"])

    def test_rendered_google_card_parser_accepts_changed_units_and_currency(self):
        label = (
            "From 4 950 PLN round trip total. 1 stop flight on Qatar Airways. "
            "Leaves Warsaw Airport at 10:00 AM and arrives at Bangkok Airport at "
            "8:00 AM. Total duration 14 hours 5 minutes."
        )
        card = google_browser.parse_card_label(label)
        self.assertEqual(card["price_pln"], 4950)
        self.assertEqual(card["stops"], 1)
        self.assertAlmostEqual(card["duration_h"], 14 + 5 / 60, places=2)

    def test_rendered_fallback_accepts_aria_label_cards_without_select_link(self):
        label = (
            "From 4,500 PLN. 1 stop flight with Qatar Airways. "
            "Leaves Warsaw Airport at 10:00 AM and arrives at Bangkok Airport at "
            "8:00 AM. Total duration 14 hours."
        )

        class EmptyLinks:
            def count(self): return 0

        class AccessibleCards:
            def count(self): return 1
            def nth(self, _): return self
            def get_attribute(self, _): return label

        class FakePage:
            def goto(self, *args, **kwargs): pass
            def get_by_role(self, role, **kwargs):
                if role == "heading":
                    return type("Heading", (), {"wait_for": lambda self, timeout=None: None})()
                return EmptyLinks()
            def locator(self, selector):
                return AccessibleCards() if "Total duration" in selector else EmptyLinks()
            def wait_for_timeout(self, _): pass

        cards = google_browser._load_cards(FakePage(), "https://google.test")
        self.assertEqual(cards[0]["price_pln"], 4500)
        self.assertEqual(cards[0]["airline_name"], "Qatar Airways")

    def test_rendered_fallback_retries_a_transient_empty_page(self):
        class FakeFirst:
            def __init__(self, parent): self.parent = parent
            def wait_for(self, timeout=None):
                self.parent.waits += 1
                if self.parent.waits == 1:
                    raise TimeoutError("temporary empty render")

        class FakeLinks:
            def __init__(self): self.waits = 0; self.first = FakeFirst(self)
            def count(self): return 1
            def nth(self, _): return self
            def get_attribute(self, _):
                return ("From 4,500 Polish zlotys. 1 stop flight with Qatar Airways. "
                        "Leaves Poznan Airport at 10:00 AM and arrives at Bangkok Airport at "
                        "8:00 AM. Total duration 14 hr. Select flight")

        class FakePage:
            def __init__(self): self.links = FakeLinks(); self.gotos = 0
            def goto(self, *args, **kwargs): self.gotos += 1
            def get_by_role(self, role, **kwargs):
                if role == "heading":
                    return type("Heading", (), {"wait_for": lambda self, timeout=None: None})()
                return self.links
            def locator(self, _):
                return type("Body", (), {"inner_text": lambda self, timeout=None: "Loading results"})()
            def wait_for_timeout(self, _): pass

        page = FakePage()
        cards = google_browser._load_cards(page, "https://google.test")
        self.assertEqual(page.gotos, 2)
        self.assertEqual(cards[0]["price_pln"], 4500)

    def test_rendered_fallback_waits_for_cards_after_heading(self):
        label = (
            "From 2,894 Polish zlotys. 2 stops flight with Qatar Airways. "
            "Leaves Gdansk Airport at 10:00 AM and arrives at Osaka Airport at "
            "4:00 PM. Total duration 22 hr 10 min. Select flight"
        )

        class DelayedCards:
            def __init__(self): self.polls = 0; self.first = self
            def count(self): return 1 if self.polls >= 2 else 0
            def nth(self, _): return self
            def get_attribute(self, _): return label
            def wait_for(self, timeout=None): return None

        class FakePage:
            def __init__(self): self.cards = DelayedCards()
            def goto(self, *args, **kwargs): pass
            def get_by_role(self, role, **kwargs):
                if role == "heading":
                    return type("Heading", (), {"wait_for": lambda self, timeout=None: None})()
                return self.cards
            def locator(self, selector):
                if selector == "body":
                    return type("Body", (), {"inner_text": lambda self, timeout=None: "Search results"})()
                return self.cards
            def wait_for_timeout(self, _): self.cards.polls += 1

        cards = google_browser._load_cards(FakePage(), "https://google.test")
        self.assertEqual(cards[0]["price_pln"], 2894)

    def test_rendered_fallback_dismisses_google_consent_wall(self):
        label = (
            "From 3,026 Polish zlotys. 2 stops flight with Scandinavian Airlines and Qatar Airways. "
            "Leaves Gdansk Airport at 10:15 AM and arrives at Osaka Airport at 4:25 PM. "
            "Total duration 22 hr 10 min. Select flight"
        )

        class Locator:
            def __init__(self, page, kind): self.page = page; self.kind = kind; self.first = self
            def count(self):
                if self.kind == "reject": return 1 if self.page.consent else 0
                if self.kind == "cards": return 0 if self.page.consent else 1
                return 1
            def click(self, timeout=None): self.page.consent = False
            def wait_for(self, timeout=None): return None
            def get_attribute(self, _): return label if self.kind == "cards" else ""
            def nth(self, _): return self
            def inner_text(self, timeout=None):
                return "Before you continue to Google" if self.page.consent else "Search results"

        class ConsentPage:
            def __init__(self): self.consent = True
            def goto(self, *args, **kwargs): pass
            def get_by_role(self, role, **kwargs):
                if role == "button" and kwargs.get("name") == "Reject all": return Locator(self, "reject")
                if role == "heading": return Locator(self, "heading")
                return Locator(self, "cards")
            def locator(self, selector):
                if selector == "body": return Locator(self, "body")
                return Locator(self, "cards")
            def wait_for_load_state(self, *args, **kwargs): pass
            def wait_for_timeout(self, _): pass

        page = ConsentPage()
        cards = google_browser._load_cards(page, "https://google.test")
        self.assertFalse(page.consent)
        self.assertEqual(cards[0]["price_pln"], 3026)

    def test_round_trip_picker_forces_click_on_accessible_card(self):
        class Candidate:
            def __init__(self): self.first = self; self.force = None
            def count(self): return 1
            def click(self, timeout=None, force=False): self.force = force

        class Page:
            def __init__(self): self.candidate = Candidate()
            def get_by_role(self, role, **kwargs): return self.candidate
            def locator(self, selector): return self.candidate

        page = Page()
        self.assertTrue(google_browser._click_card(page, "complete flight label"))
        self.assertTrue(page.candidate.force)

    def test_round_trip_selected_itinerary_does_not_fall_back_to_return_list(self):
        class Page:
            url = "https://www.google.com/travel/flights/booking?selected=1"
            def wait_for_timeout(self, _): pass
            def locator(self, _):
                return type("Empty", (), {"count": lambda self: 0})()

        self.assertEqual(
            google_browser._selected_itinerary_link(
                Page(), "https://www.google.com/travel/flights/search?return=1"
            ),
            "https://www.google.com/travel/flights/booking?selected=1",
        )

    def test_round_trip_picker_rejects_a_changed_search_url_as_purchase_link(self):
        class Page:
            url = "https://www.google.com/travel/flights/search?return=changed"
            def wait_for_timeout(self, _): pass
            def locator(self, selector):
                return type("Empty", (), {"count": lambda self: 0})()

        self.assertEqual(
            google_browser._selected_itinerary_link(
                Page(), "https://www.google.com/travel/flights/search?return=1"
            ),
            "",
        )

    def test_total_google_read_failure_is_reported_as_source_unavailable(self):
        source = (ROOT / "scanner" / "friends_scanner.py").read_text()
        self.assertIn("successful_google_tasks = 0", source)
        self.assertIn("failed_google_tasks = 0", source)
        self.assertIn("successful_google_tasks == 0", source)
        self.assertIn('"unavailable" if source_unavailable', source)

    def test_source_error_with_some_successes_is_partial_not_fatal(self):
        source = (ROOT / "scanner" / "friends_scanner.py").read_text()
        self.assertIn('"partial" if task_errors or source_degraded', source)
        self.assertIn("if source_unavailable:", source)

    def test_explicit_no_flights_is_not_a_source_failure(self):
        class NoFlightPage:
            def goto(self, *args, **kwargs): pass
            def get_by_role(self, role, **kwargs):
                if role == "heading":
                    return type("Heading", (), {"wait_for": lambda self, timeout=None: None})()
                return type("Empty", (), {"count": lambda self: 0})()
            def locator(self, selector):
                if selector == "body":
                    return type("Body", (), {"inner_text": lambda self, timeout=None: "No flights found"})()
                return type("Empty", (), {"count": lambda self: 0})()
            def wait_for_timeout(self, _): pass

        with patch.object(gflights.google_browser, "_page", return_value=NoFlightPage()):
            with self.assertRaises(google_browser.BrowserNoFlightsError):
                google_browser._load_cards(NoFlightPage(), "https://google.test")

    def test_google_clean_empty_state_is_not_a_source_failure(self):
        class EmptyResultPage:
            def goto(self, *args, **kwargs): pass
            def get_by_role(self, role, **kwargs):
                if role == "heading":
                    return type("Heading", (), {"wait_for": lambda self, timeout=None: None})()
                return type("Empty", (), {"count": lambda self: 0})()
            def locator(self, selector):
                if selector == "body":
                    return type("Body", (), {
                        "inner_text": lambda self, timeout=None:
                        "Search results No results returned"
                    })()
                return type("Empty", (), {"count": lambda self: 0})()
            def wait_for_timeout(self, _): pass

        with self.assertRaises(google_browser.BrowserNoFlightsError):
            google_browser._load_cards(EmptyResultPage(), "https://google.test")

    def test_google_error_shell_is_retried_instead_of_marked_as_no_flights(self):
        class ErrorShellPage:
            def goto(self, *args, **kwargs): pass
            def get_by_role(self, role, **kwargs):
                if role == "heading":
                    return type("Heading", (), {"wait_for": lambda self, timeout=None: None})()
                return type("Empty", (), {"count": lambda self: 0})()
            def locator(self, selector):
                if selector == "body":
                    return type("Body", (), {
                        "inner_text": lambda self, timeout=None:
                            "Search results No results returned. Oops, something went wrong. Reload"
                    })()
                return type("Empty", (), {"count": lambda self: 0})()
            def wait_for_timeout(self, _): pass

        with patch.object(google_browser, "_wait_for_cards", side_effect=google_browser.BrowserTransientEmptyError("Oops")) as wait:
            with self.assertRaises(google_browser.BrowserParseError):
                google_browser._load_cards(ErrorShellPage(), "https://google.test")
        self.assertEqual(wait.call_count, 3)

    def test_browser_capacity_is_not_misreported_as_a_parse_error(self):
        class Page:
            def goto(self, *args, **kwargs): pass

        with patch.object(google_browser, "_consume_query_slot",
                          side_effect=google_browser.BrowserCapacityError("limit 400")):
            with self.assertRaises(google_browser.BrowserCapacityError):
                google_browser._load_cards(Page(), "https://google.test")

    def test_rendered_browser_honors_full_queue_budget_of_800(self):
        with patch.dict(os.environ, {"GOOGLE_BROWSER_QUERY_LIMIT": "800"}):
            with patch.object(google_browser, "_QUERY_COUNT", 500):
                google_browser._consume_query_slot()
                self.assertEqual(google_browser._QUERY_COUNT, 501)
            with patch.object(google_browser, "_QUERY_COUNT", 799):
                google_browser._consume_query_slot()
                self.assertEqual(google_browser._QUERY_COUNT, 800)
                with self.assertRaises(google_browser.BrowserCapacityError):
                    google_browser._consume_query_slot()

    def test_round_trip_outbound_repeated_as_return_is_not_verified_or_empty(self):
        outbound = [{
            "airline_name": "Air France", "price_pln": 4500,
            "duration_h": 13.0, "stops": 1, "departure": "10:00 → 20:00",
            "_label": "outbound",
        }]
        class Page:
            url = "https://google.test/return"

            def get_by_role(self, role, **kwargs):
                return type("Heading", (), {"wait_for": lambda self, timeout=None: None})()

        with patch.object(google_browser, "_page", return_value=Page()), \
             patch.object(google_browser, "_load_cards", side_effect=[outbound, outbound]), \
             patch.object(google_browser, "_click_card", return_value=True):
            with self.assertRaises(google_browser.BrowserParseError):
                google_browser.fetch_rendered("https://google.test", return_date="2027-03-12")

    def test_round_trip_picker_accepts_return_cards_when_heading_copy_changes(self):
        outbound = [{"airline_name": "Air France", "price_pln": 4500,
                     "duration_h": 13.0, "stops": 1, "departure": "10:00 → 20:00",
                     "_label": "Leaves Warsaw at 10AM and arrives at Paris at 8PM"}]
        inbound = [{"airline_name": "Air France", "price_pln": 4500,
                    "duration_h": 14.0, "stops": 1, "departure": "09:00 → 19:00",
                    "_label": "Leaves Paris at 9AM and arrives at Warsaw at 7PM"}]

        class ChangedHeadingPage:
            url = "https://google.test/return"

            def get_by_role(self, role, **kwargs):
                class Locator:
                    def wait_for(self, timeout=None): raise RuntimeError("changed heading")
                    def count(self): return 0
                return Locator()

        with patch.object(google_browser, "_page", return_value=ChangedHeadingPage()), \
             patch.object(google_browser, "_load_cards", side_effect=[outbound, inbound]) as load, \
             patch.object(google_browser, "_click_card", return_value=True):
            result = google_browser.fetch_rendered("https://google.test", return_date="2027-03-12")
        self.assertTrue(result[0]["round_trip_verified"])
        self.assertFalse(result[0]["purchase_link_verified"])
        self.assertEqual(load.call_count, 2)

    def test_no_flights_fallback_is_returned_as_an_empty_result(self):
        with patch.object(gflights, "_fetch_server", side_effect=gflights.SourceParseError("payload moved")), \
             patch.object(gflights.google_browser, "fetch_rendered", side_effect=google_browser.BrowserNoFlightsError("empty")):
            level, flights = gflights.fetch_gf("GDN", "KIX", "2026-10-29")
        self.assertIsNone(level)
        self.assertEqual(flights, [])

    def test_google_uses_rendered_fallback_when_server_payload_moves(self):
        rendered = [{
            "airline_name": "Qatar Airways", "price_pln": 4300,
            "duration_h": 14.5, "stops": 1, "departure": "10:00 → 08:30",
            "round_trip_verified": True, "outbound_duration_h": 14.5,
            "outbound_stops": 1, "return_duration_h": None,
            "return_stops": None, "return_departure": "", "link": "https://google.test",
        }]
        with patch.object(gflights, "_fetch_server", side_effect=gflights.SourceParseError("old payload")), \
             patch.object(gflights.google_browser, "fetch_rendered", return_value=rendered) as fallback:
            _, flights = gflights.fetch_gf("POZ", "BKK", "2026-09-02")
        self.assertEqual(flights[0]["airline"], "QR")
        self.assertEqual(flights[0]["price_pln"], 4300)
        fallback.assert_called_once()

    def test_google_parser_only_verifies_round_trip_when_return_leg_is_present(self):
        outbound = [None, None, "Qatar", "POZ", "Poznań Airport", "Bangkok", "BKK", None,
                    [6], None, [8, 30], 150, [], 1, "", [], 3, "A350", None, 0,
                    [2026, 9, 1], [2026, 9, 1]]
        inbound = list(outbound)
        inbound[3], inbound[6] = "BKK", "POZ"
        inbound[8], inbound[10] = [10], [18, 30]
        inbound[20], inbound[21] = [2026, 9, 14], [2026, 9, 14]
        payload = [None, None, None, [[[["business", ["Qatar Airways"], [outbound, inbound]], [[0, 4500]]]]]]
        html = '<script class="ds:1">AF_initDataCallback({data:' + json.dumps(payload) + ',x:1})</script>'
        flights = google_parser.parse(html, origin="POZ", destination="BKK", return_date="2026-09-14")
        self.assertTrue(flights[0]["round_trip_verified"])

    def test_round_trip_parser_keeps_each_leg_duration_and_stops_separately(self):
        outbound = [None, None, "Qatar", "WAW", "Warsaw", "NRT", "NRT", None,
                    [6], None, [8, 30], 150, [], 1, "", [], 3, "A350", None, 0,
                    [2026, 9, 1], [2026, 9, 1]]
        inbound = list(outbound)
        inbound[3], inbound[6] = "NRT", "WAW"
        inbound[8], inbound[10] = [10], [18, 30]
        inbound[20], inbound[21] = [2026, 9, 14], [2026, 9, 14]
        payload = [None, None, None, [[[['business', ['Qatar Airways'], [outbound, inbound]], [[0, 4500]]]]]]
        html = '<script class="ds:1">AF_initDataCallback({data:' + json.dumps(payload) + ',x:1})</script>'
        flight = google_parser.parse(html, origin="WAW", destination="NRT", return_date="2026-09-14")[0]
        self.assertTrue(flight["round_trip_verified"])
        self.assertEqual(flight["outbound_duration_h"], 2.5)
        self.assertEqual(flight["return_duration_h"], 8.5)
        self.assertEqual(flight["outbound_stops"], 0)
        self.assertEqual(flight["return_stops"], 0)
        self.assertEqual(flight["duration_h"], 8.5)

    def test_round_trip_parser_splits_connecting_flights_at_return_origin(self):
        def segment(origin, destination, travel_day, departure_hour, arrival_hour):
            value = [None] * 22
            value[2], value[3], value[6] = "Qatar", origin, destination
            value[8], value[10] = [departure_hour], [arrival_hour]
            value[17], value[20], value[21] = "A350", travel_day, travel_day
            return value

        segments = [
            segment("WAW", "DOH", [2026, 9, 1], 8, 14),
            segment("DOH", "NRT", [2026, 9, 1], 16, 23),
            segment("NRT", "DOH", [2026, 9, 14], 10, 16),
            segment("DOH", "WAW", [2026, 9, 14], 18, 23),
        ]
        payload = [None, None, None, [[[['business', ['Qatar Airways'], segments], [[0, 4500]]]]]]
        html = '<script class="ds:1">AF_initDataCallback({data:' + json.dumps(payload) + ',x:1})</script>'
        flight = google_parser.parse(html, origin="WAW", destination="NRT", return_date="2026-09-14")[0]
        flight["purchase_link_verified"] = True
        self.assertTrue(flight["round_trip_verified"])
        self.assertEqual(flight["outbound_duration_h"], 15)
        self.assertEqual(flight["return_duration_h"], 13)
        self.assertEqual(flight["outbound_stops"], 1)
        self.assertEqual(flight["return_stops"], 1)
        self.assertTrue(scanner.quality(flight, {
            "trip_type": "round_trip", "max_duration_h": 22, "max_stops": 1,
        }))

    def test_round_trip_quality_applies_time_and_stops_to_both_legs(self):
        flight = {
            "round_trip_verified": True,
            "purchase_link_verified": True,
            "outbound_duration_h": 21.5, "return_duration_h": 22,
            "outbound_stops": 1, "return_stops": 1,
        }
        filters = {"trip_type": "round_trip", "max_duration_h": 22, "max_stops": 1}
        self.assertTrue(scanner.quality(flight, filters))
        flight["return_duration_h"] = 22.1
        self.assertFalse(scanner.quality(flight, filters))
        flight["return_duration_h"] = 22
        flight["return_stops"] = 2
        self.assertFalse(scanner.quality(flight, filters))

    def test_round_trip_quality_requires_the_return_leg_but_not_purchase_link(self):
        flight = {
            "round_trip_verified": True,
            "outbound_duration_h": 12, "return_duration_h": 12,
            "outbound_stops": 1, "return_stops": 1,
        }
        self.assertTrue(scanner.quality(flight, {
            "trip_type": "round_trip", "max_duration_h": 22, "max_stops": 1,
        }))

    def test_incomplete_round_trip_can_reach_the_verification_pass(self):
        flight = {
            "round_trip_verified": False, "purchase_link_verified": False,
            "outbound_duration_h": 14, "return_duration_h": None,
            "outbound_stops": 1, "return_stops": None,
        }
        self.assertTrue(scanner.quality(flight, {
            "trip_type": "round_trip", "max_duration_h": 22, "max_stops": 1,
        }, allow_unverified=True))

    def test_round_trip_combination_count_ignores_invalid_return_pairs(self):
        filters = {
            "origins": ["WAW"], "destinations": ["NRT"],
            "from": "2026-09-01", "to": "2026-09-02",
            "return_from": "2026-09-02", "return_to": "2026-09-03",
            "trip_type": "round_trip", "cabins": ["BUSINESS"],
        }
        self.assertEqual(scanner.valid_round_trip_pair_count(filters), 3)
        self.assertEqual(scanner.monitor_combination_count(filters), 3)

    def test_round_trip_validator_can_run_from_authenticated_monitor_trigger(self):
        schema = (ROOT / "supabase" / "schema.sql").read_text()
        migration = (ROOT / "supabase" / "migrations" / "20260806000200_allow_round_trip_validator_trigger.sql").read_text()
        self.assertIn("grant execute on function public.valid_round_trip_pair_count(date, date, date, date) to authenticated", schema)
        self.assertIn("grant execute on function public.valid_round_trip_pair_count(date, date, date, date) to authenticated", migration)

    def test_round_trip_queue_has_a_safe_combination_cap(self):
        monitor = {"id": "large-round-trip", "filters": {
            "origins": ["GDN", "WAW", "POZ", "VIE", "MXP"],
            "destinations": ["BKK", "SIN", "KUL", "HKG", "NRT"],
            "from": "2026-09-01", "to": "2026-10-02",
            "return_from": "2026-10-03", "return_to": "2026-11-03",
            "trip_type": "round_trip", "cabins": ["BUSINESS", "FIRST", "ECONOMY", "PREMIUM_ECONOMY"],
        }}
        self.assertEqual(scanner.monitor_combination_count(monitor["filters"]), 0)
        self.assertEqual(scanner.monitor_combinations(monitor, as_of_date=date(2026, 8, 1)), [])

    def test_past_departures_are_not_materialized(self):
        past = (date.today() - timedelta(days=2)).isoformat()
        past_end = (date.today() - timedelta(days=1)).isoformat()
        monitor = {"id": "past", "filters": {"origins": ["POZ"], "destinations": ["BKK"],
                                                   "from": past, "to": past_end, "cabin": "BUSINESS"}}
        self.assertEqual(scanner.monitor_combinations(monitor), [])

    def test_round_trip_requires_at_least_one_valid_departure_return_pair(self):
        start = (date.today() + timedelta(days=10)).isoformat()
        end = (date.today() + timedelta(days=11)).isoformat()
        monitor = {"id": "invalid-pair", "filters": {"origins": ["POZ"], "destinations": ["BKK"],
            "from": start, "to": end, "return_from": (date.today() + timedelta(days=1)).isoformat(),
            "return_to": (date.today() + timedelta(days=2)).isoformat(), "trip_type": "round_trip", "cabin": "BUSINESS"}}
        self.assertEqual(scanner.monitor_combinations(monitor), [])

    def test_query_ramp_needs_two_complete_google_batches(self):
        block = {"status": "blocked", "blocked": True, "standard_limit": 320, "first_limit": 18}
        clean = {"status": "partial", "query_count": 5, "selected_count": 5, "failed_count": 0,
                 "sources": {"recovery_stage": 0, "google": "ok"}}
        small = {"standard": 4, "first": 1, "stage": 0}
        for rows in ([block], [clean,block], [clean], [], [dict(clean, query_count=4),clean],
                     [dict(clean, failed_count=1),clean], [dict(clean, query_count=0, selected_count=0),clean],
                     [dict(clean, status="error"),clean], [dict(clean, blocked=True),clean]):
            with self.subTest(rows=rows), patch.object(scanner, "api", return_value=rows), patch.object(scanner, "FULL_QUEUE_SCAN", True):
                self.assertEqual(scanner.adaptive_query_limits(), small)
        with patch.object(scanner, "api", side_effect=RuntimeError("history unavailable")):
            self.assertEqual(scanner.adaptive_query_limits(), small)
        with patch.object(scanner, "api", return_value=[clean,clean]):
            self.assertEqual(scanner.adaptive_query_limits(), {"standard":8,"first":2,"stage":1})
        next_stage = dict(clean, sources={"recovery_stage":1, "google":"ok"})
        self.assertEqual(scanner.recovery_stage([next_stage, clean]), 1)
        self.assertEqual(scanner.recovery_stage([block, next_stage]), 0)
        for step in range(len(scanner.RECOVERY_LIMITS)):
            good = dict(clean, sources={"recovery_stage":step, "google":"ok"})
            self.assertEqual(scanner.recovery_stage([good,good]), step+1)
            self.assertEqual(scanner.recovery_stage([dict(good, failed_count=1),good]), step)

    def test_monitor_rejects_more_than_five_airports_per_side(self):
        monitor = {
            "id": "monitor-too-wide",
            "filters": {
                "origins": ["GDN", "WAW", "POZ", "VIE", "BUD", "MXP"],
                "destinations": ["BKK"],
                "from": "2026-09-01",
                "to": "2026-09-14",
                "cabin": "BUSINESS",
            },
        }
        self.assertEqual(scanner.monitor_combinations(monitor, as_of_date=date(2026, 8, 1)), [])

    def test_monitor_rejects_unknown_iata_code(self):
        monitor = {
            "id": "monitor-invalid-airport",
            "filters": {
                "origins": ["ZZZ"], "destinations": ["BKK"],
                "from": "2026-09-01", "to": "2026-09-01",
                "cabin": "BUSINESS",
            },
        }
        self.assertNotIn("ZZZ", scanner.VALID_AIRPORT_CODES)
        self.assertEqual(scanner.monitor_combinations(monitor, as_of_date=date(2026, 8, 1)), [])

    def test_paginated_history_reads_every_page(self):
        calls = []

        def fake_api(method, path, body=None, params=None):
            calls.append(params.copy())
            offset = int(params["offset"])
            return [{"id": offset}, {"id": offset + 1}] if offset == 0 else [{"id": offset}]

        with patch.object(scanner, "api", side_effect=fake_api):
            rows = scanner.fetch_all_rows("user_matches", {"select": "id"}, page_size=2)
        self.assertEqual([row["id"] for row in rows], [0, 1, 2])
        self.assertEqual([call["offset"] for call in calls], ["0", "2"])

    def test_manual_scan_forces_existing_monitor_queue_due(self):
        calls = []

        def fake_api(method, path, body=None, params=None):
            calls.append((method, path, body, params))
            return []

        with patch.object(scanner, "api", side_effect=fake_api):
            scanner.force_due_scan_items(
                [{"id": "monitor-a"}, {"id": "monitor-b"}],
                datetime(2026, 9, 1, 12, 0, 0),
            )
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][1], "monitor_scan_items")
        self.assertEqual(calls[1][1], "monitors")
        self.assertEqual(calls[0][2]["next_scan_at"], "2026-09-01T12:00:00Z")

    def test_scan_selection_rotates_between_monitors(self):
        due = []
        for monitor_id in ("a", "b", "c"):
            for day in range(1, 5):
                due.append({"id": f"{monitor_id}-{day}", "monitor_id": monitor_id,
                            "origin": monitor_id.upper(), "destination": "BKK",
                            "travel_date": f"2026-09-{day:02d}", "cabin": "business"})
        selected = scanner.select_scan_items(due, max_standard=3, max_first=0)
        self.assertEqual({item["monitor_id"] for item in selected}, {"a", "b", "c"})
        self.assertEqual(len(selected), 3)

    def test_standard_cabins_are_not_starved_by_business(self):
        due = []
        for day in range(1, 8):
            due.append({"id": f"business-{day}", "monitor_id": "business-user",
                        "origin": "POZ", "destination": "BKK",
                        "travel_date": f"2026-09-{day:02d}", "cabin": "business"})
        due.append({"id": "economy-1", "monitor_id": "economy-user",
                    "origin": "WAW", "destination": "BKK",
                    "travel_date": "2026-09-01", "cabin": "economy"})
        selected = scanner.select_scan_items(due, max_standard=4, max_first=0)
        self.assertEqual(len(selected), 4)
        self.assertIn("economy-user", {item["monitor_id"] for item in selected})
        self.assertEqual(len(scanner.select_scan_items(due, max_standard=1, max_first=0)), 1)

    def test_unscanned_queries_precede_due_refreshes(self):
        base = {"monitor_id": "a", "origin": "WAW", "destination": "BKK", "cabin": "economy"}
        due = [{**base, "id": "refresh", "travel_date": "2026-11-01",
                "last_scanned_at": "2026-10-20T00:00:00Z", "next_scan_at": "2026-10-20T06:00:00Z"},
               {**base, "id": "unscanned", "travel_date": "2026-11-02",
                "last_scanned_at": None, "next_scan_at": "2026-10-22T06:00:00Z"}]
        selected = scanner.select_scan_items(due, max_standard=1, max_first=0)
        self.assertEqual([item["id"] for item in selected], ["unscanned"])

    def test_short_pass_rotates_to_the_monitor_with_older_work(self):
        due = [{"id": monitor_id, "monitor_id": monitor_id, "origin": "WAW", "destination": dest,
                "travel_date": "2026-11-01", "cabin": "economy", "last_scanned_at": scanned}
               for monitor_id, dest, scanned in (
                   ("a", "BKK", "2026-10-22T00:00:00Z"),
                   ("z", "HKT", "2026-10-21T00:00:00Z"))]
        self.assertEqual(scanner.select_scan_items(due, max_standard=1, max_first=0)[0]["id"], "z")
        due[1]["last_scanned_at"] = "2026-10-22T01:00:00Z"
        self.assertEqual(scanner.select_scan_items(due, max_standard=1, max_first=0)[0]["id"], "a")

    def test_first_tasks_are_spread_through_a_bounded_scan(self):
        standard = [{"id": f"standard-{index}"} for index in range(8)]
        first = [{"id": f"first-{index}"} for index in range(2)]
        tasks = scanner.interleave_scan_tasks(standard, first)
        self.assertEqual([task["id"] for task in tasks[:2]], ["standard-0", "first-0"])
        self.assertEqual(len(tasks), 10)
        self.assertEqual([task for task in tasks if task in first], first)
        self.assertEqual([task for task in tasks if task in standard], standard)
        self.assertEqual(scanner.interleave_scan_tasks([], first), first)
        self.assertEqual(scanner.interleave_scan_tasks(standard, []), standard)
        self.assertEqual(scanner.interleave_scan_tasks([], []), [])

    def test_prioritized_shared_query_keeps_every_matching_monitor(self):
        base = {"origin": "WAW", "destination": "BKK", "travel_date": "2026-11-01", "cabin": "economy"}
        due = [{**base, "id": "refresh", "monitor_id": "a", "last_scanned_at": "2026-10-20T00:00:00Z"},
               {**base, "id": "new", "monitor_id": "z", "last_scanned_at": None}]
        selected = scanner.select_scan_items(due, max_standard=1, max_first=0)
        self.assertEqual({item["id"] for item in selected}, {"refresh", "new"})

    def test_historical_duplicate_uses_durable_low_not_current_offer(self):
        previous = [{
            "min_price_for_user": 5000,
            "flight_offers": {
                "route": "POZ → BKK", "travel_date": "2026-09-01",
                "airline": "QR", "price_pln": 5000,
            },
        }]
        previous[0]["flight_offers"]["cabin"] = "BUSINESS"
        self.assertTrue(scanner.historical_duplicate(previous, "POZ → BKK", "BUSINESS", "QR", "2026-09-02", 5500))
        self.assertFalse(scanner.historical_duplicate(previous, "POZ → BKK", "BUSINESS", "QR", "2026-09-02", 4900))
        self.assertFalse(scanner.historical_duplicate(previous, "POZ → BKK", "BUSINESS", "EY", "2026-09-02", 5500))
        self.assertFalse(scanner.historical_duplicate(previous, "POZ → BKK", "FIRST", "QR", "2026-09-02", 5500))

    def test_round_trip_duplicate_ignores_return_date_when_comparing_new_days(self):
        previous = [{"min_price_for_user": 5000, "flight_offers": {
            "route": "POZ → BKK", "travel_date": "2026-09-01", "return_date": "2026-09-10",
            "trip_type": "round_trip", "cabin": "BUSINESS", "airline": "QR", "price_pln": 5000,
        }}]
        self.assertTrue(scanner.historical_duplicate(previous, "POZ → BKK", "BUSINESS", "QR", "2026-09-02", 5300, "2026-09-11", "round_trip"))
        self.assertFalse(scanner.historical_duplicate(previous, "POZ → BKK", "BUSINESS", "QR", "2026-09-02", 4900, "2026-09-11", "round_trip"))

    def test_filter_change_baseline_does_not_hide_new_same_price_date(self):
        previous = [{"min_price_for_user": 1300, "flight_offers": {
            "route": "WAW → BKK", "travel_date": "2026-10-26",
            "cabin": "ECONOMY", "airline": "G9", "price_pln": 1300,
            "first_seen_at": "2026-08-04T12:00:00Z",
        }}]
        self.assertFalse(scanner.historical_duplicate(
            previous, "WAW → BKK", "ECONOMY", "G9", "2026-10-27", 1300,
            baseline_after="2026-08-05T00:00:00Z",
        ))
        previous[0]["flight_offers"]["first_seen_at"] = "2026-08-05T01:00:00Z"
        self.assertTrue(scanner.historical_duplicate(
            previous, "WAW → BKK", "ECONOMY", "G9", "2026-10-27", 1300,
            baseline_after="2026-08-05T00:00:00Z",
        ))
        self.assertTrue(scanner.offer_seen_after_filter_change(
            previous[0]["flight_offers"], "2026-08-05T00:00:00Z"
        ))

    def test_exact_ten_percent_drop_is_eligible(self):
        self.assertTrue(scanner.price_drop_eligible(5000, 4500, 10))
        self.assertFalse(scanner.price_drop_eligible(5000, 4501, 10))

    def test_immediate_new_low_does_not_bypass_repeat_drop_threshold(self):
        match = {"id": "match-1", "stars": 5, "last_notified_price": 5000,
                 "telegram_eligible": True, "new_airline": False, "_same_offer": True}
        offer = {"price_pln": 4950, "tags": []}
        monitor = {"filters": {"budget_pln": 6000},
                   "telegram_rules": {"min_stars": 3, "drop_percent": 10, "immediate_new_low": True}}
        with patch.object(scanner, "telegram") as telegram, patch.object(scanner, "api"):
            self.assertFalse(scanner.send_due_alert(match, offer, monitor, {"chat_id": "123"}))
        telegram.assert_not_called()

    def test_filter_edit_allows_one_alert_for_existing_offer_in_new_scope(self):
        match = {
            "id": "match-scope", "stars": 5, "last_notified_price": 1300,
            "telegram_eligible": False, "new_airline": False,
            "_same_offer": True, "_new_filter_scope": True,
            "_monitor_generation": 2,
        }
        offer = {"price_pln": 1300, "tags": []}
        monitor = {"id": "monitor-scope", "user_id": "user-1",
                   "filters": {"budget_pln": 2000}, "telegram_rules": {"drop_percent": 10}}
        with patch.object(scanner, "api") as api:
            self.assertTrue(scanner.send_due_alert(match, offer, monitor, {"chat_id": "123"}))
        self.assertEqual(api.call_args.kwargs["body"]["generation"], 2)

    def test_existing_offers_are_reconciled_before_pagination_and_scan(self):
        migration = (ROOT / "supabase" / "migrations" / "20260805000700_reconcile_existing_offers.sql").read_text()
        scanner_source = (ROOT / "scanner" / "friends_scanner.py").read_text()
        app = (ROOT / "site" / "app.js").read_text()
        self.assertIn("reconcile_monitor_offers", migration)
        self.assertIn("get_my_offer_matches", migration)
        self.assertIn('"rpc/reconcile_monitor_offers"', scanner_source)
        self.assertIn('client.rpc("get_my_offer_matches"', app)
        self.assertIn("p_offset: from", app)

    def test_user_preferred_airline_increases_offer_score(self):
        flight = {"airline": "SQ", "airline_name": "Singapore Airlines", "price_pln": 5000, "duration_h": 14, "stops": 1}
        base = scanner.score(flight, {"budget_pln": 6000})
        preferred = scanner.score(flight, {"budget_pln": 6000, "preferred_airlines": ["Singapore Airlines"]})
        self.assertEqual(preferred, min(5, base + 1))

    def test_market_price_can_upgrade_non_priority_airline(self):
        flight = {"airline": "AY", "airline_name": "Finnair", "price_pln": 4500, "duration_h": 17.7, "stops": 1}
        self.assertEqual(scanner.score(flight, {"budget_pln": 5000}), 4)
        self.assertEqual(scanner.score(
            flight, {"budget_pln": 5000}, market_prices=[4500, 6500, 7000, 8200]
        ), 4)

    def test_sparse_short_asia_economy_fare_gets_top_rating(self):
        flight = {
            "airline": "AY", "airline_name": "Finnair", "price_pln": 4500,
            "duration_h": 17.67, "stops": 1,
        }
        self.assertEqual(scanner.score(
            flight, {"budget_pln": 5000}, destination="KIX", cabin="ECONOMY"
        ), 5)

    def test_sparse_asia_exception_does_not_ignore_long_or_multi_stop_itineraries(self):
        flight = {
            "airline": "AY", "airline_name": "Finnair", "price_pln": 4500,
            "duration_h": 19, "stops": 2,
        }
        self.assertEqual(scanner.score(
            flight, {"budget_pln": 5000}, destination="KIX", cabin="ECONOMY"
        ), 4)

    def test_sparse_asia_exceptional_fare_overrides_existing_market_benchmark(self):
        flight = {
            "airline": "AY", "airline_name": "Finnair", "price_pln": 4500,
            "duration_h": 17.67, "stops": 1,
        }
        self.assertEqual(scanner.score(
            flight, {"budget_pln": 5000}, destination="KIX", cabin="ECONOMY",
            market_prices=[4500, 6000, 7000, 8200]
        ), 5)

    def test_round_trip_fingerprint_includes_return_leg_identity(self):
        task = {"origin": "GDN", "dest": "KIX", "date": "2026-10-22", "return_date": "2026-11-06", "trip_type": "round_trip", "cabin": "economy"}
        first = {"airline": "AY", "departure": "10:00", "duration_h": 18, "return_departure": "09:00", "return_duration_h": 17, "return_stops": 1}
        second = {**first, "return_departure": "18:00", "return_duration_h": 18}
        self.assertNotEqual(scanner.offer_fingerprint(task, first), scanner.offer_fingerprint(task, second))

    def test_offer_fingerprint_includes_outbound_stop_identity(self):
        task = {"origin": "GDN", "dest": "KIX", "date": "2026-10-22", "cabin": "economy"}
        direct = {"airline": "AY", "departure": "10:00", "duration_h": 18, "stops": 0}
        connecting = {**direct, "stops": 1}
        self.assertNotEqual(scanner.offer_fingerprint(task, direct), scanner.offer_fingerprint(task, connecting))

    def test_preferred_airline_gets_one_star_bonus_only_when_selected(self):
        flight = {
            "airline": "QR", "airline_name": "Qatar Airways",
            "price_pln": 6000, "duration_h": 14, "stops": 1,
        }
        self.assertEqual(scanner.score(
            flight, {"budget_pln": 6000, "preferred_airlines": ["Qatar Airways"]}
        ), 4)

    def test_unselected_airline_gets_no_hidden_global_bonus(self):
        flight = {"airline": "AY", "airline_name": "Finnair", "price_pln": 3500, "duration_h": 14, "stops": 1}
        self.assertEqual(scanner.score(
            flight, {"budget_pln": 6000}, market_prices=[3500, 7000, 7600]
        ), 5)

    def test_market_rating_can_downgrade_a_fare_that_is_bad_for_the_route(self):
        flight = {"airline": "AY", "airline_name": "Finnair", "price_pln": 5000, "duration_h": 14, "stops": 1}
        self.assertEqual(scanner.score(
            flight, {"budget_pln": 5000}, market_prices=[3500, 4000, 5000]
        ), 1)

    def test_selected_airline_bonus_does_not_rescue_a_bad_market_fare(self):
        flight = {"airline": "EY", "airline_name": "Etihad", "price_pln": 5000, "duration_h": 14, "stops": 1}
        self.assertEqual(scanner.score(
            flight, {"budget_pln": 6000}, market_prices=[4000, 4500, 5000]
        ), 2)

    def test_sparse_market_data_does_not_overrate_one_observation(self):
        self.assertIsNone(scanner.market_price_reference([4500, 7000]))

    def test_market_reference_counts_distinct_offers_with_the_same_price(self):
        offers = [
            {"airline": "AY", "price_pln": 4500, "departure": "08:00", "duration_h": 18, "stops": 1},
            {"airline": "LH", "price_pln": 7000, "departure": "09:00", "duration_h": 17, "stops": 1},
            {"airline": "KL", "price_pln": 7000, "departure": "10:00", "duration_h": 19, "stops": 1},
            {"airline": "AF", "price_pln": 7000, "departure": "11:00", "duration_h": 20, "stops": 1},
        ]
        self.assertEqual(scanner.market_price_reference(offers), 7000)

        duplicated_card = [offers[0], offers[1], dict(offers[1])]
        self.assertIsNone(scanner.market_price_reference(duplicated_card))

    def test_live_offer_and_its_stored_history_are_one_market_observation(self):
        task = {"origin": "GDN", "dest": "KIX", "date": "2026-10-25", "cabin": "economy", "trip_type": "one_way"}
        current = {"airline": "AY", "price_pln": 4500, "departure": "09:40", "duration_h": 19.17, "stops": 1}
        other = {"airline": "LH", "price_pln": 7000, "departure": "11:00", "duration_h": 18, "stops": 1}
        live = scanner.market_observations(task, [current, other], {})
        history = {"price_pln": 4500, "_market_key": scanner.offer_fingerprint(task, current)}
        self.assertIsNone(scanner.market_price_reference(live + [history]))
        self.assertEqual(scanner.score(current, {"budget_pln": 6000}, market_prices=live + [history]), 4)

    def test_round_trip_rating_penalizes_a_long_return_leg(self):
        flight = {
            "airline": "AY", "price_pln": 4500, "duration_h": 15, "outbound_duration_h": 15,
            "return_duration_h": 25, "stops": 1, "outbound_stops": 1, "return_stops": 1,
        }
        self.assertEqual(scanner.score(flight, {"budget_pln": 6000}), 3)

    def test_durable_bad_airline_signal_applies_across_monitors_and_dates(self):
        flight = {"airline": "CA", "airline_name": "Air China", "price_pln": 5000, "duration_h": 14, "stops": 1}
        filters = {"budget_pln": 6000}
        preferences = [{"dimension": "airline", "value": "CA", "cabin": "BUSINESS", "score": -3}]
        base = scanner.score(flight, filters)
        learned = scanner.score(
            flight, filters, preferences=preferences,
            route="WAW → NRT", destination="NRT", cabin="BUSINESS",
        )
        self.assertEqual(learned, max(1, base - 1))

    def test_durable_duration_and_price_signals_generalize_safely(self):
        preferences = [
            {"dimension": "duration", "value": "18", "cabin": "ECONOMY", "score": -3},
            {"dimension": "price", "value": "90", "cabin": "ECONOMY", "score": -3},
        ]
        slow_expensive = {"airline": "LO", "price_pln": 4500, "duration_h": 19, "stops": 1}
        fast_cheaper = {"airline": "LO", "price_pln": 3500, "duration_h": 14, "stops": 1}
        filters = {"budget_pln": 5000}
        self.assertEqual(scanner.preference_adjustment(
            slow_expensive, filters, preferences, cabin="ECONOMY"
        ), -2)
        self.assertEqual(scanner.preference_adjustment(
            fast_cheaper, filters, preferences, cabin="ECONOMY"
        ), 0)

    def test_durable_preferences_do_not_leak_between_cabins(self):
        flight = {"airline": "CA", "price_pln": 4000, "duration_h": 14, "stops": 1}
        preferences = [{"dimension": "airline", "value": "CA", "cabin": "BUSINESS", "score": -9}]
        self.assertEqual(scanner.preference_adjustment(
            flight, {"budget_pln": 5000}, preferences, cabin="ECONOMY"
        ), 0)

    def test_preferred_airline_is_kept_even_when_not_top_three(self):
        flights = [
            {"airline": "CA", "airline_name": "Air China", "price_pln": 3000, "duration_h": 14, "stops": 1},
            {"airline": "MU", "airline_name": "China Eastern", "price_pln": 3100, "duration_h": 14, "stops": 1},
            {"airline": "CZ", "airline_name": "China Southern", "price_pln": 3200, "duration_h": 14, "stops": 1},
            {"airline": "SQ", "airline_name": "Singapore Airlines", "price_pln": 5200, "duration_h": 13, "stops": 1},
        ]
        picks = gflights.cheapest_picks(flights, {"SQ"}, max_options=3)
        self.assertIn("SQ", {flight["airline"] for flight in picks})
        self.assertEqual(picks[0]["airline"], "SQ")

    def test_shorter_variant_is_not_hidden_by_cheaper_same_airline_card(self):
        flights = [
            {"airline": "QR", "airline_name": "Qatar Airways", "price_pln": 1450, "duration_h": 34.0, "stops": 1},
            {"airline": "QR", "airline_name": "Qatar Airways", "price_pln": 1650, "duration_h": 17.0, "stops": 1},
        ]
        picks = gflights.cheapest_picks(flights, set())
        self.assertEqual(len(picks), 2)
        self.assertEqual(
            [flight["duration_h"] for flight in picks],
            [34.0, 17.0],
        )
        matching = [
            flight for flight in picks
            if scanner.budget_ok(flight, {"budget_pln": 2000})
            and scanner.quality(flight, {"max_duration_h": 20, "max_stops": 1})
        ]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]["duration_h"], 17.0)

    def test_unknown_duration_or_stops_is_rejected(self):
        filters = {"max_duration_h": 24, "max_stops": 2}
        self.assertFalse(scanner.quality({"duration_h": None, "stops": 1}, filters))
        self.assertFalse(scanner.quality({"duration_h": 12, "stops": None}, filters))
        self.assertTrue(scanner.quality({"duration_h": 12, "stops": 1}, filters))
        self.assertFalse(scanner.quality({"duration_h": 24.1, "stops": 1}, filters))
        self.assertTrue(scanner.quality({"duration_h": 42, "stops": 1}, {"max_stops": 2}))
        self.assertTrue(scanner.quality({"duration_h": None, "stops": 1}, {"max_stops": 2}))

    def test_budget_is_a_hard_limit_even_for_error_fares(self):
        filters = {"budget_pln": 4500}
        self.assertTrue(scanner.budget_ok({"price_pln": 4500}, filters))
        self.assertFalse(scanner.budget_ok({"price_pln": 4501}, filters))
        self.assertFalse(scanner.budget_ok({"price_pln": 12000, "tags": ["Error Fare"]}, filters))
        self.assertFalse(scanner.budget_ok({"price_pln": 12000, "tags": ["Mistake Fare"]}, filters))
        self.assertFalse(scanner.budget_ok({"price_pln": None}, filters))

    def test_telegram_never_sends_an_offer_above_budget(self):
        match = {"id": "match-1", "stars": 5, "last_notified_price": None,
                 "telegram_eligible": True, "new_airline": True}
        offer = {"price_pln": 12000, "tags": ["Error Fare"]}
        monitor = {"filters": {"budget_pln": 4500},
                   "telegram_rules": {"min_stars": 3, "immediate_new_low": True}}
        with patch.object(scanner, "telegram") as telegram:
            self.assertFalse(scanner.send_due_alert(match, offer, monitor, {"chat_id": "123"}))
        telegram.assert_not_called()

    def test_unverified_round_trip_never_sends_telegram_alert(self):
        match = {"id": "match-round-trip", "stars": 5, "last_notified_price": None,
                 "telegram_eligible": True, "new_airline": True}
        offer = {"price_pln": 3500, "tags": ["Powrót do potwierdzenia"]}
        monitor = {"filters": {"budget_pln": 5000},
                   "telegram_rules": {"min_stars": 3, "immediate_new_low": True}}
        with patch.object(scanner, "telegram") as telegram:
            self.assertFalse(scanner.send_due_alert(match, offer, monitor, {"chat_id": "123"}))
        telegram.assert_not_called()

    def test_round_trip_telegram_alert_places_each_leg_on_its_own_line(self):
        offer = {
            "route": "GDN → KIX", "cabin": "ECONOMY", "airline_name": "Finnair",
            "price_pln": 4500, "travel_date": "2026-10-22", "return_date": "2026-11-06",
            "link": "https://www.google.com/travel/flights", "raw": {
                "round_trip_verified": True, "outbound_duration_h": 17.666,
                "outbound_stops": 1, "return_duration_h": 17.25, "return_stops": 1,
            },
        }
        message = scanner.alert_text(offer, 3, "match-1")
        self.assertIn("Gdańsk (GDN) → Osaka (KIX)", message)
        self.assertIn("🗓 2026-10-22 → 2026-11-06\n", message)
        self.assertIn("🛫 Tam: 17h 40m · 1 przesiadka\n↩️ Powrót: 17h 15m · 1 przesiadka", message)
        self.assertNotIn("17h 40m, 1 przes. · powrót", message)

    def test_telegram_duration_rounding_carries_into_the_next_hour(self):
        offer = {
            "route": "GDN → KIX", "cabin": "ECONOMY", "airline_name": "Finnair",
            "price_pln": 4500, "travel_date": "2026-10-22", "return_date": "2026-11-06",
            "link": "https://www.google.com/travel/flights", "raw": {
                "round_trip_verified": True, "outbound_duration_h": 17.999,
                "outbound_stops": 1, "return_duration_h": 17.25, "return_stops": 1,
            },
        }
        message = scanner.alert_text(offer, 3, "match-1")
        self.assertIn("🛫 Tam: 18h 00m", message)
        self.assertNotIn("17h 60m", message)

    def test_database_budget_guard_is_part_of_read_policy(self):
        migration = (ROOT / "supabase" / "migrations" / "20260728230000_personal_data_isolation.sql").read_text()
        self.assertIn("match_within_monitor_budget", migration)
        self.assertIn("offer.price_pln <= coalesce((monitor.filters ->> 'budget_pln')::numeric, 0)", migration)
        self.assertNotIn("Error Fare", migration)
        self.assertNotIn("Mistake Fare", migration)
        self.assertIn("matches_owner_read", migration)
        self.assertIn("public.match_within_monitor_budget(id)", migration)
        self.assertIn("public.match_within_monitor_budget(m.id)", migration)
        self.assertIn("create or replace function public.can_read_flight_offer", migration)
        self.assertIn("using (public.can_read_flight_offer(id));", migration)

    def test_prices_accept_european_thousands_formats(self):
        self.assertEqual(gflights._parse_price_pln("5.173 PLN"), 5173)
        self.assertEqual(rss.price("1.000 EUR"), 4350)
        self.assertEqual(rss.price("1,299.00 USD"), 4936)
        self.assertEqual(rss.premium_price("Economy 500 EUR, Business class 1.500 EUR"), 6525)
        self.assertIsNone(rss.premium_price("Economy 500 EUR, hotel 300 EUR"))

    def test_rss_requires_a_valid_recent_publication_date(self):
        self.assertFalse(rss.fresh(None))
        self.assertFalse(rss.fresh("not a date"))
        recent = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%a, %d %b %Y %H:%M:%S %z")
        old = (datetime.now(timezone.utc) - timedelta(days=22)).strftime("%a, %d %b %Y %H:%M:%S %z")
        self.assertTrue(rss.fresh(recent))
        self.assertFalse(rss.fresh(old))
        self.assertFalse(rss.fresh("Tue, 28 Jul 2030 10:00:00 +0000"))

    def test_rss_source_failure_is_recorded_for_scan_status(self):
        rss.FEED_STATUS.clear()
        with patch.object(rss.urllib.request, "urlopen", side_effect=OSError("feed offline")):
            self.assertEqual(rss.items({"name": "Test feed", "url": "https://example.com/rss"}), [])
        self.assertFalse(rss.FEED_STATUS["Test feed"]["ok"])
        self.assertIn("feed offline", rss.FEED_STATUS["Test feed"]["error"])

    def test_rss_emits_each_exact_date_in_an_article(self):
        monitor = {"id": "rss-monitor", "filters": {
            "origins": ["GDN"], "destinations": ["BKK"],
            "from": "2026-09-01", "to": "2026-09-14",
            "cabins": ["BUSINESS"],
        }}
        item = {"title": "Business fare Gdansk Bangkok",
                "description": "Business 900 EUR 2026-09-03 and 2026-09-10",
                "link": "https://example.com/deal", "source": "Test feed"}
        with patch.object(rss, "items", return_value=[item]), patch.object(rss, "FEEDS", [{"name": "Test feed"}]):
            candidates = rss.candidates([monitor])
        self.assertEqual([row[4] for row in candidates], ["2026-09-03", "2026-09-10"])
        self.assertTrue(all(row[1]["purchase_link_verified"] is False for row in candidates))

    def test_rss_keeps_detected_first_class_for_multi_cabin_monitor(self):
        monitor = {
            "filters": {
                "origins": ["WAW"], "destinations": ["BKK"],
                "from": "2026-09-01", "to": "2026-09-01",
                "cabins": ["BUSINESS", "FIRST"], "cabin": "BUSINESS",
            }
        }
        item = {
            "title": "Warsaw to Bangkok First class 1.000 EUR",
            "description": "2026-09-01, 12 hours, 1 stop",
            "link": "https://example.com/deal", "source": "Test",
        }
        with patch.object(rss, "FEEDS", [{"name": "Test", "url": "https://example.com/rss"}]), \
             patch.object(rss, "items", return_value=[item]):
            candidates = rss.candidates([monitor])
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0][1]["cabin"], "FIRST")

    def test_links_are_restricted_to_http(self):
        self.assertEqual(rss.safe_link("https://example.com/deal"), "https://example.com/deal")
        self.assertEqual(rss.safe_link("javascript:alert(1)"), "")

    def test_new_airline_is_alert_eligible_even_when_not_cheapest(self):
        previous = [{
            "id": "old-match", "offer_id": "old-offer", "min_price_for_user": 4000,
            "flight_offers": {"route": "POZ → BKK", "travel_date": "2026-09-01",
                               "airline": "QR", "price_pln": 4000},
        }]
        monitor = {"id": "monitor-1", "user_id": "user-1", "filters": {"max_duration_h": 24, "max_stops": 2, "budget_pln": 6000},
                   "telegram_rules": {"min_stars": 4, "immediate_new_low": True}}
        flight = {"airline": "EY", "airline_name": "Etihad", "price_pln": 5000, "duration_h": 12, "stops": 1, "departure": "09:00", "purchase_link_verified": True}
        saved_match = {}

        def fake_api(method, path, body=None, params=None):
            if method == "GET" and path == "user_matches":
                return previous
            if method == "POST" and path == "flight_offers":
                return [{"id": "new-offer", **body}]
            if method == "POST" and path == "user_matches":
                saved_match.update(body)
                return [{"id": "new-match", **body}]
            if method == "GET" and path == "telegram_connections":
                return [{"chat_id": "123"}]
            if method == "POST" and path == "telegram_outbox":
                return [{"id": "queued"}]
            return []

        with patch.object(scanner, "api", side_effect=fake_api), patch.object(scanner, "telegram", return_value={"ok": True}):
            added, sent = scanner.process_candidate(monitor, {"origin": "POZ", "dest": "BKK", "date": "2026-09-02", "cabin": "business"}, flight)
        self.assertEqual((added, sent), (1, 1))
        self.assertTrue(saved_match["telegram_eligible"])
        self.assertTrue(saved_match["new_airline"])

    def test_same_airline_from_prior_month_is_not_marked_as_new(self):
        previous = [{
            "id": "old-match", "offer_id": "old-offer", "min_price_for_user": 5000,
            "notified_at": "2026-08-01T00:00:00Z", "last_notified_price": 5000,
            "telegram_eligible": False, "new_airline": False, "feedback": None,
            "flight_offers": {
                "route": "POZ → BKK", "travel_date": "2026-09-05", "return_date": None,
                "trip_type": "one_way", "cabin": "BUSINESS", "airline": "QR",
                "airline_name": "Qatar Airways", "price_pln": 5000,
            },
        }]
        monitor = {
            "id": "monitor-1", "user_id": "user-1",
            "filters": {"max_stops": 2, "budget_pln": 6000},
            "telegram_rules": {"min_stars": 4, "drop_percent": 10, "immediate_new_low": False},
        }
        task = {"origin": "POZ", "dest": "BKK", "date": "2026-10-05", "cabin": "business", "trip_type": "one_way"}
        flight = {"airline": "QR", "airline_name": "Qatar Airways", "price_pln": 4800,
                  "duration_h": 14, "stops": 1, "departure": "10:00", "purchase_link_verified": True}
        market = [
            flight,
            {"airline": "EY", "price_pln": 7000, "duration_h": 14, "stops": 1, "departure": "11:00"},
            {"airline": "EK", "price_pln": 7200, "duration_h": 15, "stops": 1, "departure": "12:00"},
        ]
        saved_match = {}

        def fake_api(method, path, body=None, params=None):
            if method == "POST" and path == "flight_offers":
                return [{"id": "new-offer", **body}]
            if method == "POST" and path == "user_matches":
                saved_match.update(body)
                return [{"id": "new-match", **body}]
            if method == "GET" and path == "telegram_connections":
                return [{"chat_id": "123"}]
            if method == "POST" and path == "telegram_outbox":
                return [{"id": "queued"}]
            return []

        api_calls = []
        def recording_api(method, path, body=None, params=None):
            api_calls.append((method, path, body, params))
            return fake_api(method, path, body, params)

        with patch.object(scanner, "api", side_effect=recording_api):
            added, sent = scanner.process_candidate(
                monitor, task, flight, previous=previous, preferences=[], market_prices=market
            )
        self.assertEqual((added, sent), (1, 1))
        self.assertFalse(saved_match["new_airline"])
        self.assertTrue(any(path == "telegram_outbox" for _, path, _, _ in api_calls))

    def test_source_error_routes_are_limited_to_the_current_streak(self):
        count, routes = scanner.reset_source_error_streak()
        count, routes = scanner.record_source_error(count, routes, ("WAW", "BKK"))
        count, routes = scanner.reset_source_error_streak()
        count, routes = scanner.record_source_error(count, routes, ("POZ", "NRT"))
        count, routes = scanner.reset_source_error_streak()
        for _ in range(3):
            count, routes = scanner.record_source_error(count, routes, ("GDN", "KIX"))
        self.assertEqual((count, len(routes)), (3, 1))
        self.assertFalse(scanner.source_circuit_open(count, routes))

        count, routes = scanner.reset_source_error_streak()
        for route in (("WAW", "BKK"), ("POZ", "NRT"), ("GDN", "KIX")):
            count, routes = scanner.record_source_error(count, routes, route)
        self.assertTrue(scanner.source_circuit_open(count, routes))

    def test_unnotified_alert_eligibility_survives_missing_telegram_connection(self):
        monitor = {"id": "monitor-1", "user_id": "user-1", "filters": {"max_duration_h": 24, "max_stops": 2, "budget_pln": 6000},
                   "telegram_rules": {"min_stars": 4, "immediate_new_low": True}}
        task = {"origin": "POZ", "dest": "BKK", "date": "2026-09-02", "cabin": "business"}
        flight = {"airline": "QR", "airline_name": "Qatar Airways", "price_pln": 4000, "duration_h": 14, "stops": 1, "departure": "10:00", "purchase_link_verified": True}
        state = {"offer": None, "match": None, "connected": False}

        def fake_api(method, path, body=None, params=None):
            if method == "GET" and path == "user_matches":
                return [{**state["match"], "flight_offers": state["offer"]}] if state["match"] else []
            if method == "POST" and path == "flight_offers":
                state["offer"] = {"id": "offer", **body}; return [state["offer"]]
            if method == "POST" and path == "user_matches":
                state["match"] = {**(state["match"] or {"id": "match", "notified_at": None, "last_notified_price": None}), **body}
                return [state["match"].copy()]
            if method == "GET" and path == "telegram_connections":
                return [{"chat_id": "1"}] if state["connected"] else []
            if method == "POST" and path == "telegram_outbox":
                return [{"id": "queued"}]
            return []

        with patch.object(scanner, "api", side_effect=fake_api), patch.object(scanner, "telegram", return_value={"ok": True}):
            self.assertEqual(scanner.process_candidate(monitor, task, flight), (1, 0))
            self.assertTrue(state["match"]["telegram_eligible"])
            state["connected"] = True
            self.assertEqual(scanner.process_candidate(monitor, task, flight), (1, 1))

    def test_network_retry_does_not_retry_google_block(self):
        task = {"origin": "POZ", "dest": "BKK", "date": "2026-09-02", "cabin": "business"}
        with patch.object(scanner.gflights, "fetch_gf", side_effect=[urllib.error.URLError("temporary"), ("low", [])]) as fetch:
            self.assertEqual(scanner.fetch_task(task), ("low", []))
            self.assertEqual(fetch.call_count, 2)
        with patch.object(scanner.gflights, "fetch_gf", side_effect=scanner.gflights.BlockedError("blocked")) as fetch:
            with self.assertRaises(scanner.gflights.BlockedError): scanner.fetch_task(task)
            self.assertEqual(fetch.call_count, 1)

    def test_parser_error_is_retried_for_one_queue_item(self):
        task = {"origin": "GDN", "dest": "KIX", "date": "2026-10-22", "cabin": "economy"}
        with patch.object(scanner.gflights, "fetch_gf", side_effect=[
            scanner.gflights.SourceParseError("payload moved"), ("low", []),
        ]) as fetch, patch.object(scanner.time, "sleep") as sleep:
            self.assertEqual(scanner.fetch_task(task), ("low", []))
        self.assertEqual(fetch.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_failed_task_label_includes_return_date_and_cabin(self):
        task = {"origin": "WAW", "dest": "NRT", "date": "2026-10-22", "return_date": "2026-11-06", "cabin": "business"}
        self.assertEqual(scanner.task_label(task), "WAW-NRT-2026-10-22-powrót-2026-11-06/BUSINESS")

    def test_preference_read_retries_and_fails_closed(self):
        with patch.object(scanner, "fetch_all_rows", side_effect=[OSError("temporary"), OSError("temporary"), [{"score": 1}]]) as fetch, \
             patch.object(scanner.time, "sleep") as sleep:
            self.assertEqual(scanner.fetch_preferences("user-1"), [{"score": 1}])
            self.assertEqual(fetch.call_count, 3)
            self.assertEqual(sleep.call_count, 2)
        with patch.object(scanner, "fetch_all_rows", side_effect=OSError("database unavailable")) as fetch, \
             patch.object(scanner.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "bezpiecznie odczytać preferencji"):
                scanner.fetch_preferences("user-2")
            self.assertEqual(fetch.call_count, scanner.PREFERENCE_FETCH_RETRIES)

    def test_google_http_throttling_is_classified_as_block(self):
        error = urllib.error.HTTPError("https://google.test", 429, "too many requests", {}, None)
        with patch.dict(gflights.os.environ, {"GOOGLE_BROWSER_FALLBACK": "false"}), \
             patch.object(gflights.urllib.request, "urlopen", side_effect=error):
            with self.assertRaises(gflights.BlockedError):
                gflights.fetch_gf("POZ", "BKK", "2026-09-02")

    def test_google_http_conflict_is_classified_as_block(self):
        error = urllib.error.HTTPError("https://google.test", 409, "conflict", {}, None)
        with patch.dict(gflights.os.environ, {"GOOGLE_BROWSER_FALLBACK": "false"}), \
             patch.object(gflights.urllib.request, "urlopen", side_effect=error):
            with self.assertRaises(gflights.BlockedError):
                gflights.fetch_gf("GDN", "KIX", "2026-10-21")

    def test_google_captcha_body_is_classified_as_block(self):
        response = type("CaptchaResponse", (), {
            "status": 200, "read": lambda self: b"<html>unusual traffic - captcha</html>",
            "geturl": lambda self: "https://www.google.com/travel/flights",
        })()
        with patch.dict(gflights.os.environ, {"GOOGLE_BROWSER_FALLBACK": "false"}), \
             patch.object(gflights.urllib.request, "urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value = response
            with self.assertRaises(gflights.BlockedError):
                gflights.fetch_gf("POZ", "BKK", "2026-09-01")

    def test_scan_queue_prefers_atomic_database_reconciliation(self):
        monitor = {
            "id": "monitor-atomic",
            "filters": {
                "origins": ["POZ"], "destinations": ["BKK"],
                "from": "2026-09-01", "to": "2026-09-01", "cabin": "BUSINESS",
            },
        }
        items = scanner.monitor_combinations(monitor, as_of_date=date(2026, 8, 1))
        with patch.object(scanner, "api", return_value={"desired_count": 1, "queue_count": 1}) as api, \
                patch.object(scanner, "monitor_combinations", return_value=items):
            scanner.sync_monitor_scan_items(monitor)
        self.assertEqual(api.call_count, 1)
        self.assertEqual(api.call_args.args[:2], ("POST", "rpc/sync_monitor_scan_items"))
        self.assertEqual(len(api.call_args.kwargs["body"]["p_items"]), 1)

    def test_edit_queue_generation_resets_existing_items_immediately(self):
        migration = (ROOT / "supabase" / "migrations" / "20260805000300_edit_queue_and_alert_generation.sql").read_text()
        schema = (ROOT / "supabase" / "schema.sql").read_text()
        for source in (migration, schema):
            self.assertIn("queue_generation", source)
            self.assertIn("next_scan_at = now()", source)
            self.assertIn("refresh_monitor_scan_status", source)
        self.assertIn("notified_generation", migration)

    def test_invalid_telegram_feedback_is_rejected_before_database_write(self):
        api_calls = []

        def fake_api(method, path, body=None, params=None):
            api_calls.append((method, path, body, params))
            if method == "GET" and path == "telegram_state":
                return [{"update_offset": 0}]
            return []

        def fake_telegram(method, payload=None):
            if method == "getUpdates":
                return {"result": [{
                    "update_id": 1,
                    "callback_query": {
                        "id": "callback-1",
                        "data": "fb|match-1|invalid",
                        "message": {"chat": {"id": 123}},
                    },
                }]}
            return {"ok": True}

        with patch.object(scanner, "TG_TOKEN", "test-token"), \
             patch.object(scanner, "api", side_effect=fake_api), \
             patch.object(scanner, "telegram", side_effect=fake_telegram):
            scanner.process_link_updates()

        self.assertFalse(any(method == "POST" and path == "feedback" for method, path, _, _ in api_calls))

    def test_frontend_dependencies_and_browser_policy_are_pinned(self):
        html = (ROOT / "site" / "index.html").read_text()
        self.assertIn("@supabase/supabase-js@2.110.9", html)
        self.assertIn('integrity="sha384-', html)
        self.assertIn("Content-Security-Policy", html)
        self.assertIn('name="referrer" content="no-referrer"', html)
        self.assertIn('href="https://t.me/flight_radar_kyudo_bot"', html)

    def test_telegram_notifications_always_include_all_matching_ratings(self):
        html = (ROOT / "site" / "index.html").read_text()
        app = (ROOT / "site" / "app.js").read_text()
        self.assertIn("Ponowne powiadomienie po spadku ceny o (%)", html)
        self.assertIn("immediate_new_low: true", app)
        self.assertNotIn("telegramStars", html)
        self.assertNotIn("telegramStars", app)
        self.assertNotIn("telegramImmediate", html)
        self.assertNotIn("telegramImmediate", app)
        self.assertNotIn("telegram-all-alerts", html)

    def test_telegram_delivery_uses_durable_outbox_and_atomic_completion(self):
        row = {"id": "outbox-1", "chat_id": "123", "message_text": "alert",
               "reply_markup": {}, "match_id": "match-1", "price_pln": 3500,
               "generation": 2, "attempts": 1}
        calls = []

        def fake_api(method, path, body=None, params=None):
            calls.append((method, path, body, params))
            if method == "POST" and path == "rpc/claim_telegram_outbox":
                return [row]
            if method == "POST" and path == "rpc/complete_telegram_outbox":
                return True
            return []

        with patch.object(telegram_delivery, "api", side_effect=fake_api), \
             patch.object(telegram_delivery, "telegram", return_value={"ok": True}):
            result = telegram_delivery.deliver_pending()
        self.assertEqual(result["sent"], 1)
        self.assertTrue(any(path == "rpc/complete_telegram_outbox" for _, path, _, _ in calls))

    def test_outbox_duplicate_enqueue_never_reopens_a_sent_alert(self):
        source = (ROOT / "scanner" / "friends_scanner.py").read_text()
        migration = (ROOT / "supabase" / "migrations" / "20260805000500_alert_delivery_and_filter_integrity.sql").read_text()
        self.assertIn('"_resolution": "ignore-duplicates"', source)
        self.assertIn("status = 'sending' and updated_at <= now() - interval '15 minutes'", migration)
        self.assertIn("complete_telegram_outbox", migration)

    def test_low_rated_matching_offer_is_still_telegram_eligible(self):
        match = {"id": "match-low", "stars": 1, "telegram_eligible": True,
                 "new_airline": True, "last_notified_price": None}
        offer = {"price_pln": 4500, "tags": [], "route": "WAW → BKK", "purchase_link_verified": True,
                 "cabin": "ECONOMY", "airline_name": "Air China",
                 "travel_date": "2026-10-22", "link": "https://example.com"}
        monitor = {"id": "monitor-low", "user_id": "user-1",
                   "filters": {"budget_pln": 5000},
                   "telegram_rules": {"min_stars": 5, "drop_percent": 10}}
        with patch.object(scanner, "api") as api:
            self.assertTrue(scanner.send_due_alert(match, offer, monitor, {"chat_id": "123"}))
        api.assert_called_once()

    def test_telegram_all_alerts_migration_normalizes_legacy_thresholds(self):
        migration = (ROOT / "supabase" / "migrations" / "20260804000100_telegram_all_alerts.sql").read_text()
        scanner_source = (ROOT / "scanner" / "friends_scanner.py").read_text()
        self.assertIn("normalize_telegram_rules", migration)
        self.assertIn("'{min_stars}'", migration)
        self.assertIn("'{immediate_new_low}'", migration)
        self.assertIn("min_stars: 3", (ROOT / "site" / "app.js").read_text())
        self.assertIn("immediate_new_low: true", (ROOT / "site" / "app.js").read_text())
        self.assertNotIn('stars < int(rules.get("min_stars")', scanner_source)

    def test_frontend_loads_matches_and_offers_separately(self):
        app = (ROOT / "site" / "app.js").read_text()
        self.assertIn('select("id, monitor_id, offer_id, stars, feedback, notified_at, updated_at")', app)
        self.assertIn('from("flight_offers")', app)
        self.assertIn('.in("id", offerIds)', app)
        self.assertIn('.range(from, to)', app)
        self.assertIn('if (offersLoading) { if (reset) queuedOfferReset = true;', app)
        self.assertIn('flight_offers: byId.get(match.offer_id) || null', app)
        self.assertIn('monitor?.filters?.budget_pln', app)
        self.assertIn('id="loadMoreOffersButton"', (ROOT / "site" / "index.html").read_text())

    def test_monitor_edit_confirms_the_existing_row_was_updated(self):
        app = (ROOT / "site" / "app.js").read_text()
        self.assertIn('.eq("user_id", user.id).select("id").maybeSingle()', app)
        self.assertIn('.insert({ ...payload, user_id: user.id }).select("id").single()', app)
        self.assertIn("Nie znaleziono tego monitora albo nie masz do niego dostępu.", app)

    def test_offer_and_monitor_cards_use_stacked_labeled_details(self):
        app = (ROOT / "site" / "app.js").read_text()
        styles = (ROOT / "site" / "styles.css").read_text()
        self.assertIn('class="offer-info"', app)
        self.assertIn('class="offer-info-row"', app)
        for label in ("Linia", "Klasa", "Termin", "Wylot", "Powrót", "Samolot", "Źródło"):
            self.assertIn(f'<span>{label}</span>', app)
        self.assertIn('class="monitor-info"', app)
        self.assertIn('.offer-info{display:grid', styles)
        self.assertIn('@media(max-width:760px){.offer-card-head', styles)
        self.assertIn('.offer-info,.monitor-info{grid-template-columns:1fr;gap:10px}', styles)

    def test_monitor_dialog_is_scrollable_and_explains_repeat_alert_threshold(self):
        html = (ROOT / "site" / "index.html").read_text()
        styles = (ROOT / "site" / "styles.css").read_text()
        self.assertIn("Ponowne powiadomienie po spadku ceny o (%)", html)
        self.assertIn("cena musi spaść o co najmniej 10%", html)
        self.assertIn('aria-describedby="telegramDropHint"', html)
        self.assertIn("dialog form{display:grid;gap:14px;max-height:calc(100dvh - 24px);overflow-y:auto}", styles)
        self.assertIn("dialog{width:calc(100% - 20px);max-height:calc(100dvh - 16px)", styles)
        self.assertIn("overflow-x:hidden", styles)
        self.assertIn("#monitorQueryEstimate:empty{display:none}", styles)
        self.assertIn(".cabin-options{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))", styles)

    def test_mobile_header_wraps_controls_without_horizontal_overflow(self):
        styles = (ROOT / "site" / "styles.css").read_text()
        self.assertIn("html,body{max-width:100%;overflow-x:hidden}", styles)
        self.assertIn(".topbar{height:auto;min-height:64px;flex-wrap:wrap", styles)
        self.assertIn(".top-nav{order:3;flex:0 0 100%;width:100%", styles)
        self.assertIn(".top-actions .secondary{padding:8px 10px;font-size:12px", styles)

    def test_invite_link_has_real_copy_control_and_fallback(self):
        app = (ROOT / "site" / "app.js").read_text()
        self.assertIn('data-copy-invite', app)
        self.assertIn('navigator.clipboard.writeText(link)', app)
        self.assertIn('document.execCommand("copy")', app)
        self.assertIn('aria-label="Link zaproszenia"', app)

    def test_dashboard_does_not_show_redundant_private_results_badge(self):
        app = (ROOT / "site" / "app.js").read_text()
        self.assertNotIn("Wyniki tylko dla Ciebie", app)

    def test_offer_search_includes_city_names(self):
        app = (ROOT / "site" / "app.js").read_text()
        migration = (ROOT / "supabase" / "migrations" / "20260810000100_offer_city_code_search.sql").read_text()
        self.assertIn('${offer.route || ""} ${routeName(offer.route)}', app)
        self.assertIn("function airportCodesForQuery(query)", app)
        self.assertIn("p_airport_codes: airportCodes", app)
        self.assertIn("p_airport_codes text[]", migration)
        self.assertIn("upper(offer.origin) = any", migration)
        self.assertIn("upper(offer.destination) = any", migration)
        self.assertIn("const airportLabel =", app)
        self.assertIn("map(airportLabel)", app)

    def test_monitor_airports_use_city_search_and_store_iata_selections(self):
        app = (ROOT / "site" / "app.js").read_text()
        html = (ROOT / "site" / "index.html").read_text()
        styles = (ROOT / "site" / "styles.css").read_text()
        self.assertIn("function airportSearchResults(query, selected)", app)
        self.assertIn("function selectAirport(kind, code)", app)
        self.assertIn("airportSelections.origins", app)
        self.assertIn('data-airport-code=', app)
        self.assertIn('aria-autocomplete="list"', html)
        self.assertIn('id="monitorOriginsSuggestions"', html)
        self.assertIn('id="monitorDestinationsSuggestions"', html)
        self.assertIn(".airport-suggestions{position:absolute", styles)
        self.assertIn("const chooseSuggestion = event =>", app)
        self.assertIn("suggestions.onpointerdown = chooseSuggestion", app)
        self.assertIn("event.preventDefault();", app)
        self.assertIn("Zakres dat: maksymalnie 14 dni.", app)
        self.assertIn('app.js?v=20261220-1', html)

    def test_personal_radar_queries_are_explicitly_scoped_to_current_user(self):
        app = (ROOT / "site" / "app.js").read_text()
        self.assertIn('from("monitors").select("*").eq("user_id", user.id)', app)
        match_query = app[app.index('from("user_matches")'):app.index('if (matchError)')]
        self.assertIn('.eq("user_id", user.id)', match_query)

    def test_initial_auth_state_is_loaded_only_once(self):
        app = (ROOT / "site" / "app.js").read_text()
        self.assertIn('if (event === "INITIAL_SESSION") return;', app)
        self.assertLess(app.index("await client.auth.getSession()"), app.index("client.auth.onAuthStateChange"))

    def test_final_database_policy_is_private_and_budget_guarded(self):
        schema = (ROOT / "supabase" / "schema.sql").read_text()
        migration = (ROOT / "supabase" / "migrations" / "20260728230000_personal_data_isolation.sql").read_text()
        for source in (schema, migration):
            can_read = source[source.index("create or replace function public.can_read_flight_offer"):]
            can_read = can_read[:can_read.index("$$;", can_read.index("as $$"))]
            self.assertIn("m.user_id = auth.uid()", can_read)
            self.assertIn("public.match_within_monitor_budget(m.id)", can_read)
            self.assertNotIn("public.is_admin()", can_read)
            self.assertIn("user_id = auth.uid()", source)
        self.assertIn("match_within_monitor_budget", schema)
        self.assertIn("drop policy if exists monitors_owner_all", migration)
        self.assertIn("drop policy if exists profiles_self_update", migration)
        self.assertIn("using (id = auth.uid())", migration)

    def test_final_audit_hardening_closes_boolean_side_channels(self):
        migration = (ROOT / "supabase" / "migrations" / "20260803000100_final_audit_hardening.sql").read_text()
        self.assertIn("user_id = auth.uid()", migration)
        self.assertIn("and m.user_id = auth.uid()", migration)
        self.assertIn("offer_price_history_for_user", migration)
        self.assertIn("grant execute on function public.offer_price_history_for_user(uuid[]) to authenticated", migration)

    def test_site_and_database_changes_are_tested_before_deploy(self):
        checks = (ROOT / ".github" / "workflows" / "checks.yml").read_text()
        pages = (ROOT / ".github" / "workflows" / "pages.yml").read_text()
        for path in ('- "site/**"', '- "supabase/**"', '- "scripts/**"'):
            self.assertIn(path, checks)
        self.assertIn("Run pre-deploy verification", pages)
        self.assertIn("python -m unittest discover -s tests -v", pages)
        self.assertIn('cron: "23 */6 * * *"', pages)

    def test_browser_smoke_check_has_the_same_chromium_fallback_as_scanner(self):
        source = (ROOT / "scripts" / "check_browser_runtime.py").read_text()
        self.assertIn('channel="chrome"', source)
        self.assertIn("bundled Chromium", source)
        self.assertGreaterEqual(source.count("playwright.chromium.launch("), 2)

    def test_duration_limit_is_optional_and_unlimited_by_default(self):
        app = (ROOT / "site" / "app.js").read_text()
        html = (ROOT / "site" / "index.html").read_text()
        migration = (ROOT / "supabase" / "migrations" / "20260802000100_unlimited_duration.sql").read_text()
        self.assertIn('placeholder="Bez limitu"', html)
        self.assertIn('durationRaw ? Number(durationRaw) : null', app)
        self.assertIn('durationLabel = f.max_duration_h ? `maks.', app)
        self.assertNotIn('maxDuration > 24', app)
        self.assertIn('duration is not null and duration <= 0', migration)
        self.assertNotIn('duration > 24', migration)
        self.assertIn("where filters ? 'max_duration_h'", migration)

    def test_google_block_uses_circuit_breaker(self):
        source = (ROOT / "scanner" / "friends_scanner.py").read_text()
        self.assertIn("except gflights.BlockedError as exc:", source)
        self.assertIn("Przerwano Google po wykryciu blokady", source)
        self.assertIn("break\n            except gflights.SourceCapacityError", source)

    def test_scan_has_progress_and_runtime_guards(self):
        source = (ROOT / "scanner" / "friends_scanner.py").read_text()
        workflow = (ROOT / ".github" / "workflows" / "scan.yml").read_text()
        self.assertIn("MAX_SCAN_RUNTIME_SECONDS", source)
        self.assertIn("update_scan_progress", source)
        self.assertIn("runtime_limit_reached", source)
        self.assertIn("timeout-minutes: 50", workflow)
        self.assertIn("ALLOW_SCAN_CONTINUATION", workflow)
        self.assertIn('MAX_SCAN_RUNTIME_SECONDS: "1200"', workflow)
        self.assertIn('cron: "17 */6 * * *"', workflow)
        self.assertIn('cron: "47 * * * *"', workflow)
        self.assertIn("(github.event.schedule == '47 * * * *' || github.event.schedule == '*/15 * * * *') && '400' || '800'", workflow)
        self.assertIn("(github.event.schedule == '47 * * * *' || github.event.schedule == '*/15 * * * *') && '30' || '150'", workflow)
        readme = (ROOT / "README.md").read_text()
        self.assertIn("800 + 150", readme)
        self.assertIn("cogodzinny retry", readme)

    def test_scheduled_scans_use_database_lease_instead_of_actions_pending_queue(self):
        workflow = (ROOT / ".github" / "workflows" / "scan.yml").read_text()
        source = (ROOT / "scanner" / "friends_scanner.py").read_text()
        migration = (ROOT / "supabase" / "migrations" / "20260806000300_durable_scan_slot_lease.sql").read_text()
        self.assertNotIn("group: friends-backend", workflow)
        self.assertIn('reservation_rpc = "force_reserve_scan_slot" if OVERRIDE_SCAN_LEASE else "reserve_scan_slot"', source)
        self.assertIn("Pominięto przebieg: inny skan już trwa", source)
        self.assertIn("status in ('queued', 'running')", migration)
        self.assertIn("interval '30 minutes'", migration)

    def test_admin_override_can_recover_a_cancelled_scan_lease(self):
        workflow = (ROOT / ".github" / "workflows" / "scan.yml").read_text()
        source = (ROOT / "scanner" / "friends_scanner.py").read_text()
        migration = (ROOT / "supabase" / "migrations" / "20260820000300_force_scan_lease_recovery.sql").read_text()
        self.assertIn("override_scan_lease:", workflow)
        self.assertIn("OVERRIDE_SCAN_LEASE", workflow)
        self.assertIn('"force_reserve_scan_slot" if OVERRIDE_SCAN_LEASE else "reserve_scan_slot"', source)
        self.assertIn("create or replace function public.force_reserve_scan_slot()", migration)
        self.assertIn("status in ('queued', 'running')", migration)
        self.assertIn("interval '10 minutes'", migration)

    def test_scheduled_scan_exits_successfully_when_database_slot_is_busy(self):
        with patch.object(scanner, "SUPABASE_URL", "https://example.supabase.co"), \
             patch.object(scanner, "SERVICE_KEY", "service-key"), \
             patch.object(scanner, "TG_TOKEN", "telegram-token"), \
             patch.object(scanner, "PROCESS_TELEGRAM_ONLY", False), \
             patch.object(scanner, "RESERVED_RUN_ID", ""), \
             patch.object(scanner, "api", return_value=None) as api_call, \
             patch.object(scanner, "run_reserved_scan") as run_scan:
            scanner.main()
        self.assertEqual([c.args for c in api_call.call_args_list],
                         [("POST", "rpc/reserve_scan_slot"), ("POST", "rpc/google_scan_pause_until")])
        run_scan.assert_not_called()

    def test_google_pause_covers_admin_retry_override_schedule_and_continuation(self):
        until = "2026-12-13T14:25:45+00:00"
        for lease, override, full, retry in [
                ("manual", False, False, True), ("manual", False, True, False),
                ("manual", False, False, False), ("", True, True, False), ("", False, False, False)]:
            with self.subTest(lease=lease, override=override, full=full, retry=retry), \
                    patch.multiple(scanner, SUPABASE_URL="test", SERVICE_KEY="test", TG_TOKEN="test",
                                   PROCESS_TELEGRAM_ONLY=False, RESERVED_RUN_ID=lease,
                                   FULL_QUEUE_SCAN=full, OVERRIDE_SCAN_LEASE=override), \
                    patch.dict(os.environ, {"FAILED_ONLY":str(retry).lower()}), \
                    patch.object(scanner, "api", side_effect=[until, []] if lease else [None, until]) as api, \
                    patch.object(scanner, "run_reserved_scan") as run:
                scanner.main(None if lease else {"standard":10,"first":1})
                run.assert_not_called()
                api.assert_any_call("POST", "rpc/google_scan_pause_until", body={})
                if lease:
                    close = api.call_args.kwargs
                    self.assertEqual(close["params"], {"id":"eq.manual", "status":"eq.queued"})
                    self.assertEqual(close["body"]["status"], "paused")
                else:
                    self.assertEqual(api.call_args_list[0].args[1], "rpc/" + (
                        "force_reserve_scan_slot" if override else "reserve_scan_slot"))

    def test_source_probe_obeys_pause_and_registers_new_block(self):
        from scripts import diagnose_google_source as probe
        with patch.object(scanner, "api", return_value="paused"), patch.object(gflights, "fetch_gf") as fetch:
            probe.main()
            fetch.assert_not_called()
        with patch.object(scanner, "api", side_effect=[None, []]) as api, \
                patch.object(gflights, "fetch_gf", side_effect=gflights.BlockedError("blocked")), \
                patch.object(google_browser, "_close"):
            with self.assertRaises(gflights.BlockedError):
                probe.main()
            self.assertEqual(api.call_args.args, ("POST","scan_runs"))
            self.assertTrue(api.call_args.kwargs["body"]["blocked"])

    def test_scheduled_scan_uses_legacy_reservation_when_lease_migration_is_missing(self):
        calls = []

        def fake_api(method, path, body=None, params=None):
            calls.append((method, path, body, params))
            if path == "rpc/reserve_scan_slot":
                raise RuntimeError("PGRST202: Could not find the function public.reserve_scan_slot")
            if method == "GET" and path == "scan_runs":
                return []
            if method == "POST" and path == "scan_runs":
                return [{"id": "legacy-slot-1"}]
            return []

        with patch.object(scanner, "SUPABASE_URL", "https://example.supabase.co"), \
             patch.object(scanner, "SERVICE_KEY", "service-key"), \
             patch.object(scanner, "TG_TOKEN", "telegram-token"), \
             patch.object(scanner, "PROCESS_TELEGRAM_ONLY", False), \
             patch.object(scanner, "RESERVED_RUN_ID", ""), \
             patch.object(scanner, "api", side_effect=fake_api), \
             patch.object(scanner, "run_reserved_scan") as run_scan:
            scanner.main()

        self.assertIn(("POST", "scan_runs", {"query_count": 0, "status": "queued", "blocked": False}, ANY), calls)
        run_scan.assert_called_once()

    def test_legacy_scan_reservation_understands_timezone_timestamps(self):
        recent = [{
            "id": "active-slot",
            "status": "running",
            "started_at": datetime.now(timezone.utc).isoformat(),
        }]
        with patch.object(scanner, "api", return_value=recent) as api_call:
            self.assertIsNone(scanner.reserve_scan_slot_legacy())
        api_call.assert_called_once()

    def test_legacy_scan_reservation_ignores_abandoned_running_rows(self):
        abandoned = [{
            "id": "abandoned-slot",
            "status": "running",
            "started_at": (datetime.now(timezone.utc) - timedelta(minutes=31)).isoformat(),
        }]
        reserved = [{"id": "replacement-slot"}]
        with patch.object(scanner, "api", side_effect=[abandoned, reserved]) as api_call:
            self.assertEqual(scanner.reserve_scan_slot_legacy(), "replacement-slot")
        self.assertEqual(api_call.call_count, 2)

    def test_startup_failure_closes_a_still_active_scan_reservation(self):
        calls = []

        def fake_api(method, path, body=None, params=None):
            calls.append((method, path, body, params))
            if path == "rpc/reserve_scan_slot":
                return "scan-slot-1"
            return []

        with patch.object(scanner, "SUPABASE_URL", "https://example.supabase.co"), \
             patch.object(scanner, "SERVICE_KEY", "service-key"), \
             patch.object(scanner, "TG_TOKEN", "telegram-token"), \
             patch.object(scanner, "PROCESS_TELEGRAM_ONLY", False), \
             patch.object(scanner, "RESERVED_RUN_ID", ""), \
             patch.object(scanner, "api", side_effect=fake_api), \
             patch.object(scanner, "run_reserved_scan", side_effect=RuntimeError("startup failed")):
            with self.assertRaisesRegex(RuntimeError, "startup failed"):
                scanner.main()

        closing = [call for call in calls if call[0] == "PATCH" and call[1] == "scan_runs"]
        self.assertEqual(len(closing), 1)
        self.assertEqual(closing[0][3]["id"], "eq.scan-slot-1")
        self.assertEqual(closing[0][3]["status"], "in.(queued,running)")
        self.assertEqual(closing[0][2]["status"], "error")

    def test_production_migration_versions_are_unique(self):
        import re
        versions = {}
        for path in (ROOT / "supabase" / "migrations").glob("*.sql"):
            match = re.match(r"^(\d{14})_", path.name)
            if not match:
                continue
            self.assertNotIn(match.group(1), versions, f"Powtórzona wersja migracji: {path.name} i {versions.get(match.group(1))}")
            versions[match.group(1)] = path.name
        migrator = (ROOT / "scripts" / "apply_supabase_migrations.py").read_text()
        self.assertIn("Duplicate migration version", migrator)

    def test_telegram_feedback_has_fast_separate_workflow(self):
        workflow = (ROOT / ".github" / "workflows" / "telegram-feedback.yml").read_text()
        readme = (ROOT / "README.md").read_text()
        deployment = (ROOT / ".github" / "workflows" / "supabase-functions.yml").read_text()
        webhook = (ROOT / "supabase" / "functions" / "telegram-feedback-webhook" / "index.ts").read_text()
        scanner_source = (ROOT / "scanner" / "friends_scanner.py").read_text()
        self.assertIn('cron: "23 * * * *"', workflow)
        self.assertIn("cogodzinny health-check", readme)
        self.assertIn("natychmiast przez webhook", readme)
        self.assertIn('group: friends-telegram-feedback', workflow)
        self.assertNotIn('group: friends-backend', workflow)
        self.assertIn("python scanner/telegram_feedback.py", workflow)
        self.assertIn("telegram-feedback-webhook", deployment)
        self.assertIn("setWebhook", deployment)
        self.assertIn("TELEGRAM_WEBHOOK_SECRET", deployment)
        self.assertEqual(deployment.count("for attempt in 1 2 3"), 3)
        self.assertIn("x-telegram-bot-api-secret-token", webhook)
        self.assertIn(".eq('id', matchId).eq('user_id', connection.data.user_id)", webhook)
        self.assertNotIn("Access-Control-Allow-Origin", webhook)
        self.assertIn("telegram_io.process_link_updates(api, telegram, TG_TOKEN)", scanner_source)
        main_source = scanner_source.split("def main(remaining=None):", 1)[1]
        self.assertNotIn("process_link_updates()", main_source)

    def test_telegram_feedback_polling_is_only_a_webhook_fallback(self):
        with patch.object(telegram_feedback.telegram_io, "telegram", return_value={
            "ok": True, "result": {
                "url": "https://example.supabase.co/functions/v1/telegram-feedback-webhook",
                "last_error_date": 1,
                "last_error_message": "stale error",
                "pending_update_count": 0,
            }
        }), patch.object(telegram_feedback.telegram_io, "process_link_updates") as polling:
            telegram_feedback.main()
        polling.assert_not_called()

        with patch.object(telegram_feedback.telegram_io, "telegram", return_value={
            "ok": True, "result": {"url": ""}
        }), patch.object(telegram_feedback.telegram_io, "process_link_updates") as polling:
            telegram_feedback.main()
        polling.assert_called_once_with()

    def test_telegram_feedback_reports_an_active_delivery_backlog(self):
        with patch.object(telegram_feedback.telegram_io, "telegram", return_value={
            "ok": True, "result": {
                "url": "https://example.supabase.co/functions/v1/telegram-feedback-webhook",
                "last_error_date": 1,
                "last_error_message": "delivery failed",
                "pending_update_count": 2,
            }
        }), patch.object(telegram_feedback.telegram_io, "process_link_updates") as polling:
            with self.assertRaisesRegex(RuntimeError, "delivery failed"):
                telegram_feedback.main()
        polling.assert_not_called()

    def test_telegram_auth_is_origin_limited_and_rate_limited(self):
        source = (ROOT / "supabase" / "functions" / "telegram-auth" / "index.ts").read_text()
        schema = (ROOT / "supabase" / "schema.sql").read_text()
        self.assertNotIn("'Access-Control-Allow-Origin': '*'", source)
        self.assertIn("APP_ORIGIN", source)
        self.assertIn("telegram_auth_attempts", source)
        self.assertIn("corsHeaders, 429", source)
        self.assertIn("create table public.telegram_auth_attempts", schema)
        self.assertIn("revoke all on table public.telegram_auth_attempts", schema)

    def test_global_airport_dataset_is_large_and_contains_common_codes(self):
        import json
        airports = json.loads((ROOT / "site" / "airports.json").read_text())
        self.assertGreater(len(airports), 5000)
        for code in ("POZ", "BKK", "JFK", "LGA", "SYD"):
            self.assertIn(code, airports)

    def test_telegram_smoke_workflow_uses_real_delivery_script(self):
        workflow = (ROOT / ".github" / "workflows" / "telegram-smoke.yml").read_text()
        script = (ROOT / "scanner" / "telegram_smoke.py").read_text()
        self.assertIn("workflow_dispatch", workflow)
        self.assertIn("python scanner/telegram_smoke.py", workflow)
        self.assertIn('telegram_io.telegram("sendMessage"', script)
        self.assertIn('response.get("ok")', script)

    def test_telegram_jobs_do_not_import_google_flights(self):
        feedback = (ROOT / "scanner" / "telegram_feedback.py").read_text()
        smoke = (ROOT / "scanner" / "telegram_smoke.py").read_text()
        helper = (ROOT / "scanner" / "telegram_io.py").read_text()
        self.assertNotIn("friends_scanner", feedback + smoke)
        self.assertNotIn("fast_flights", feedback + smoke + helper)

    def test_admin_is_a_separate_role_gated_app_tab(self):
        html = (ROOT / "site" / "index.html").read_text()
        app_js = (ROOT / "site" / "app.js").read_text()
        self.assertIn('id="radarTab"', html)
        self.assertIn('id="adminTab"', html)
        self.assertIn('id="radarView"', html)
        self.assertIn('id="adminPanel"', html)
        self.assertIn('id="appTabs"', html)
        self.assertEqual(html.count('id="radarTab"'), 1)
        self.assertLess(html.index('id="appTabs"'), html.index('id="appView"'))
        self.assertIn('class="radar-sections"', html)
        self.assertIn('id="alertsSection"', html)
        self.assertIn('id="monitorsSection"', html)
        self.assertLess(html.index('id="alertsSection"'), html.index('id="monitorsSection"'))
        self.assertNotIn('Oferty dopasowane do Twoich zasad.', html)
        self.assertIn('name="monitorCabin"', html)
        self.assertIn('wybierz jedną lub więcej', html)
        self.assertIn('Array.isArray(relation)', app_js)
        self.assertIn('offer.route || !offer.travel_date', app_js)
        self.assertIn('show("adminTab", profile.role === "admin")', app_js)
        self.assertIn('profile?.role === "admin"', app_js)
        self.assertIn('show("adminView", adminVisible)', app_js)

    def test_admin_can_trigger_a_protected_manual_scan(self):
        html = (ROOT / "site" / "index.html").read_text()
        app_js = (ROOT / "site" / "app.js").read_text()
        function = (ROOT / "supabase" / "functions" / "admin-scan" / "index.ts").read_text()
        workflow = (ROOT / ".github" / "workflows" / "scan.yml").read_text()
        self.assertIn('id="scanDueButton"', html)
        self.assertIn('id="scanFullButton"', html)
        self.assertIn('id="scanNowMessage"', html)
        self.assertIn('requestImmediateScan', app_js)
        self.assertIn("functions/v1/admin-scan", app_js)
        self.assertIn("profile?.role !== 'admin'", function)
        self.assertIn("profile?.status !== 'active'", function)
        self.assertIn("GITHUB_ACTIONS_TOKEN", function)
        self.assertIn("/actions/workflows/${workflow}/dispatches", function)
        self.assertIn("reserve_scan_slot", function)
        self.assertIn("reserved_run_id", function)
        self.assertIn("full_queue_scan", function)
        self.assertIn("run_id: reservedRun", function)
        self.assertNotIn("'Access-Control-Allow-Origin': '*'", function)
        self.assertIn("workflow_dispatch", workflow)
        self.assertIn("reserved_run_id:", workflow)
        self.assertIn("FORCE_SCAN", workflow)
        self.assertIn("FULL_QUEUE_SCAN", workflow)

    def test_supabase_functions_have_a_pinned_deployment_workflow(self):
        workflow = (ROOT / ".github" / "workflows" / "supabase-functions.yml").read_text()
        readme = (ROOT / "README.md").read_text()
        self.assertIn('"supabase/functions/**"', workflow)
        self.assertIn("SUPABASE_ACCESS_TOKEN", workflow)
        self.assertIn("SUPABASE_PROJECT_REF", workflow)
        self.assertIn("functions deploy telegram-auth", workflow)
        self.assertIn("functions deploy admin-scan", workflow)
        self.assertIn("SUPABASE_ACCESS_TOKEN", readme)

    def test_round_trip_and_scan_limits_are_consistent_across_layers(self):
        app = (ROOT / "site" / "app.js").read_text()
        scanner_source = (ROOT / "scanner" / "friends_scanner.py").read_text()
        schema = (ROOT / "supabase" / "schema.sql").read_text()
        migration = (ROOT / "supabase" / "migrations" / "20261220000100_monitor_combination_limit.sql").read_text()
        self.assertIn("MAX_MONITOR_COMBINATIONS = 200", scanner_source)
        self.assertIn("MAX_MONITOR_COMBINATIONS = 200", app)
        for sql in (schema, migration):
            self.assertIn("combination_count > 200", sql)
            self.assertIn("desired_count > 200", sql)
            self.assertIn("validate_monitor_resume", sql)
        self.assertIn("return_to_date <= from_date", schema)
        self.assertIn("return_to_date <= from_date", migration)
        self.assertIn("valid_round_trip_pair_count", schema)
        self.assertIn("valid_round_trip_pair_count", migration)

    def test_frontend_bumps_script_cache_after_markup_change(self):
        html = (ROOT / "site" / "index.html").read_text()
        self.assertIn('app.js?v=20261220-1', html)
        self.assertIn('styles.css?v=20261219-3', html)

    def test_frontend_uses_bounded_owner_scoped_history_rpc(self):
        app = (ROOT / "site" / "app.js").read_text()
        self.assertIn('rpc("offer_price_history_for_user"', app)
        self.assertIn("at most 30 rows per offer", app)
        migration = (ROOT / "supabase" / "migrations" / "20260803000100_final_audit_hardening.sql").read_text()
        self.assertIn("offer_price_history_for_user", migration)
        self.assertIn("row_number <= 30", (ROOT / "supabase" / "migrations" / "20260804000600_scan_alert_policy_history.sql").read_text())

    def test_latest_migration_invalidates_old_matches_after_filter_edits(self):
        migration = (ROOT / "supabase" / "migrations" / "20260803000200_monitor_consistency_and_access.sql").read_text()
        schema = (ROOT / "supabase" / "schema.sql").read_text()
        self.assertIn("hide_monitor_matches_on_filter_change", migration)
        self.assertIn("after update of filters on public.monitors", migration)
        self.assertIn("set visible = false", migration)
        self.assertIn("and match.visible", migration)
        self.assertIn("public.match_within_monitor_budget(match.id)", migration)
        self.assertIn("hide_monitor_matches_on_filter_change", schema)

    def test_filter_edits_keep_matches_that_still_fit_the_new_monitor(self):
        migration = (ROOT / "supabase" / "migrations" / "20260804000600_scan_alert_policy_history.sql").read_text()
        schema = (ROOT / "supabase" / "schema.sql").read_text()
        for source in (migration, schema):
            self.assertIn("offer_matches_monitor_filters", source)
            self.assertIn("matches.visible is distinct from decision.still_matches", source)
        for field in ("offer.origin", "offer.destination", "offer.travel_date"):
            self.assertIn(field, schema)
        self.assertNotIn(
            "where monitor_id = new.id\n      and visible;",
            migration,
        )

    def test_filter_change_baseline_is_persisted_and_updated_by_trigger(self):
        migration = (ROOT / "supabase" / "migrations" / "20260805000200_filter_change_baseline.sql").read_text()
        schema = (ROOT / "supabase" / "schema.sql").read_text()
        for source in (migration, schema):
            self.assertIn("filters_changed_at", source)
            self.assertIn("mark_monitor_filters_changed", source)
        self.assertIn('filter_baseline = monitor.get("filters_changed_at")', (ROOT / "scanner" / "friends_scanner.py").read_text())
        self.assertIn('offer_seen_after_filter_change(old_offer, filter_baseline)', (ROOT / "scanner" / "friends_scanner.py").read_text())

    def test_round_trip_server_results_cannot_be_marked_purchase_verified(self):
        source = (ROOT / "scanner" / "gflights.py").read_text()
        scanner_source = (ROOT / "scanner" / "friends_scanner.py").read_text()
        self.assertIn('"purchase_link_verified": bool(fl.get("purchase_link_verified", False))', source)
        self.assertIn('source_is_google', scanner_source)
        self.assertNotIn('not allow_unverified and flight.get("purchase_link_verified")', scanner_source)

    def test_google_one_way_without_purchase_link_can_send_telegram_alert(self):
        match = {"id": "match-unverified", "stars": 5, "last_notified_price": None,
                 "telegram_eligible": True, "new_airline": True}
        offer = {"price_pln": 3500, "tags": [], "route": "POZ → BKK",
                 "cabin": "BUSINESS", "airline_name": "Qatar Airways",
                 "travel_date": "2026-09-02", "link": "https://www.google.com/travel/flights",
                 "raw": {"purchase_link_verified": False}}
        monitor = {"id": "monitor-unverified", "user_id": "user-1",
                   "filters": {"budget_pln": 5000}, "telegram_rules": {"drop_percent": 10}}
        with patch.object(scanner, "api") as api:
            self.assertTrue(scanner.send_due_alert(match, offer, monitor, {"chat_id": "123"}))
        api.assert_called_once()

    def test_google_candidate_can_alert_without_browser_purchase_verification(self):
        monitor = {"id": "monitor-verify", "user_id": "user-1",
                   "filters": {"budget_pln": 5000, "max_duration_h": 24, "max_stops": 1},
                   "telegram_rules": {"drop_percent": 10}}
        task = {"origin": "POZ", "dest": "BKK", "date": "2026-09-02", "cabin": "business"}
        flight = {"airline": "QR", "airline_name": "Qatar Airways", "price_pln": 4000,
                  "duration_h": 14, "stops": 1, "departure": "10:00",
                  "purchase_link_verified": False}
        saved_match = {}

        def fake_api(method, path, body=None, params=None):
            if method == "POST" and path == "flight_offers":
                return [{"id": "offer-verify", **body}]
            if method == "POST" and path == "user_matches":
                saved_match.update(body)
                return [{"id": "match-verify", **body}]
            if method == "GET" and path == "telegram_connections":
                return [{"chat_id": "123"}]
            if method == "POST" and path == "telegram_outbox":
                return [{"id": "queued"}]
            return []

        with patch.object(scanner, "api", side_effect=fake_api), \
             patch.object(scanner.gflights, "verify_purchase_links") as verify, \
             patch.object(scanner, "telegram", return_value={"ok": True}):
            added, sent = scanner.process_candidate(monitor, task, flight, previous=[])
        self.assertEqual((added, sent), (1, 1))
        self.assertTrue(saved_match["telegram_eligible"])
        verify.assert_not_called()

    def test_rendered_google_duration_can_recover_a_fare_rejected_by_server_payload(self):
        monitor = {"id": "monitor-duration-recovery", "user_id": "user-1",
                   "filters": {"budget_pln": 2000, "max_duration_h": 20, "max_stops": 1},
                   "telegram_rules": {"drop_percent": 10}}
        task = {"origin": "WAW", "dest": "BKK", "date": "2026-10-27", "cabin": "economy"}
        # The server payload has the right fare but an overestimated elapsed
        # time. Google’s rendered card corrects it to 13 h 35 min.
        flight = {"airline": "G9", "airline_name": "Air Arabia", "price_pln": 1303,
                  "duration_h": 22.7, "stops": 1, "departure": "11:45 – 10:25",
                  "purchase_link_verified": False}
        verified = {**flight, "duration_h": 13.58, "outbound_duration_h": 13.58,
                    "link": "https://www.google.com/travel/flights/booking?selected=air-arabia",
                    "purchase_link_verified": True}
        saved_match = {}

        def fake_api(method, path, body=None, params=None):
            if method == "POST" and path == "flight_offers":
                return [{"id": "offer-duration-recovery", **body}]
            if method == "POST" and path == "user_matches":
                saved_match.update(body)
                return [{"id": "match-duration-recovery", **body}]
            if method == "GET" and path == "telegram_connections":
                return [{"chat_id": "123"}]
            if method == "POST" and path == "telegram_outbox":
                return [{"id": "queued"}]
            return []

        with patch.object(scanner, "api", side_effect=fake_api), \
             patch.object(scanner.gflights, "verify_purchase_links", return_value=[verified]) as verify, \
             patch.object(scanner, "telegram", return_value={"ok": True}):
            added, sent = scanner.process_candidate(monitor, task, flight, previous=[])
        self.assertEqual((added, sent), (1, 1))
        self.assertEqual(saved_match["telegram_eligible"], True)
        verify.assert_called_once_with("WAW", "BKK", "2026-10-27", seat="economy", return_date=None)

    def test_purchase_verification_is_shown_as_pending_in_schema_and_panel(self):
        schema = (ROOT / "supabase" / "schema.sql").read_text()
        migration = (ROOT / "supabase" / "migrations" / "20260804000200_purchase_verification.sql").read_text()
        app = (ROOT / "site" / "app.js").read_text()
        self.assertIn("pending_verification", schema)
        self.assertIn("pending_verification", migration)
        self.assertIn('o.verification_status === "pending_verification"', app)

    def test_default_offer_view_requires_full_verification(self):
        app = (ROOT / "site" / "app.js").read_text()
        migration = (ROOT / "supabase" / "migrations" / "20260806000100_strict_current_offer_filter.sql").read_text()
        self.assertIn('offer.verification_status === "verified" && Date.parse(offer.last_seen_at)', app)
        self.assertIn('freshness === "fresh" && !verified', app)
        self.assertIn("p_freshness = 'fresh' and offer.verification_status = 'verified'", migration)

    def test_historical_one_way_google_fares_are_restored_to_current_view(self):
        migration = (ROOT / "supabase/migrations/20260820000100_google_one_way_visibility.sql").read_text()
        self.assertIn("trip_type = 'one_way'", migration)
        self.assertIn("lower(coalesce(source, '')) like '%google%'", migration)
        self.assertIn("verification_status = 'verified'", migration)
        self.assertIn("where tag <> to_jsonb('Do potwierdzenia'::text)", migration)

    def test_restored_google_fares_are_reconciled_to_active_monitors(self):
        migration = (ROOT / "supabase/migrations/20260820000200_reconcile_google_fares.sql").read_text()
        self.assertIn("select id from public.monitors where status = 'active'", migration)
        self.assertIn("perform public.reconcile_monitor_offers(monitor_row.id)", migration)

    def test_scan_reconciles_newly_saved_offers_after_source_processing(self):
        scanner_source = (ROOT / "scanner" / "friends_scanner.py").read_text()
        self.assertIn("def reconcile_active_monitor_offers(monitors, preference_cache):", scanner_source)
        source_pass = scanner_source.index("def reconcile_active_monitor_offers(monitors, preference_cache):")
        delivery_pass = scanner_source.index("telegram_delivery.deliver_pending()")
        self.assertLess(source_pass, delivery_pass)
        self.assertIn("reconcile_active_monitor_offers(\n            active, preference_cache", scanner_source)

    def test_admin_can_run_bounded_monitor_diagnostics_without_google(self):
        workflow = (ROOT / ".github/workflows/scan.yml").read_text()
        diagnostics = (ROOT / "scanner/diagnose_state.py").read_text()
        self.assertIn("diagnose_only:", workflow)
        self.assertIn("if: ${{ inputs.diagnose_only == true }}", workflow)
        self.assertIn("python scanner/diagnose_state.py", workflow)
        self.assertIn("if: ${{ inputs.diagnose_only != true && inputs.source_probe != true }}", workflow)
        self.assertIn("monitor_scan_items", diagnostics)
        self.assertIn("flight_offers(route,origin,destination", diagnostics)

    def test_google_card_accepts_accented_currency(self):
        label = "From 8498 Polish złotys. 1 stop flight with flydubai. Leaves Warsaw at 8:30 PM and arrives at Colombo at 4:20 PM. Total duration 15 hr 20 min. Select flight"
        self.assertEqual(google_browser.parse_card_label(label)["price_pln"], 8498)

    def test_rendered_first_skips_the_unreliable_lightweight_request(self):
        flight = {"airline_name": "Finnair", "price_pln": 2500, "duration_h": 15, "stops": 1}
        with patch.dict(gflights.os.environ, {"GOOGLE_RENDERED_FIRST": "true"}), \
             patch.object(gflights, "_fetch_server") as lightweight, \
             patch.object(google_browser, "fetch_rendered", return_value=[flight]):
            _, flights = gflights.fetch_gf("WAW", "CMB", "2027-01-30", "business")
        lightweight.assert_not_called()
        self.assertEqual(flights[0]["price_pln"], 2500)
        self.assertFalse(flights[0]["purchase_link_verified"])

    def test_only_explicitly_unpriced_cards_are_a_valid_empty_result(self):
        page = type("Page", (), {"wait_for_timeout": lambda self, ms: None})()
        with patch.object(google_browser, "_card_labels", return_value=["Total price is unavailable. Select flight"]), \
             patch.object(google_browser, "_visible_body_text", return_value="Search results"), \
             patch.object(google_browser.time, "monotonic", side_effect=[0, 0, 26]):
            with self.assertRaises(google_browser.BrowserNoFlightsError):
                google_browser._wait_for_cards(page)

    def test_google_waits_for_skeleton_cards_to_receive_their_price(self):
        label = "From 8498 Polish zlotys. 1 stop flight with flydubai. Leaves Warsaw at 8:30 PM and arrives at Colombo at 4:20 PM. Total duration 15 hr 20 min. Select flight"
        page = type("Page", (), {"wait_for_timeout": lambda self, ms: None})()
        with patch.object(google_browser, "_card_labels", side_effect=[["Select flight"], [label]]), \
             patch.object(google_browser, "_visible_body_text", return_value="Loading results"):
            self.assertEqual(google_browser._wait_for_cards(page), [label])
        with patch.object(google_browser, "_card_labels", side_effect=[[], [label]]), \
             patch.object(google_browser, "_visible_body_text", return_value="No results returned. Oops, something went wrong. Reload"):
            self.assertEqual(google_browser._wait_for_cards(page), [label])

    def test_manila_search_prefers_mnl_and_repairs_the_affected_monitor(self):
        app = (ROOT / "site/app.js").read_text()
        scanner_source = (ROOT / "scanner/friends_scanner.py").read_text()
        migration = (ROOT / "supabase/migrations/20260821000100_repair_manila_airport.sql").read_text()
        workflow = (ROOT / ".github/workflows/scan.yml").read_text()
        self.assertIn('MNL: "Manila", MXA: "Manila, Arkansas"', app)
        self.assertIn('"MNL": "Manila"', scanner_source)
        self.assertIn("when upper(value) = 'MXA' then 'MNL'", migration)
        self.assertIn("lower(trim(monitor.name)) = 'filipiny'", migration)
        self.assertIn("TARGET_MONITOR_NAME", scanner_source)
        self.assertIn("target_monitor_name:", workflow)

    def test_telegram_auth_requires_invite_only_for_new_profiles(self):
        source = (ROOT / "supabase" / "functions" / "telegram-auth" / "index.ts").read_text()
        app = (ROOT / "site" / "app.js").read_text()
        self.assertIn("invite_token", source)
        self.assertIn("from('invites')", source)
        self.assertIn("Do pierwszego logowania potrzebujesz ważnego zaproszenia", source)
        self.assertIn("new URLSearchParams(location.search).get(\"invite\")", app)
        self.assertNotIn("admin.auth.admin.listUsers", source)

    def test_round_trip_estimate_uses_the_same_pair_formula_on_the_frontend(self):
        app = (ROOT / "site" / "app.js").read_text()
        self.assertIn("function validRoundTripPairCount", app)
        self.assertIn("validRoundTripPairCount(from, to, returnFrom, returnTo)", app)
        self.assertIn("const pairCount = trip === \"round_trip\"", app)

    def test_partial_scan_is_recorded_without_false_workflow_failure(self):
        source = (ROOT / "scanner" / "friends_scanner.py").read_text()
        self.assertIn('"partial" if task_errors or source_degraded', source)
        self.assertIn('if final_status == "partial":', source)
        self.assertIn("pozostałe pozycje pozostają w kolejce", source)
        self.assertNotIn("raise ScanPartialRun", source)

    def test_readme_matches_current_partial_and_purchase_link_policy(self):
        readme = (ROOT / "README.md").read_text()
        self.assertIn("Alert nie wymaga przejścia do ekranu płatności", readme)
        self.assertIn("kończy workflow poprawnie", readme)
        self.assertNotIn("zwraca niezerowy status procesu", readme)

    def test_migrations_have_an_automatic_deployment_workflow(self):
        workflow = (ROOT / ".github" / "workflows" / "supabase-migrations.yml").read_text()
        self.assertIn('"supabase/migrations/**"', workflow)
        self.assertIn('"scanner/friends_scanner.py"', workflow)
        self.assertIn('cron: "7 */6 * * *"', workflow)
        self.assertIn("SUPABASE_ACCESS_TOKEN", workflow)
        self.assertIn("SUPABASE_DB_PASSWORD", workflow)
        self.assertIn("scripts/apply_supabase_migrations.py", workflow)
        self.assertIn("postgresql-client", workflow)
        script = (ROOT / "scripts" / "apply_supabase_migrations.py").read_text()
        migration = (ROOT / "supabase" / "migrations" / "20260803000300_valid_round_trip_pair_limit.sql").read_text()
        self.assertIn("supabase_migrations.schema_migrations", script)
        self.assertIn("on conflict (version) do nothing", script)
        self.assertIn("run_direct_sql", script)
        self.assertIn("Management API unavailable", script)
        self.assertIn("pooler.supabase.com", script)
        self.assertIn("PGSSLMODE", script)
        self.assertIn("missing_migration_ledger", script)
        self.assertIn("create schema if not exists supabase_migrations", migration)
        self.assertIn('"port": "5432"', script)

    def test_frontend_handles_invalid_invite_and_friendly_scan_statuses(self):
        app = (ROOT / "site" / "app.js").read_text()
        self.assertIn("Link zaproszenia jest nieprawidłowy", app)
        self.assertIn("SCAN_STATUS_LABELS", app)
        self.assertIn("Pokaż szczegóły techniczne", app)

    def test_frontend_has_frame_escape_guard(self):
        app = (ROOT / "site" / "app.js").read_text()
        self.assertIn("window.top !== window.self", app)

    def test_frontend_date_picker_has_forward_only_constraints(self):
        app = (ROOT / "site" / "app.js").read_text()
        self.assertIn("from.min = today", app)
        self.assertIn("to.min = from.value", app)
        self.assertIn("returnFrom.min = minimumReturn", app)
        self.assertIn("returnTo.min = returnFrom.value || minimumReturn", app)
        self.assertNotIn("returnFrom > to", app)

    def test_admin_user_actions_are_compact(self):
        styles = (ROOT / "site" / "styles.css").read_text()
        self.assertIn(".user-row .secondary,.user-row .danger", styles)
        self.assertIn("font-size:12px", styles)

    def test_dark_theme_keeps_monitor_date_picker_visible(self):
        styles = (ROOT / "site" / "styles.css").read_text()
        app = (ROOT / "site" / "app.js").read_text()
        self.assertIn('body.dark input[type="date"]{position:relative;cursor:pointer;color-scheme:dark;background-image', styles)
        self.assertIn('body.dark input[type="date"]::-webkit-calendar-picker-indicator', styles)
        self.assertIn("background-image:url(\"data:image/svg+xml", styles)
        self.assertIn("right:0;top:0;width:46px;height:100%", styles)
        self.assertIn("opacity:0", styles)
        self.assertIn("function setupDatePickers()", app)
        self.assertIn('input.showPicker();', app)
        self.assertIn('setupDatePickers();', app)

    def test_quality_features_are_wired_across_scanner_database_and_panel(self):
        app = (ROOT / "site" / "app.js").read_text()
        scanner_source = (ROOT / "scanner" / "friends_scanner.py").read_text()
        migration = (ROOT / "supabase" / "migrations" / "20260802000300_quality_history_mutes.sql").read_text()
        self.assertIn("offer_price_history", app)
        self.assertIn("offer_price_history", scanner_source)
        self.assertIn("mark_stale_offers", scanner_source)
        self.assertIn("offer_price_history", migration)
        self.assertIn("scanHistory", (ROOT / "site" / "index.html").read_text())

    def test_bounded_retention_cleanup_is_wired(self):
        migration = (ROOT / "supabase" / "migrations" / "20260802000400_reliability_retention.sql").read_text()
        workflow = (ROOT / ".github" / "workflows" / "cleanup.yml").read_text()
        cleanup = (ROOT / "scanner" / "cleanup.py").read_text()
        self.assertIn("row_number() over (partition by offer_id", migration)
        self.assertIn("interval '30 days'", migration)
        self.assertIn("cleanup_retention", migration)
        self.assertIn("python scanner/cleanup.py", workflow)
        self.assertIn("rpc/cleanup_retention", cleanup)

    def test_stale_offer_cleanup_skips_legacy_schema_without_repeating_http_400(self):
        previous = scanner.STALE_SCHEMA_SUPPORTED
        scanner.STALE_SCHEMA_SUPPORTED = None
        error = urllib.error.HTTPError("https://supabase.test", 400, "missing column", {}, None)
        try:
            with patch.object(scanner, "api", side_effect=error) as api:
                scanner.mark_stale_offers()
                scanner.mark_stale_offers()
            self.assertEqual(api.call_count, 1)
            self.assertFalse(scanner.STALE_SCHEMA_SUPPORTED)
        finally:
            scanner.STALE_SCHEMA_SUPPORTED = previous

    def test_stale_marking_requires_a_complete_healthy_google_scan(self):
        healthy = dict(
            selected_tasks=3, total_tasks=3, executed_tasks=3,
            successful_google_tasks=3, failed_google_tasks=0,
            blocked=False, source_degraded=False,
            source_capacity_reached=False, runtime_limit_reached=False,
            sync_errors=[], task_errors=[],
        )
        self.assertTrue(scanner.can_mark_stale_after_scan(**healthy))
        for field, value in {
            "selected_tasks": 2,
            "executed_tasks": 2,
            "successful_google_tasks": 2,
            "failed_google_tasks": 1,
            "blocked": True,
            "source_degraded": True,
            "source_capacity_reached": True,
            "runtime_limit_reached": True,
            "sync_errors": ["queue error"],
            "task_errors": ["write error"],
        }.items():
            broken = dict(healthy)
            broken[field] = value
            self.assertFalse(scanner.can_mark_stale_after_scan(**broken), field)

    def test_stale_marking_rejects_a_partial_global_queue(self):
        self.assertFalse(scanner.can_mark_stale_after_scan(
            selected_tasks=3, total_tasks=8, executed_tasks=3,
            successful_google_tasks=3, failed_google_tasks=0,
            blocked=False, source_degraded=False,
            source_capacity_reached=False, runtime_limit_reached=False,
            sync_errors=[], task_errors=[]))

    def test_latest_retention_removes_old_details_after_durable_aggregation(self):
        migration = (ROOT / "supabase" / "migrations" / "20260802000600_durable_preferences.sql").read_text()
        cleanup = migration.split("-- Detailed past results are disposable", 1)[1]
        self.assertIn("delete from public.user_matches", cleanup)
        self.assertIn("offer.travel_date < current_date - 7", cleanup)
        self.assertNotIn("match.feedback is null", cleanup)
        self.assertNotIn("saved_feedback.match_id = match.id", cleanup)
        self.assertIn("'matches_deleted', matches_deleted", cleanup)

    def test_feedback_is_aggregated_into_a_durable_cross_monitor_profile(self):
        migration = (ROOT / "supabase" / "migrations" / "20260802000600_durable_preferences.sql").read_text()
        scanner_source = (ROOT / "scanner" / "friends_scanner.py").read_text()
        self.assertIn("create table if not exists public.user_preference_signals", migration)
        self.assertIn("capture_feedback_preference", migration)
        self.assertIn("Existing reactions become part of the durable profile", migration)
        self.assertIn("preference_signals_owner_read", migration)
        self.assertIn("Detailed past results are disposable", migration)
        self.assertIn("offer.travel_date < current_date - 7", migration)
        self.assertIn("on conflict (user_id, dimension, value, cabin) do nothing", migration)
        self.assertIn('fetch_all_rows("user_preference_signals"', scanner_source)

    def test_preference_integrity_migration_repairs_saturated_scores(self):
        migration = (ROOT / "supabase" / "migrations" / "20260802000700_preference_integrity.sql").read_text()
        self.assertIn("preference_signal_score", migration)
        self.assertIn("positive_count + positive_delta", migration)
        self.assertIn("negative_count + negative_delta", migration)
        self.assertIn("where score is distinct from public.preference_signal_score", migration)

    def test_atomic_queue_migration_is_idempotent_and_private(self):
        migration = (ROOT / "supabase" / "migrations" / "20260802000800_atomic_scan_queue.sql").read_text()
        self.assertIn("pg_advisory_xact_lock", migration)
        self.assertIn("on conflict do nothing", migration)
        self.assertIn("return_date is not distinct from", migration)
        self.assertIn("revoke all on function public.sync_monitor_scan_items", migration)
        self.assertIn("grant execute on function public.sync_monitor_scan_items(uuid, jsonb) to service_role", migration)

    def test_durable_queue_integrity_migration_drops_truncated_constraint(self):
        migration = (ROOT / "supabase" / "migrations" / "20260805000100_durable_queue_integrity.sql").read_text()
        self.assertIn("pg_constraint", migration)
        self.assertIn("monitor_scan_items_monitor_id_origin_destination_travel_dat_key", migration)
        self.assertIn("return_date, cabin", migration)
        self.assertIn("Niepełna kolejka monitora", migration)
        self.assertIn("coverage_percent", migration)

    def test_scan_history_distinguishes_due_queries_from_stored_queue_rows(self):
        scanner_source = (ROOT / "scanner" / "friends_scanner.py").read_text()
        app = (ROOT / "site" / "app.js").read_text()
        schema = (ROOT / "supabase" / "schema.sql").read_text()
        migration = (ROOT / "supabase" / "migrations" / "20260805000600_scan_queue_metrics.sql").read_text()
        self.assertIn("fetch_scan_queue_summary", scanner_source)
        self.assertIn("due_item_count", app)
        self.assertIn("total_queue_count", schema)
        self.assertIn("scan_queue_summary", migration)

    def test_admin_warns_when_scheduled_scans_are_overdue(self):
        app = (ROOT / "site" / "app.js").read_text()
        styles = (ROOT / "site" / "styles.css").read_text()
        self.assertIn("age > 480", app)
        self.assertIn("Od ponad 8 godzin nie zakończono skanu", app)
        self.assertIn("age > 95", app)
        self.assertIn("scan-health-warning", styles)

    def test_source_structure_errors_are_not_reported_as_google_blocks(self):
        source = (ROOT / "scanner" / "friends_scanner.py").read_text()
        self.assertIn("source_degraded = True", source)
        self.assertIn('"partial" if task_errors or source_degraded', source)
        self.assertIn('scanner_warning("google_unavailable"', source)
        self.assertIn('except (gflights.SourceParseError, OSError)', source)

    def test_frontend_and_scanner_have_legacy_database_fallbacks(self):
        app = (ROOT / "site" / "app.js").read_text()
        scanner_source = (ROOT / "scanner" / "friends_scanner.py").read_text()
        self.assertIn("Compatibility with databases", app)
        self.assertIn("legacy_payload.pop(\"verification_status\"", scanner_source)

    def test_telegram_bootstrap_password_fits_bcrypt_limit(self):
        source = (ROOT / "supabase" / "functions" / "telegram-auth" / "index.ts").read_text()
        self.assertEqual(source.count("crypto.randomUUID().replaceAll('-', '')"), 2)
        password_bytes = 32 * 2 + len("A9!")
        self.assertEqual(password_bytes, 67)
        self.assertLessEqual(password_bytes, 72)

    def test_github_actions_are_pinned_to_full_commit_hashes(self):
        import re
        workflows = "\n".join(path.read_text() for path in (ROOT / ".github" / "workflows").glob("*.yml"))
        action_refs = re.findall(r"uses:\s*[^\s@]+@([^\s#]+)", workflows)
        self.assertTrue(action_refs)
        self.assertTrue(all(re.fullmatch(r"[0-9a-f]{40}", ref) for ref in action_refs))

    def test_database_policies_are_limited_to_authenticated_users(self):
        schema = (ROOT / "supabase" / "schema.sql").read_text()
        policies = [line for line in schema.splitlines() if line.startswith("create policy ")]
        self.assertTrue(policies)
        self.assertTrue(all(" to authenticated " in line for line in policies))
        self.assertIn("where x.value !~ '^[A-Z]{3}$'", schema)
        self.assertIn("new.filters ? 'cabins'", schema)
        self.assertIn("jsonb_array_length(new.filters -> 'cabins') > 4", schema)


if __name__ == "__main__":
    unittest.main()
