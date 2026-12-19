"""Bounded flight leads. Provider credentials and opaque tokens stay in memory."""
import json
import re
from collections import defaultdict
from datetime import datetime, timezone
import urllib.parse
import urllib.request

import friends_scanner as radar
import gflights

CABINS = {"economy": 1, "premium-economy": 2, "business": 3, "first": 4}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def get_json(url, params):
    request = urllib.request.Request(url + "?" + urllib.parse.urlencode(params),
                                     headers={"Accept": "application/json"})
    with urllib.request.build_opener(NoRedirect).open(request, timeout=16) as response:
        raw = response.read(3_000_001)
    if len(raw) > 3_000_000:
        raise ValueError("response size")
    return json.loads(raw)


def positive(value):
    return type(value) is int and 0 < value < 10000000


def key(row):
    return (row["origin"], row["destination"], row["travel_date"], row.get("return_date") or "", row["cabin"])


def group_queries(rows):
    """Deduplicate across owners, not across cabin classes or airports."""
    calendar, avia = defaultdict(set), defaultdict(set)
    for row in rows:
        a, b, day, back, cabin = k = key(row)
        if a == b:
            continue
        calendar[a, b, cabin, day if back else ""].add(k)
        if cabin == "economy":
            avia[a, b, day[:7], back[:7]].add(k)
    return calendar, avia


def aviasales(token, group, keys):
    a, b, month, back = group
    params = dict(token=token, origin=a, destination=b, departure_at=month, currency="pln",
                  one_way="false" if back else "true", sorting="price", limit=500, unique="false")
    if back:
        params["return_at"] = back
    data = get_json("https://api.travelpayouts.com/aviasales/v3/prices_for_dates", params)
    if (data.get("success") is not True or not isinstance(data.get("data"), list)
            or str(data.get("currency")).upper() != "PLN"):
        raise ValueError("avia response")
    found = []
    for row in data["data"]:
        if not isinstance(row, dict):
            continue
        k = (row.get("origin_airport"), row.get("destination_airport"),
             str(row.get("departure_at"))[:10], str(row.get("return_at") or "")[:10], "economy")
        if not positive(row.get("price")) or k not in keys:
            continue
        if row.get("trip_class", 0) not in (0, "0"):
            continue
        found.append((k, row["price"], row))
    return found


def fits_cached(f, row, back):
    # Reject known mismatches, never claim a missing class or leg was verified.
    for minutes, stops in [("duration_to", "transfers")] + ([("duration_back", "return_transfers")] if back else []):
        if not positive(row.get(minutes)) or type(row.get(stops)) is not int or row[stops] < 0:
            return False
        if f.get("max_duration_h") and row[minutes] > f["max_duration_h"] * 60:
            return False
        if f.get("direct_only") and row[stops] or f.get("max_stops") is not None and row[stops] > f["max_stops"]:
            return False
    code = str(row.get("airline") or "").strip().upper()
    for excluded in f.get("excluded_airlines") or []:
        name = str(excluded).strip().lower()
        if name and (name.upper() == code or gflights.AIRLINE_ALIASES.get(name) == code):
            return False
    return True


class QuotaStop(Exception):
    pass


def account_snapshot(secret, stats):
    account = get_json("https://serpapi.com/account.json", {"api_key": secret})
    if not (str(account.get("account_status")).lower() == "active"
            and account.get("plan_monthly_price") == 0
            and (str(account.get("plan_id")).strip().lower()=="free"
                 or str(account.get("plan_name")).strip().lower() in {"free","free plan"})
            and positive(account.get("searches_per_month")) and account["searches_per_month"] <= 250
            and account.get("extra_credits") == 0):
        raise QuotaStop("not_free")
    remaining = account.get("plan_searches_left")
    if type(remaining) is int and 0 <= remaining <= account["searches_per_month"]:
        stats["account"] = {"limit": account["searches_per_month"], "remaining": remaining,
                            "at": datetime.now(timezone.utc).isoformat()}
    else:
        raise QuotaStop("limit")
    return remaining


def search(secret, stats, params):
    if account_snapshot(secret, stats) <= 2:
        raise QuotaStop("limit")
    if radar.api("POST", "rpc/take_radar_search", body={}) is not True:
        raise QuotaStop("paused_or_limit")
    stats["requests"] += 1
    args = dict(params, currency="PLN", hl="en", gl="pl", adults=1)
    data = get_json("https://serpapi.com/search.json", dict(args, api_key=secret))
    actual = data.get("search_parameters", {})
    if data.get("search_metadata", {}).get("status") != "Success":
        raise ValueError("provider error")
    for field in ("engine", "departure_id", "arrival_id", "currency", "type", "travel_class",
                  "outbound_date", "return_date", "departure_token"):
        if field in args and str(actual.get(field)) != str(args[field]):
            raise ValueError("search mismatch")
    # SerpApi also uses "error" for successful searches without prices.
    # Only accept a known empty response with matching search parameters.
    if data.get("error"):
        service = {"google_flights_calendar":"Google Flights Calendar",
                   "google_flights":"Google Flights"}.get(args["engine"])
        if (service and data["error"] == service + " hasn't returned any results for this query."
                and not any(data.get(k) for k in ("prices","best_flights","other_flights"))):
            stats["empty_results"] = stats.get("empty_results", 0) + 1
            return {"prices": []} if args["engine"] == "google_flights_calendar" else {}
        raise ValueError("provider error")
    return data


