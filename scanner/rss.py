"""Lekki kolektor RSS dla świeżych promocji i error fares."""
import html
import json
import re
import unicodedata
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FEEDS = json.loads((ROOT / "feeds.json").read_text())
ORIGINS = {
    "GDN": ["gdańsk", "gdansk"], "WAW": ["warsaw", "warszawa"], "POZ": ["poznań", "poznan"],
    "OSL": ["oslo"], "ARN": ["stockholm", "sztokholm"], "CPH": ["copenhagen", "kopenhaga"],
    "VIE": ["vienna", "wien"], "BUD": ["budapest"], "MXP": ["milan", "milano"], "IST": ["istanbul", "stambuł", "stambul"]}
DESTS = {
    "BKK": ["bangkok", "bkk"], "SIN": ["singapore", "singapur", "sin"], "KUL": ["kuala lumpur", "kul"],
    "HKG": ["hong kong", "hkg"], "HAN": ["hanoi", "han"], "SGN": ["ho chi minh", "saigon", "sgn"],
    "HND": ["tokyo", "haneda", "hnd"], "NRT": ["narita", "nrt"], "ICN": ["seoul", "incheon", "icn"]}
AIRLINES = {"qatar": "QR", "etihad": "EY", "emirates": "EK", "oman air": "WY", "turkish": "TK", "eva air": "BR", "singapore airlines": "SQ", "cathay": "CX", "ana": "NH", "japan airlines": "JL", "air china": "CA"}
MONTHS = {"january":1,"february":2,"march":3,"april":4,"may":5,"june":6,"july":7,"august":8,"september":9,"october":10,"november":11,"december":12,"września":9,"wrzesień":9}
AIRPORT_NAMES = json.loads((ROOT.parent / "site" / "airports.json").read_text(encoding="utf-8"))
AIRPORT_ALIASES = {**ORIGINS, **DESTS}
FEED_STATUS = {}


def clean(value):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", value or ""))).strip()


def _fold(value):
    return "".join(char for char in unicodedata.normalize("NFKD", value or "") if not unicodedata.combining(char)).lower()


def airport_mentioned(text, code):
    folded = _fold(text)
    aliases = list(AIRPORT_ALIASES.get(code, []))
    name = AIRPORT_NAMES.get(code, "")
    if name:
        aliases.append(name)
    for alias in aliases:
        candidate = _fold(alias).strip()
        if not candidate:
            continue
        pattern = r"\b" + re.escape(candidate) + r"\b" if len(candidate) == 3 else re.escape(candidate)
        if re.search(pattern, folded):
            return True
    return False


def fresh(value):
    if not value:
        return False
    try:
        parsed = parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        age = datetime.now(timezone.utc) - parsed
        return timedelta(days=0) <= age <= timedelta(days=21)
    except (TypeError, ValueError):
        return False


def items(feed):
    name = feed.get("name", "RSS")
    try:
        req = urllib.request.Request(feed["url"], headers={"User-Agent": "FlightRadarByKyudo/2.0"})
        with urllib.request.urlopen(req, timeout=10) as response:
            data = response.read(2_000_001)
            if len(data) > 2_000_000:
                raise ValueError("Kanał RSS przekracza 2 MB")
            root = ET.fromstring(data)
        if root.tag not in ("rss", "{http://www.w3.org/2005/Atom}feed"):
            raise ValueError("Odpowiedź nie jest kanałem RSS/Atom")
        result = []
        for node in root.iter("item"):
            if fresh(node.findtext("pubDate")):
                result.append({"title": clean(node.findtext("title")), "description": clean(node.findtext("description")), "link": safe_link(node.findtext("link")), "source": feed["name"]})
        atom = "{http://www.w3.org/2005/Atom}"
        for node in root.iter(atom + "entry"):
            if not fresh(node.findtext(atom + "updated") or node.findtext(atom + "published")):
                continue
            link = node.find(atom + "link")
            result.append({"title": clean(node.findtext(atom + "title")), "description": clean(node.findtext(atom + "summary") or node.findtext(atom + "content")), "link": safe_link(link.get("href", "") if link is not None else ""), "source": feed["name"]})
        FEED_STATUS[name] = {"ok": True, "count": len(result), "error": ""}
        return result[:60]
    except Exception as exc:
        # Keep the collector resilient, but expose the source failure to the
        # scanner so a run cannot look healthy while a feed is unavailable.
        FEED_STATUS[name] = {"ok": False, "count": 0, "error": str(exc)[:160]}
        if isinstance(exc, urllib.error.HTTPError) and exc.code in (429, 503):
            FEED_STATUS[name]["limited"] = True
            retry = (exc.headers or {}).get("Retry-After", "").strip()
            try:
                if retry.isdecimal():
                    deadline = datetime.now(timezone.utc).timestamp() + int(retry)
                else:
                    deadline = parsedate_to_datetime(retry).timestamp()
                FEED_STATUS[name]["retry_at"] = int(deadline)
            except (TypeError, ValueError, OverflowError, OSError):
                pass
        return []


