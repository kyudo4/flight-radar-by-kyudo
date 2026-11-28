"""One production source query, no database writes or Telegram alerts."""
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scanner"))
import gflights
import google_browser as browser


def main():
    travel_date = (date.today() + timedelta(days=63)).isoformat()
    try:
        _, flights = gflights.fetch_gf("WAW", "CMB", travel_date, "business")
        print("SOURCE_FETCH offers=%d" % len(flights), flush=True)
        if not flights:
            raise RuntimeError("Production Google collector returned no fares for the source check")
        for flight in flights[:3]:
            print("SOURCE_OFFER", flight["airline_name"], flight["price_pln"], flight["duration_h"], flush=True)
    except Exception:
        if browser._PAGE is not None:
            for label in browser._card_labels(browser._PAGE)[:3]:
                print("SOURCE_LABEL", label[:500], flush=True)
            print("SOURCE_BODY", browser._visible_body_text(browser._PAGE)[:600], flush=True)
        raise
    finally:
        browser._close()


if __name__ == "__main__":
    main()