def query(k, engine):
    a, b, day, back, cabin = k
    return dict(engine=engine, departure_id=a, arrival_id=b, travel_class=CABINS[cabin],
                type=1 if back else 2)


def calendar_prices(secret, stats, keys, max_stops):
    first, last = min(keys), max(keys)
    args = query(first, "google_flights_calendar")
    args.update(date_range_start=first[2], date_range_end=last[3] or last[2])
    if first[3]:
        args["fixed_outbound_date"] = "true"
    if max_stops in (0, 1, 2):
        args["stops"] = max_stops + 1
    data = search(secret, stats, args)
    if not isinstance(data.get("prices"), list):
        raise ValueError("calendar response")
    found = {}
    for item in data["prices"]:
        k = (*first[:2], item.get("outbound_date"), item.get("return_date") or "", first[4])
        if k in keys and positive(item.get("price")):
            found[k] = min(found.get(k, item["price"]), item["price"])
    stats["calendars"] += 1
    stats["dates"] += len(found)
    return found

def legs(data, a, b, day, cabin):
    for entry in (data.get("best_flights") or []) + (data.get("other_flights") or []):
        try:
            parts = entry["flights"]
            if not parts or not positive(entry["price"]) or not positive(entry["total_duration"]):
                continue
            if (parts[0]["departure_airport"]["id"] != a or parts[-1]["arrival_airport"]["id"] != b
                    or any(x["arrival_airport"]["id"] != y["departure_airport"]["id"]
                           for x, y in zip(parts, parts[1:]))):
                continue
            departure = parts[0]["departure_airport"]["time"]
            if datetime.strptime(departure, "%Y-%m-%d %H:%M").date().isoformat() != day:
                continue
            if any(p["travel_class"].lower().replace(" ", "-").removesuffix("-class") != cabin
                   or not positive(p.get("duration")) for p in parts):
                continue
            names = list(dict.fromkeys(p["airline"].strip() for p in parts))
            numbers = [p["flight_number"].strip() for p in parts]
            if not all(names) or not all(re.match(r"^[A-Z0-9]{2}\s*\d+", n) for n in numbers):
                continue
            yield dict(names=names, numbers=numbers, departure=departure, price=entry["price"],
                       duration=entry["total_duration"]/60, stops=len(parts)-1, token=entry.get("departure_token"))
        except (TypeError, KeyError, ValueError, AttributeError):
            continue


def make_fare(k, out, back=None):
    a, b, day, ret, cabin = k
    legs_ = [out, back] if back else [out]
    numbers = [n for leg in legs_ for n in leg["numbers"]]
    codes = list(dict.fromkeys(n[:2] for n in numbers))
    return dict(airline=codes[0], airline_name=", ".join(dict.fromkeys(n for l in legs_ for n in l["names"])),
                carrier_codes=codes, flight_numbers=numbers, price_pln=legs_[-1]["price"],
                duration_h=max(l["duration"] for l in legs_), stops=max(l["stops"] for l in legs_),
                departure=out["departure"], outbound_duration_h=out["duration"], outbound_stops=out["stops"],
                return_duration_h=back["duration"] if back else None, return_stops=back["stops"] if back else None,
                return_departure=back["departure"] if back else "", round_trip_verified=bool(back),
                link=gflights.build_url(a,b,day,cabin,ret or None), source="Google Flights (SerpApi)",
                purchase_link_verified=False)


def details(secret, stats, k, owners):
    a, b, day, ret, cabin = k
    params = query(k, "google_flights")
    params.update(outbound_date=day)
    if ret:
        params.update(return_date=ret)
    data = search(secret, stats, params)
    outbound = sorted(legs(data, a, b, day, cabin), key=lambda x:x["price"])
    for out in outbound:
        sample = make_fare(k, out)
        relevant = [m for m in owners if radar.budget_ok(sample, m["filters"])
                    and radar.quality(sample, dict(m["filters"], trip_type="one_way"))
                    and (not m["filters"].get("direct_only") or not out["stops"])]
        if not ret:
            if relevant:
                yield sample
            continue
        if not relevant or not out["token"]:
            continue
        inbound = search(secret, stats, dict(params, departure_token=out["token"]))
        for back in legs(inbound, b, a, ret, cabin):
            yield make_fare(k, out, back)
        # One outbound choice per batch. Do not spend the entire month on a single route.
        break
