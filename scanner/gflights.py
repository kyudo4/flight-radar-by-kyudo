# -*- coding: utf-8 -*-
"""
Źródło Google Flights — nieoficjalne, bez przeglądarki.

Buduje publiczny link do wyszukiwania. Produkcyjny skaner otwiera go
w Chrome; lekki parser obsługuje odpowiedzi HTML bez ekranu zgody.
"""

import re
import os
import urllib.error
import urllib.parse
import urllib.request

from fast_flights import FlightData, Passengers
from fast_flights.filter import create_filter

import google_parser
import google_browser

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36")

# Aliasy nazw linii z Google Flights -> kod IATA (dla linii wybranych w monitorze)
AIRLINE_ALIASES = {
    "qatar airways": "QR", "qatar": "QR", "etihad": "EY", "emirates": "EK",
    "oman air": "WY", "turkish airlines": "TK", "turkish": "TK",
    "eva air": "BR", "eva": "BR", "singapore airlines": "SQ",
    "cathay pacific": "CX", "ana": "NH", "all nippon": "NH",
    "japan airlines": "JL", "jal": "JL", "lot": "LO", "lufthansa": "LH",
    "austrian": "OS", "swiss": "LX", "finnair": "AY", "klm": "KL",
    "air france": "AF", "china airlines": "CI", "korean air": "KE",
    "asiana": "OZ", "thai": "TG", "vietnam airlines": "VN",
    "malaysia airlines": "MH", "air china": "CA", "china eastern": "MU",
    "china southern": "CZ", "saudia": "SV", "gulf air": "GF",
    "kuwait airways": "KU", "egyptair": "MS", "etihad airways": "EY",
}


class BlockedError(Exception):
    """Google pokazał consent wall / blokadę zamiast wyników."""


class SourceParseError(RuntimeError):
    """Google odpowiedział, ale format nie zawierał czytelnych danych."""


class RenderedReadExhausted(SourceParseError):
    """The browser has already spent its own retry budget on this query."""


class EmptyResultsPage(RenderedReadExhausted):
    """No cards and no explicit confirmation of a valid empty search."""


class SourceCapacityError(RuntimeError):
    """Bezpieczny limit cięższego, renderowanego odczytu został wykorzystany."""


def airline_code(name):
    low = (name or "").lower()
    for alias, code in AIRLINE_ALIASES.items():
        if alias in low:
            return code
    return ""


def build_url(origin, dest, date, seat="business", return_date=None):
    legs = [FlightData(date=date, from_airport=origin, to_airport=dest)]
    trip = "one-way"
    if return_date:
        legs.append(FlightData(date=return_date, from_airport=dest, to_airport=origin))
        trip = "round-trip"
    filt = create_filter(
        flight_data=legs, trip=trip, seat=seat, passengers=Passengers(adults=1))
    q = urllib.parse.urlencode({
        "tfs": filt.as_b64().decode(), "hl": "en", "gl": "PL",
        "curr": "PLN"})
    return "https://www.google.com/travel/flights?" + q


def _parse_price_pln(s):
    m = re.search(r"([\d][\d\s,.]*)", (s or "").replace("PLN", ""))
    if not m:
        return None
    raw = re.sub(r"\s+", "", m.group(1))
    try:
        if "," in raw and "." in raw:
            decimal = "." if raw.rfind(".") > raw.rfind(",") else ","
            thousands = "," if decimal == "." else "."
            raw = raw.replace(thousands, "").replace(decimal, ".")
        elif "," in raw:
            parts = raw.split(",")
            raw = "".join(parts) if len(parts[-1]) == 3 else ".".join(parts)
        elif "." in raw:
            parts = raw.split(".")
            if len(parts[-1]) == 3 and all(part.isdigit() for part in parts):
                raw = "".join(parts)
        return int(round(float(raw)))
    except ValueError:
        return None


