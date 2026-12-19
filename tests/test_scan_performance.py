"""Offline fixtures: no network, real delays or Telegram messages."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scanner"))
import friends_scanner as scanner
import google_browser as browser


OUT = ("From 1400 Polish zlotys. 1 stop flight with LOT. Leaves Warsaw at 8:30 PM "
       "and arrives at Paris at 4:20 PM. Total duration 15 hr 20 min. Select flight")
BACK = OUT.replace("Warsaw", "X").replace("Paris", "Warsaw").replace("X", "Paris").replace("1400", "1600")
TASK = dict(origin="WAW", dest="BKK", date="2027-01-30", cabin="economy")
MONITORS = [{"filters": dict(budget_pln=b, max_stops=1)} for b in (1000, 2000)]


def fares(n):
    return [dict(rendered_card=True, airline="LO", airline_name="LOT", price_pln=1300+i,
                 duration_h=14, stops=1, departure=str(i)) for i in range(n)]


def store(method, path, body=None, **kwargs):
    if path == "rpc/save_radar_fares":
        return [dict(r, id=r["fingerprint"]) for r in reversed(body["p_fares"])]
    if path == "flight_offers":
        return [dict(body, id=body["fingerprint"])]
    if path == "offer_price_history":
        return []
    raise AssertionError(path)


class Page:
    url = "https://example.test/out"
    elapsed = 0
    visits = 0
    busy = False

    def goto(self, url, **kwargs):
        self.visits += 1
        self.url = url

    def wait_for_timeout(self, ms):
        self.elapsed += ms

    def locator(self, *args):
        return self

    def count(self):
        return int(self.busy)

    def get_by_role(self, *args, **kwargs):
        return self

    def wait_for(self, timeout):
        pass

    def click_card(self, page, label):
        page.url = "https://example.test/return"
        return True


def error_screen(module):
    page = Page()
    with patch.object(module, "_QUERY_COUNT", 0), patch.object(module, "_dismiss_consent"), \
            patch.object(module, "_visible_body_text", return_value="something went wrong. reload"), \
            patch.object(module, "_card_labels", return_value=[]), \
            patch.object(module.time, "monotonic", lambda: page.elapsed / 1000):
        try:
            module._load_cards(page, page.url)
        except module.BrowserParseError:
            return page.visits, page.elapsed
        raise AssertionError("Error page accepted as a result")


class PerformanceTests(unittest.TestCase):
    def test_recovery_probe_one_full_wait_no_duplicate_or_fake_no_flights(self):
        page = Page()
        with patch.object(browser, "_QUERY_COUNT", 0), patch.object(browser, "_dismiss_consent"), \
                patch.object(browser, "_page", return_value=page), \
                patch.object(browser, "_visible_body_text", return_value="loading private text"), \
                patch.object(browser, "_card_labels", return_value=[]), \
                patch.dict(scanner.os.environ, {"GOOGLE_RENDERED_FIRST":"true"}), \
                patch.object(browser.time, "monotonic", lambda: page.elapsed / 1000):
            with self.assertRaises(scanner.gflights.EmptyResultsPage) as exc:
                scanner.fetch_task(dict(TASK, probe=True))
            self.assertNotIn("private", str(exc.exception))
            self.assertEqual(page.visits, 1)
            self.assertEqual(page.elapsed, 25000)

    def test_partial_http_200_shell_does_not_hide_throttled_flight_results(self):
        response = Mock(status=429, url="https://www.google.com/travel/flights/data?private=1")
        response.request.resource_type = "xhr"
        self.assertEqual(browser._response_block(response), "http_429_xhr")
        response.request.resource_type = "image"
        self.assertIsNone(browser._response_block(response))
        response.request.resource_type = "fetch"
        response.url = "https://www.google.com/log"
        self.assertIsNone(browser._response_block(response))
        page = Page()
        page._radar_block = "http_429_xhr"
        with patch.object(browser, "_PAGE", page), self.assertRaises(browser.BrowserBlockedError):
            browser._load_cards(page, page.url)
        self.assertEqual(page.visits, 0)

    def test_http_200_access_page_stops_without_a_retry_or_an_empty_result(self):
        page = Page()
        url = "https://www.google.com/travel/flights/unsupported?opaque=not-for-logs"
        with patch.object(browser, "_QUERY_COUNT", 0), patch.object(browser, "_dismiss_consent") as consent:
            with self.assertRaisesRegex(browser.BrowserBlockedError, "unsupported") as result:
                browser._load_cards(page, url)
        consent.assert_not_called()
        self.assertEqual(page.visits, 1)
        self.assertNotIn("not-for-logs", str(result.exception))

    def test_consent_reject_waits_for_google_flights_redirect(self):
        page = Page()
        page.url = "https://consent.google.com/c/o"
        opt_out = Mock()
        opt_out.count.return_value = 1
        page.get_by_role = Mock(return_value=opt_out)
        page.wait_for_url = Mock()
        with patch.object(browser, "_visible_body_text", return_value=""):
            self.assertTrue(browser._dismiss_consent(page))
        page.get_by_role.assert_called_once_with("button", name="Reject all", exact=True)
        opt_out.first.click.assert_called_once()
        self.assertTrue(page.wait_for_url.call_args.args[0].search("https://www.google.com/travel/flights"))
        self.assertFalse(page.wait_for_url.call_args.args[0].search(page.url))

    def test_blank_pages_stop_after_two_full_waits_not_as_empty_fares(self):
        page = Page()
        with patch.object(browser, "_QUERY_COUNT", 0), patch.object(browser, "_dismiss_consent"), \
                patch.object(browser, "_visible_body_text", return_value="searching"), \
                patch.object(browser, "_card_labels", return_value=[]), \
                patch.object(browser.time, "monotonic", lambda: page.elapsed / 1000):
            with self.assertRaises(browser.BrowserMissingCardsError):
                browser._load_cards(page, page.url)
        self.assertEqual(page.visits, 2)
        self.assertGreaterEqual(page.elapsed, 50000)

    def test_flight_name_can_be_exposed_via_aria_labelledby(self):
        class Locator:
            def count(self): return 0
            def evaluate_all(self, _): return []

        class NameLocator(Locator):
            def evaluate_all(self, expression):
                assert "getElementById" in expression
                return [OUT, OUT]

        page = Page()
        page.get_by_role = lambda *_a, **_kw: Locator()
        page.locator = lambda selector: NameLocator() if "aria-labelledby" in selector else Locator()
        self.assertEqual(browser._card_labels(page), [OUT])
        class DirectLabel(Locator):
            def evaluate_all(self, expression):
                return [BACK]
        page.locator = lambda selector: NameLocator() if "aria-labelledby" in selector else DirectLabel()
        self.assertEqual(browser._card_labels(page), [BACK,OUT])

    def test_explicit_error_keeps_three_attempts_and_full_final_wait(self):
        with patch.object(browser, "_EARLY_ERRORS", 0):
            self.assertEqual(error_screen(browser), (3, 38400))
            self.assertEqual(browser._EARLY_ERRORS, 2)

    def test_slow_page_without_reload_prompt_gets_full_window(self):
        page = Page()
        with patch.object(browser, "_visible_body_text", return_value="loading"), \
                patch.object(browser, "_card_labels", side_effect=lambda p: [OUT] if p.elapsed >= 24000 else []), \
                patch.object(browser.time, "monotonic", lambda: page.elapsed / 1000):
            self.assertEqual(browser._wait_for_cards(page, retry_available=True), [OUT])

    def test_reuse_only_if_complete_and_reversed(self):
        for label, busy, expected_loads in [(BACK, False, 1), (OUT, False, 2), (BACK, True, 2)]:
            page = Page()
            page.busy = busy
            cards = [[browser.parse_card_label(label)] for label in (OUT, BACK)]
            with patch.object(browser, "_page", return_value=page), \
                    patch.object(browser, "_load_cards", side_effect=cards) as loads, \
                    patch.object(browser, "_click_card", side_effect=page.click_card), \
                    patch.object(browser, "_visible_body_text", return_value="returning flights"), \
                    patch.object(browser, "_card_labels", return_value=[label]), \
                    patch.object(browser, "_QUERY_COUNT", 0), patch.object(browser, "_LIVE_RETURNS", 0):
                result = browser.fetch_rendered(page.url, return_date="2027-02-01")
                self.assertEqual(result[0]["price_pln"], 1600)
                self.assertEqual(loads.call_count, expected_loads)
                self.assertEqual(browser._QUERY_COUNT, 2 - expected_loads)

    def test_block_stops_return_read(self):
        page = Page()
        with patch.object(browser, "_visible_body_text", return_value="unusual traffic"):
            with self.assertRaises(browser.BrowserBlockedError):
                browser._live_returns(page, browser.parse_card_label(OUT), "previous")

    def test_recaptcha_notice_is_not_a_challenge_while_waiting_for_real_fares(self):
        page = Page()
        with patch.object(browser, "_visible_body_text", return_value="Protected by reCAPTCHA. Privacy - Terms"), \
                patch.object(browser, "_card_labels", side_effect=[[], [OUT]]):
            self.assertEqual(browser._wait_for_cards(page), [OUT])

    def test_challenge_stops_even_with_stale_cards_and_only_logs_safe_reason(self):
        for message, reason in [("CAPTCHA", "captcha"), ("Please complete the CAPTCHA", "captcha"),
                                ("Unusual traffic", "unusual_traffic"), ("I'm not a robot", "robot_check"),
                                ("automated queries", "automated_queries")]:
            page = Page()
            with patch.object(browser, "_visible_body_text", return_value=message), \
                    patch.object(browser, "_card_labels", return_value=[OUT]), \
                    patch.object(browser, "_QUERY_COUNT", 0):
                with self.assertRaisesRegex(browser.BrowserBlockedError, reason):
                    browser._load_cards(page, page.url)
                self.assertEqual(page.visits, 1)
        sensitive = "Unusual traffic. Address: 192.0.2.1 /?token=secret"
        self.assertEqual(browser.block_reason(sensitive), "unusual_traffic")

    def test_bounded_write_matches_by_identity_not_order(self):
        flights = fares(51)
        with patch.dict(scanner.PRICE_HISTORY_LAST, clear=True), patch.object(scanner, "api", side_effect=store) as api:
            saved = scanner.save_rendered_batch(TASK, flights, MONITORS)
            self.assertEqual(api.call_count, 2)
            for f in flights:
                self.assertEqual(saved[scanner.offer_fingerprint(TASK, f)]["price_pln"], f["price_pln"])

    def test_competing_prices_and_rejected_cards_are_not_batched(self):
        f = fares(1)[0]
        cards = [f, dict(f, price_pln=1400), dict(f, stops=2), dict(f, departure="x", price_pln=3000)]
        with patch.object(scanner, "api") as api:
            self.assertEqual(scanner.save_rendered_batch(TASK, cards, MONITORS), {})
            self.assertEqual(scanner.save_rendered_batch(dict(TASK, return_date="2027-02-02"), [f], MONITORS), {})
            api.assert_not_called()

    def test_failed_rpc_keeps_single_save_available(self):
        with patch.object(scanner, "api", side_effect=TimeoutError):
            self.assertEqual(scanner.save_rendered_batch(TASK, fares(1), MONITORS), {})

    def test_shared_fare_still_matches_each_user_separately(self):
        flight = fares(1)[0]
        monitors = [dict(m, id=str(i), user_id="u"+str(i))
                    for i, m in enumerate(MONITORS + [MONITORS[1]])]
        matches = []

        def db(method, path, body=None, **kwargs):
            if path == "telegram_connections":
                return []
            if path == "user_matches":
                matches.append((body["user_id"], body["monitor_id"], body["offer_id"]))
                return [body]
            return store(method, path, body, **kwargs)

        with patch.dict(scanner.PRICE_HISTORY_LAST, clear=True), patch.object(scanner, "api", side_effect=db), \
                patch.object(scanner, "save_offer") as single, patch.object(scanner, "send_due_alert", return_value=False):
            saved = scanner.save_rendered_batch(TASK, [flight], monitors)
            key = scanner.offer_fingerprint(TASK, flight)
            for m in monitors:
                scanner.process_candidate(m, TASK, flight, previous=[], saved_offer=saved[key])
            single.assert_not_called()
            self.assertEqual(matches, [("u1", "1", key), ("u2", "2", key)])
