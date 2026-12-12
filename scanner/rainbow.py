"""Read public Rainbow charter listings. No booking, search API or login."""

import json
import re
import urllib.request
import urllib.robotparser
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo
import airportsdata

from selectolax.lexbor import LexborHTMLParser

ROOT = "https://r.pl/bilety-czarterowe"
AGENT = "FlightRadarByKyudo/1.0"
ADULT = "1990-01-01"  # fixed, fictitious adult fare category, never user data
POLISH_AIRPORTS = frozenset("WAW KTW GDN POZ WRO KRK RZE SZZ BZG LCJ LUZ RDO SZY IEG WMI".split())
PL_BOARD_SLUGS = {"WAW":"warszawa", "KTW":"katowice", "GDN":"gdansk", "POZ":"poznan",
                  "WRO":"wroclaw", "KRK":"krakow", "RZE":"rzeszow", "SZZ":"szczecin",
                  "BZG":"bydgoszcz", "LCJ":"lodz", "LUZ":"lublin"}
WARSAW = ZoneInfo("Europe/Warsaw")
DETAIL = re.compile(r"/bilety-czarterowe/[a-z0-9-]+/[a-z0-9-]+")


class PublicSite:
    """Keep traffic on permitted public pages. Never follow reservation links."""

    def __init__(self):
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args):
                return None

        self.opener = urllib.request.build_opener(NoRedirect())
        self.robots = urllib.robotparser.RobotFileParser()
        self.robots.parse(self._get("https://r.pl/robots.txt").decode().splitlines())

    def _get(self, url):
        req = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept-Language": "pl"})
        with self.opener.open(req, timeout=15) as response:
            data = response.read(4_000_001)
        if len(data) > 4_000_000:
            raise ValueError("Strona Rainbow przekroczyła limit rozmiaru")
        return data

    def read(self, url):
        path = urlsplit(url)
        if not (path.scheme == "https" and path.netloc == "r.pl" and
                (url == ROOT or DETAIL.fullmatch(path.path)) and self.robots.can_fetch(AGENT, url)):
            raise ValueError("Ta strona nie jest dostępną publiczną listą czarterów")
        return self._get(url)


def _state(html):
    node = LexborHTMLParser(html).css_first('script#__NUXT_DATA__[type="application/json"]')
    if node is None:
        raise ValueError("Brak danych katalogu Rainbow")
    values = json.loads(node.text())
    if not isinstance(values, list) or not values:
        raise ValueError("Nieznany format katalogu Rainbow")
    return values


def _ref(values, index):
    return values[index] if type(index) is int and 0 <= index < len(values) else None


def _money(value):
    return type(value) is int and 0 < value < 1_000_000


def catalogue(html):
    v = _state(html)
    dests = {}
    for row in v:
        if not isinstance(row, dict) or not {"Klucz", "Cena", "oneWay", "NazwaUrl", "PanstwoUrl"} <= row.keys():
            continue
        get = lambda key: _ref(v, row.get(key))
        code, amount = get("Klucz"), get("Cena")
        path = "/bilety-czarterowe/%s/%s" % (get("PanstwoUrl"), get("NazwaUrl"))
        if (get("oneWay") is False and _money(amount) and re.fullmatch("[A-Z]{3}", str(code)) and code not in POLISH_AIRPORTS
                and DETAIL.fullmatch(path)):
            dests[code] = {"destination": code, "from_pln": amount, "country": get("Panstwo") or "",
                           "link": "https://r.pl" + path}
    if not dests:
        raise ValueError("Brak czytelnej listy kierunków Rainbow")
    return dests


def arrival_boards(html):
    """The public airport selector, not the outbound 'from' price list."""
    v = _state(html)
    codes = set()
    for row in v:
        if isinstance(row, dict) and _ref(v, row.get("Klucz")) == "polska":
            for idx in _ref(v, row.get("Miasta")) or []:
                city = _ref(v, idx)
                if isinstance(city, dict) and _ref(v, city.get("CzyWKonfiguracji")) is not False:
                    codes.add(_ref(v, city.get("Klucz")))
    boards = {c: {"destination":c, "country":"Polska", "link":ROOT + "/polska/" + slug}
              for c, slug in PL_BOARD_SLUGS.items() if c in codes}
    if not boards:
        raise ValueError("Brak listy polskich lotnisk w katalogu Rainbow")
    return boards


def single_url(link, origin=None):
    params = {"oneWay":"true", "wiek":ADULT}
    if origin:
        params["skad"] = origin
    return link + "?" + urlencode(params)


@lru_cache(maxsize=1)
def airport_zones():
    return {code: a["tz"] for code, a in airportsdata.load("IATA").items() if a.get("tz")}


def local_instants(wall, zone):
    result = set()
    for fold in (0, 1):
        utc = wall.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc)
        if utc.astimezone(zone).replace(tzinfo=None) == wall:
            result.add(utc)
    return result


