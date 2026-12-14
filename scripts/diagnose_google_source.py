"""One guarded source query. Record blocks, not offers or Telegram alerts."""
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scanner"))
import gflights
import google_browser as browser
import friends_scanner as radar


def main():
    if radar.google_scan_paused():
        return
    travel_date = (date.today() + timedelta(days=63)).isoformat()
    try:
        _, flights = gflights.fetch_gf("WAW", "CMB", travel_date, "business")
        print("SOURCE_FETCH offers=%d" % len(flights), flush=True)
        if not flights:
            raise RuntimeError("Production Google collector returned no fares for the source check")
        for flight in flights[:3]:
            print("SOURCE_OFFER", flight["airline_name"], flight["price_pln"], flight["duration_h"], flush=True)
    except gflights.BlockedError as exc:
        radar.register_google_block("diagnostyka źródła", reason=exc)
        print("SOURCE_BLOCKED: Google zatrzymał odczyt. Nie ponawiam próby.", flush=True)
        raise
    except Exception:
        if browser._PAGE is not None:
            # A challenge page can contain IPs and signed redirects. Never
            # copy an arbitrary body/URL into public Actions logs.
            print("SOURCE_DOM: labels=%d" % len(browser._card_labels(browser._PAGE)), flush=True)
        raise
    finally:
        browser._close()


if __name__ == "__main__":
    try:
        main()
    except gflights.BlockedError:
        radar.report_controlled_pause()