def _fetch_server(origin, dest, date, seat="business", return_date=None, timeout=35):
    """Lekki odczyt z HTML serwera, bez uruchamiania przeglądarki."""
    url = build_url(origin, dest, date, seat, return_date=return_date)
    req = urllib.request.Request(url)
    req.add_header("User-Agent", UA)
    req.add_header("Accept", "text/html,application/xhtml+xml")
    req.add_header("Accept-Language", "en-US,en;q=0.9")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "ignore")
            status = resp.status
            redirect_block = google_browser.page_block_reason(resp.geturl())
            if redirect_block:
                raise BlockedError("Google: %s; HTTP %s, odczyt HTML" % (redirect_block, status))
    except urllib.error.HTTPError as exc:
        # 409/403/429/503 są traktowane jako blokada lub throttling Google.
        # Nie ponawiamy ich w tym samym przebiegu, żeby nie pogłębiać blokady.
        if exc.code in {409, 403, 429, 503}:
            raise BlockedError("Google HTTP %s" % exc.code) from exc
        raise
    # Nie szukamy markerów blokady w surowym JS: normalna strona Google ma
    # ścieżki reCAPTCHA w kodzie, mimo że użytkownik nie widzi CAPTCHA.
    visible_head = re.sub(r"<script\b[^>]*>.*?</script\s*>", " ", body[:800000], flags=re.I | re.S)
    visible_head = re.sub(r"<style\b[^>]*>.*?</style\s*>", " ", visible_head, flags=re.I | re.S).lower()
    reason = google_browser.block_reason(re.sub(r"<[^>]*>", " ", visible_head))
    if not reason and re.search(r"""<form\b[^>]*\bid=['"]captcha-form['"]""", visible_head):
        reason = "captcha_form"
    if status != 200 or reason:
        raise BlockedError("Google: %s; HTTP %s, odczyt HTML" % (reason or "http_status", status))
    try:
        parsed = google_parser.parse(body, origin=origin, destination=dest, return_date=return_date)
    except google_parser.GoogleNoFlights:
        return None, []
    except google_parser.GoogleParseError as exc:
        # Nie oznaczamy zmienionego HTML jako "brak lotów". Taki przebieg musi
        # trafić do statusu partial i zatrzymać automatyczne zwiększanie limitu.
        raise SourceParseError(str(exc)) from exc
    flights = []
    for fl in parsed:
        price = _parse_price_pln(str(fl.get("price_pln", "")))
        if not price:
            continue
        stops = fl.get("stops")
        duration_h = fl.get("duration_h")
        if duration_h is None or stops is None:
            continue
        airline_name = fl.get("airline_name", "")
        flights.append({
            "airline_name": airline_name,
            "airline": airline_code(airline_name),
            "price_pln": price,
            "duration_h": duration_h,
            "stops": stops,
            "departure": fl.get("departure", ""),
            "aircraft": fl.get("aircraft", ""),
            "link": url,
            "round_trip_verified": bool(fl.get("round_trip_verified", not bool(return_date))),
            # A lightweight response is only a search result. It does not
            # prove that this exact itinerary reaches a booking/payment page.
            # Only the rendered itinerary picker may set this to True.
            "purchase_link_verified": bool(fl.get("purchase_link_verified", False)),
            "outbound_duration_h": fl.get("outbound_duration_h"),
            "outbound_stops": fl.get("outbound_stops"),
            "return_duration_h": fl.get("return_duration_h"),
            "return_stops": fl.get("return_stops"),
            "return_departure": fl.get("return_departure", ""),
        })
    if not flights:
        raise SourceParseError("Google zwrócił oferty bez wymaganej ceny/czasu/przesiadek")
    return parsed[0].get("price_pln") if parsed else None, flights


def fetch_gf(origin, dest, date, seat="business", return_date=None, timeout=35, *, probe=False):
    """Return live offers, falling back to one reusable rendered Chrome page."""
    url = build_url(origin, dest, date, seat, return_date=return_date)
    if os.environ.get("GOOGLE_RENDERED_FIRST", "false").lower() == "true":
        return _fetch_rendered(url, return_date, probe=probe)
    try:
        return _fetch_server(origin, dest, date, seat, return_date, timeout)
    except SourceParseError as lightweight_error:
        if os.environ.get("GOOGLE_BROWSER_FALLBACK", "true").lower() == "false":
            raise
        return _fetch_rendered(url, return_date, lightweight_error, probe=probe)


def _fetch_rendered(url, return_date, lightweight_error="Odczyt renderowany Google", *, probe=False):
    """Read one rendered search without a preceding server request."""
    try:
        rendered = google_browser.fetch_rendered(url, return_date=return_date, probe=probe)
    except google_browser.BrowserCapacityError as exc:
        raise SourceCapacityError(str(exc)) from exc
    except google_browser.BrowserBlockedError as exc:
        raise BlockedError(str(exc)) from exc
    except google_browser.BrowserNoFlightsError:
        return None, []
    except google_browser.BrowserMissingCardsError as exc:
        raise EmptyResultsPage(str(exc)) from exc
    except google_browser.BrowserParseError as exc:
        raise RenderedReadExhausted("%s: %s" % (lightweight_error, exc)) from exc
    flights = []
    for flight in rendered:
        normalized = dict(flight)
        normalized["rendered_card"] = True
        normalized["airline"] = airline_code(normalized.get("airline_name", ""))
        normalized["link"] = normalized.get("link") or url
        normalized["purchase_link_verified"] = bool(normalized.get("purchase_link_verified", False))
        flights.append(normalized)
    if not flights:
        raise SourceParseError("Awaryjny Chrome nie zwrócił ofert")
    return None, flights


def verify_purchase_links(origin, dest, date, seat="business", return_date=None):
    """Resolve exact booking links for a single queued Google query.

    The server payload is intentionally used for the cheap first pass. This
    bounded rendered pass is called only for candidates that can otherwise
    become Telegram alerts, and returns only cards selected through Google's
    itinerary picker.
    """
    url = build_url(origin, dest, date, seat, return_date=return_date)
    return google_browser.fetch_rendered(url, return_date=return_date)


def cheapest_picks(flights, preferred_codes, max_options=None):
    """Order Google cards without hiding viable variants.

    A source query can contain a cheap but very long itinerary and a slightly
    more expensive short itinerary from the same carrier. Choosing one card
    per airline before applying each monitor's duration/stops filters used to
    discard the short card and produced false empty results. Keep every source
    card in the default production path; only the explicit compatibility cap
    remains bounded for callers that request a preview.
    """
    if not flights:
        return []
    def sort_key(flight):
        return (flight["price_pln"], flight["duration_h"] or 999,
                flight["stops"] if flight["stops"] is not None else 9)

    preferred = sorted(
        [flight for flight in flights if flight.get("airline") in preferred_codes],
        key=sort_key,
    )
    other = sorted(
        [flight for flight in flights if flight.get("airline") not in preferred_codes],
        key=sort_key,
    )
    # Preferred carriers are processed first, but no carrier's alternate card
    # is removed before the monitor-specific budget/time/stop filters run.
    if max_options is None:
        return preferred + other
    # Compatibility for callers that intentionally request a bounded preview;
    # the production scanner never uses this cap before applying user filters.
    preferred_picks = preferred[:max_options]
    picks = preferred_picks + other[:max(0, max_options - len(preferred_picks))]
    return picks