def inbound_times(origin, day, dep_clock, arr_clock, shift, minutes):
    """Anchor both wall clocks to the actual airport; never invent a UTC offset from flight duration."""
    shift = 0 if shift is None else shift
    if origin not in airport_zones() or type(shift) is not int or shift not in (-1, 0, 1, 2):
        return None
    zone = ZoneInfo(airport_zones()[origin])
    deps = local_instants(datetime.combine(day, dep_clock), zone)
    arrs = local_instants(datetime.combine(day + timedelta(days=shift), arr_clock), WARSAW)
    pairs = [(d, int((a-d).total_seconds() // 60)) for d in deps for a in arrs if a > d]
    if len(pairs) > 1:  # clock change: only an unambiguous exact duration resolves the fold
        pairs = [(d,n) for d,n in pairs if n == minutes]
    if len(pairs) != 1 or abs(pairs[0][1] - minutes) > 90 or pairs[0][1] > 48 * 60:
        return None
    return pairs[0][0].astimezone(zone), pairs[0][1]


def departures(html, board, today):
    """Only dated, individually priced one-way tickets, never calendar minima."""
    v = _state(html)
    params = next((r for r in v if isinstance(r, dict) and {"skad", "wiek", "oneWay"} <= r.keys()), {})
    people = _ref(v, params.get("wiek"))
    if (_ref(v, params.get("oneWay")) is not True or not isinstance(people, list)
            or [_ref(v, idx) for idx in people] != [ADULT]):
        raise ValueError("Rainbow nie potwierdził pojedynczego biletu w jedną stronę")
    raw = next((r for r in v if isinstance(r, dict) and isinstance(_ref(v, r.get("wyloty")), list)
                and "przyloty" in r), None)
    if raw is None:
        raise ValueError("Nieznany format listy wylotów Rainbow")
    inbound = board["destination"] in POLISH_AIRPORTS
    results = {}
    unreadable = 0
    for idx in _ref(v, raw["wyloty"]):
        group = _ref(v, idx)
        if not isinstance(group, dict) or not isinstance(_ref(v, group.get("Bilety")), list):
            raise ValueError("Nieczytelna grupa wylotów Rainbow")
        day = date.fromisoformat(_ref(v, group.get("Data")))
        # A foreign departure can still lie ahead when it is already tomorrow in Poland.
        if day < today - timedelta(days=int(inbound)):
            continue
        for ticket in _ref(v, group["Bilety"]):
            row = _ref(v, ticket)
            try:
                field = lambda key: _ref(v, row[key])
                stop = lambda leg, key: _ref(v, field(leg)[key])
                origin, dest = stop("Wylot", "Iata"), stop("Przylot", "Iata")
                if (dest != board["destination"] or not isinstance(origin, str) or not re.fullmatch("[A-Z]{3}", origin)
                        or (origin in POLISH_AIRPORTS) == inbound):
                    continue
                price = field("Cena")
                if not field("Pakiety") or price is None:
                    continue  # no purchasable fare shown
                if not _money(price) or field("CenaRazem") != price:
                    raise ValueError("Niejednoznaczna cena biletu")
                duration_text, number = field("CzasLotu"), field("NumerLotu")
                dep_time, arr_time = stop("Wylot", "Godzina"), stop("Przylot", "Godzina")
                # The public boards mix actual flights with future dates on
                # which a price is advertised but no timetable is published.
                # Such dates are not individual flights and do not invalidate
                # other, scheduled tickets on the same board.
                if not any((duration_text, number, dep_time, arr_time)):
                    continue
                hours, mins = map(int, duration_text.split(":"))
                duration = hours * 60 + mins
                if not (0 <= mins < 60 and 0 < duration <= 48 * 60):
                    raise ValueError("Nieznany czas lotu")
                dep_clock = datetime.strptime(dep_time, "%H:%M").time()
                arr_clock = datetime.strptime(arr_time, "%H:%M").time()
                schedule_minutes = duration
                if inbound:
                    times = inbound_times(origin, day, dep_clock, arr_clock, stop("Przylot", "Przesuniecie"), duration)
                    if times is None:
                        continue
                    dep, schedule_minutes = times
                else:
                    dep = datetime.combine(day, dep_clock, WARSAW)
                arrival_time = arr_clock.strftime("%H:%M")
                carrier = field("NazwaPrzewoznika")
                if not isinstance(carrier, str) or not carrier.strip() or not isinstance(number, str) or not number.strip():
                    raise ValueError("Nieznany rejs")
                key = (origin, dest, dep, number)
                item = {"origin": origin, "destination": dest, "date": day.isoformat(),
                        "depart_at": dep.isoformat(), "arrive_time": arrival_time, "minutes": schedule_minutes,
                        "price": price, "airline": carrier, "code": field("KodPrzewoznikaIata") or "",
                        "number": number, "link": single_url(board["link"], origin if inbound else None)}
                if inbound:
                    item["origin_country"] = _ref(v, field("Wylot").get("Panstwo")) or ""
                    if duration != schedule_minutes:
                        item["published_minutes"] = duration
                if key not in results or price < results[key]["price"]:
                    results[key] = item
            except (KeyError, TypeError, AttributeError, ValueError):
                unreadable += 1
    if unreadable:
        raise ValueError("Niepełne dane o biletach Rainbow: %d" % unreadable)
    return sorted(results.values(), key=lambda row: (row["price"], row["depart_at"], row["origin"]))
