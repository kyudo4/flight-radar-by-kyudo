"""Bounded live source check: one page, no database writes or Telegram alerts."""
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scanner"))
import gflights
import google_browser as browser


def main():
    page = browser._page()
    travel_date = (date.today() + timedelta(days=63)).isoformat()
    try:
        page.goto(gflights.build_url("WAW", "CMB", travel_date, "business"),
                  wait_until="domcontentloaded", timeout=45000)
        browser._dismiss_consent(page)
        labels = browser._wait_for_cards(page)
        parsed = []
        for label in labels:
            try:
                parsed.append(browser.parse_card_label(label))
            except browser.BrowserParseError:
                print("UNREADABLE", label[:500])
        print("SOURCE_CHECK labels=%d parsed=%d" % (len(labels), len(parsed)), flush=True)
        for flight in parsed[:3]:
            print("SOURCE_OFFER", flight["airline_name"], flight["price_pln"], flight["duration_h"], flush=True)
        if not parsed:
            raise RuntimeError("Google source check returned no readable cards")
        _, flights = gflights.fetch_gf("WAW", "CMB", travel_date, "business")
        print("SOURCE_FETCH offers=%d" % len(flights), flush=True)
        if not flights:
            raise RuntimeError("Production Google collector returned no fares for the source check")
    finally:
        browser._close()


if __name__ == "__main__":
    main()