def dates_in_range(text, filters):
    """Zwraca tylko konkretne dni. Sam napis 'we wrześniu' nie przechodzi."""
    text = (text or "").lower()
    start = filters.get("from", "")
    end = filters.get("to", start)
    if not start: return []
    start_date = datetime.strptime(start, "%Y-%m-%d").date(); end_date = datetime.strptime(end, "%Y-%m-%d").date()
    year = start_date.year
    years = {int(x) for x in re.findall(r"\b(20\d{2})\b", text)}
    if years and year not in years: return []
    found = set()
    for y, m, d in re.findall(r"\b(20\d{2})[-./](\d{1,2})[-./](\d{1,2})\b", text):
        found.add((int(y), int(m), int(d)))
    for d, m, y in re.findall(r"\b(\d{1,2})[./](\d{1,2})(?:[./](20\d{2}))?\b", text):
        found.add((int(y or year), int(m), int(d)))
    for name, month in MONTHS.items():
        for d in re.findall(r"\b(\d{1,2})\s+" + name + r"\b|\b" + name + r"\s+(\d{1,2})\b", text):
            day = int(d[0] or d[1]); found.add((year, month, day))
    result = []
    for y, m, d in found:
        try:
            candidate = datetime(y, m, d).date()
            if start_date <= candidate <= end_date: result.append(candidate.isoformat())
        except ValueError: pass
    return sorted(set(result))


RATES_TO_PLN = {"PLN": 1.0, "ZŁ": 1.0, "EUR": 4.35, "€": 4.35, "USD": 3.80, "$": 3.80, "GBP": 5.10, "£": 5.10}


def _number(raw):
    raw = re.sub(r"\s+", "", raw)
    if "," in raw and "." in raw:
        # Wpisy typu 1,299.00 albo 1.299,00.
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
    return float(raw)


def safe_link(value):
    value = (value or "").strip()
    return value if re.match(r"^https?://", value, re.I) else ""


def duration_hours(text):
    text = (text or "").lower()
    hours = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:h|hr|hrs|hour|hours|godz)", text)
    minutes = re.search(r"(\d+)\s*(?:m|min|mins|minute|minutes|minut)", text)
    if not hours and not minutes:
        return None
    total = float((hours.group(1) if hours else "0").replace(",", ".")) * 60
    total += int(minutes.group(1)) if minutes else 0
    return total / 60


def stops_count(text):
    text = (text or "").lower()
    if re.search(r"non[- ]?stop|direct|bez przesiad", text):
        return 0
    match = re.search(r"(\d+)\s*(?:stop|stops|przesiad)", text)
    return int(match.group(1)) if match else None


def price(text):
    values = price_candidates(text)
    return min(value for value, _start, _end in values) if values else None


def price_candidates(text):
    currency = r"PLN|zł|EUR|€|USD|\$|GBP|£"
    pattern = rf"(?:(?P<before>{currency})\s*(?P<left>\d[\d\s.,]*)|(?P<right>\d[\d\s.,]*)\s*(?P<after>{currency}))"
    values = []
    for match in re.finditer(pattern, text, re.I):
        unit = (match.group("before") or match.group("after")).upper()
        raw = match.group("left") or match.group("right")
        try:
            amount = _number(raw)
            value = amount * RATES_TO_PLN.get(unit, 1.0)
            if 300 <= value <= 40000:
                values.append((round(value), match.start(), match.end()))
        except ValueError:
            pass
    return values


def premium_price(text):
    """Wybiera cenę blisko wzmianki o Business/First, nie np. Economy/hotelu."""
    premium_terms = list(re.finditer(r"\b(?:business(?:\s+class)?|first(?:\s+class)?|lie[- ]flat)\b", text, re.I))
    candidates = price_candidates(text)
    if not premium_terms or not candidates:
        return None
    nearest = []
    for value, start, end in candidates:
        distance = min(
            0 if start <= term.end() and end >= term.start() else
            (term.start() - end if end < term.start() else start - term.end())
            for term in premium_terms
        )
        nearest.append((distance, value))
    distance, value = min(nearest)
    return value if distance <= 120 else None


def read_feeds(retries, now, feeds=None):
    """Keep independent cooldowns across runs. Only fetch sources due now."""
    ready = []
    for feed in FEEDS if feeds is None else feeds:
        name = feed["name"]
        wait = retries.get(name, {})
        if wait.get("until", 0) > now.timestamp():
            FEED_STATUS[name] = {"ok":False, "waiting":True, "count":0}
        else:
            ready.append(feed)
    with ThreadPoolExecutor(max_workers=3) as pool:
        for feed, records in zip(ready, pool.map(items, ready)):
            name = feed["name"]
            status = FEED_STATUS.get(name, {})
            if status.get("ok", True):
                retries.pop(name, None)
            else:
                streak = min(4, int(retries.get(name, {}).get("streak", 0)) + 1)
                delay = (1, 2, 4, 8)[streak - 1]
                if status.get("limited"):
                    delay = max(6, delay)
                retries[name] = {"streak":streak, "until":max(int(now.timestamp()) + 3600 * delay,
                                                              status.get("retry_at", 0))}
            yield from records


def collect(retries):
    FEED_STATUS.clear()
    return list(read_feeds(retries, datetime.now(timezone.utc)))


def route_hints(records, rows):
    """Rank existing queries only. Never infer a ticket or its price from a headline."""
    routes = {(r["origin"], r["destination"]) for r in rows}
    aliases = {}
    for code in {c for pair in routes for c in pair}:
        names = [code, AIRPORT_NAMES.get(code), *AIRPORT_ALIASES.get(code, [])]
        aliases[code] = re.compile(r"\b(?:" + "|".join(re.escape(_fold(n)) for n in names if n) + r")\b")
    hints = set()
    for entry in records:
        title = _fold(entry["title"][:500])
        if not entry["link"] or re.search(r"\b(?:hotel\w*|resort|all inclusive|miles|points|pakiet\w*)\b", title):
            continue
        if not re.search(r"\b(?:loty|lot|flights?|fare|roundtrip|airlines?|bilety|nonstop)\b", title) and not price(title):
            continue
        hits = {code: pattern.search(title) for code, pattern in aliases.items()}
        matches = [(a,b) for a,b in routes if hits[a] and hits[b] and hits[a].end() <= hits[b].start()]
        if len(matches) == 1:
            cabin = ("first" if "first class" in title else "business" if "business" in title
                     else "premium-economy" if "premium economy" in title else "economy")
            hints.add((*matches[0], cabin))
    return hints


def candidates(monitors, retries=None, records=None):
    out = []
    origin_pool = sorted({str(code).upper() for monitor in monitors for code in (monitor.get("filters") or {}).get("origins", [])})
    destination_pool = sorted({str(code).upper() for monitor in monitors for code in (monitor.get("filters") or {}).get("destinations", [])})
    if not origin_pool or not destination_pool:
        return out
    if records is None:
        records = collect(retries if retries is not None else {})
    hints_only = {feed["name"] for feed in FEEDS if feed.get("hint_only")}
    for item in records:
        if item["source"] in hints_only:
            continue
        text = (item["title"] + " " + item["description"]).lower()
        if re.search(r"\b(?:round[ -]?trip|return flights?|w obie strony|tam i z powrotem)\b", text):
            continue
        if not re.search(r"business|first|premium fare|lie[- ]flat", text):
            continue
        if re.search(r"miles|points|award ticket|loyalty points|mile redemption", text):
            continue
        destinations = [code for code in destination_pool if airport_mentioned(text, code)]
        origins = [code for code in origin_pool if airport_mentioned(text, code)]
        if not destinations or not origins:
            continue
        cabin = "FIRST" if re.search(r"first class|first fare", text) else "BUSINESS"
        carrier = next((code for name, code in AIRLINES.items() if name in text), "")
        amount = premium_price(text)
        if not amount:
            continue
        tags = []
        if re.search(r"error fare|error price", text): tags.append("Error Fare")
        if re.search(r"mistake fare|mistake price", text): tags.append("Mistake Fare")
        if re.search(r"flash sale|limited time|ends soon", text): tags.append("Flash Sale")
        if re.search(r"promo code|coupon|discount code", text): tags.append("Promo Code")
        if re.search(r"companion", text): tags.append("Companion Fare")
        if re.search(r"upgrade offer|upgrade available|upgrade deal", text): tags.append("Upgrade Offer")
        duration = duration_hours(text)
        stops = stops_count(text)
        for monitor in monitors:
            filters = monitor.get("filters") or {}
            allowed_cabins = filters.get("cabins") if isinstance(filters.get("cabins"), list) else [filters.get("cabin", cabin)]
            if cabin not in {str(value).upper() for value in allowed_cabins}:
                continue
            if not set(origins) & set(filters.get("origins", [])) or not set(destinations) & set(filters.get("destinations", [])):
                continue
            dates = dates_in_range(text, filters)
            if not dates:
                continue
            for origin in sorted(set(origins) & set(filters.get("origins", []))):
                for dest in sorted(set(destinations) & set(filters.get("destinations", []))):
                    for travel_date in dates:
                        out.append((monitor, {"airline": carrier, "airline_name": next((name.title() for name, code in AIRLINES.items() if code == carrier), ""), "price_pln": amount, "duration_h": duration, "stops": stops, "departure": "", "link": item["link"], "source": item["source"], "tags": tags + ["Do potwierdzenia"], "title": item["title"], "cabin": cabin, "purchase_link_verified": False}, origin, dest, travel_date))
    return out
