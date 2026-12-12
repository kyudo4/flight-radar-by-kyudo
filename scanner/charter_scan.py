"""Shared, bounded search for public charter tickets and optional onward flights."""

import re
import time
import urllib.error
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import friends_scanner as radar
import gflights
import rainbow

HUBS = {
    "BKK": ("Asia/Bangkok", {"HKT", "KBV", "CNX", "USM", "CEI", "HDY"}),
    "HKT": ("Asia/Bangkok", {"BKK", "CNX", "USM"}),
    "SGN": ("Asia/Ho_Chi_Minh", {"HAN", "DAD", "CXR", "PQC", "HUI", "DLI"}),
    "PQC": ("Asia/Ho_Chi_Minh", {"SGN", "HAN", "DAD"}),
    "PEN": ("Asia/Kuala_Lumpur", {"KUL", "LGK"}),
    "MBA": ("Africa/Nairobi", {"NBO"}),
    "ZNZ": ("Africa/Dar_es_Salaam", {"DAR", "JRO"}),
}
MAX_BOARDS = 8
MAX_ONWARD = 4
MIN_TRANSFER, MAX_TRANSFER = timedelta(hours=4), timedelta(hours=24)


def rotated(values, limit, slot):
    values = sorted(set(values))
    if len(values) <= limit:
        return values
    i = (slot * limit) % len(values)
    return (values[i:] + values[:i])[:limit]


def eligible(f):
    return (f.get("trip_type", "one_way") == "one_way" and
            "ECONOMY" in (f.get("cabins") or [f.get("cabin")]) and bool(f.get("from") and f.get("to")))


def wanted(f, catalog):
    dests = set(f.get("destinations") or [])
    direct = dests & catalog.keys()
    via = {code for code, (_, beyond) in HUBS.items() if code in catalog and beyond & dests}
    if f.get("direct_only") or f.get("max_stops") == 0:
        via.clear()
    return direct | via


def excluded(f, *values):
    return any(s.strip().casefold() in " ".join(values).casefold()
               for s in f.get("excluded_airlines") or [] if s.strip())


def first_legs(f, boards, now):
    for code in wanted(f, boards):
        for leg in boards[code]:
            if (leg["origin"] not in f["origins"] or not f["from"] <= leg["date"] <= f["to"]
                    or datetime.fromisoformat(leg["depart_at"]) <= now
                    or leg["price"] > f["budget_pln"]
                    or (f.get("max_duration_h") and leg["minutes"] > 60 * f["max_duration_h"])
                    or excluded(f, leg["code"], leg["airline"])):
                continue
            if code in f["destinations"]:
                yield leg, None
            if code in HUBS and not f.get("direct_only") and f.get("max_stops", 1) != 0:
                for dest in sorted(HUBS[code][1].intersection(f["destinations"])):
                    if dest != leg["origin"]:
                        yield leg, dest


def arrival(leg):
    dt = datetime.fromisoformat(leg["depart_at"]).astimezone(timezone.utc) + timedelta(minutes=leg["minutes"])
    local = dt.astimezone(ZoneInfo(HUBS[leg["destination"]][0]))
    # Don't combine if the operator's published arrival disagrees with its
    # duration/time zone (e.g. ambiguous DST, technical stop, schedule edit).
    return local if local.strftime("%H:%M") == leg["arrive_time"] else None


def onward_days(leg):
    at = arrival(leg)
    if not at:
        return ()
    start = (at + MIN_TRANSFER).date()
    end = (at + MAX_TRANSFER).date()
    return tuple(sorted({start.isoformat(), end.isoformat()}))


def connection(leg, dest, day, fl, f):
    if not fl.get("rendered_card") or not isinstance(fl.get("departure"), str):
        return None
    # Read the local departure of the second, separately priced ticket.
    # Never infer a connection merely because two flights share a date.
    stamp = fl["departure"].partition(" → ")[0]
    m = re.fullmatch(r"(\d{1,2}:\d{2} [AP]M) on (?:\w+, )?([A-Za-z]+ \d{1,2})(?:, (\d{4}))?", stamp, re.I)
    if not m:
        return None
    try:
        dt = datetime.strptime("%s %s %s" % (m[2], m[3] or day[:4], m[1]), "%B %d %Y %I:%M %p")
        if dt.date().isoformat() != day:
            return None
        at = arrival(leg)
        if at is None:
            return None
        depart = dt.replace(tzinfo=at.tzinfo)
        wait = depart.astimezone(timezone.utc) - at.astimezone(timezone.utc)
        if not MIN_TRANSFER <= wait <= MAX_TRANSFER:
            return None
        minutes = round(float(fl["duration_h"]) * 60)
        if minutes <= 0 or type(fl["stops"]) is not int or fl["stops"] < 0 or not rainbow._money(fl["price_pln"]):
            return None
        price = leg["price"] + fl["price_pln"]
        total = leg["minutes"] + int(wait.total_seconds() // 60) + minutes
        changes = 1 + fl["stops"]
        if (price > f["budget_pln"] or (f.get("max_duration_h") and total > f["max_duration_h"] * 60)
                or changes > f.get("max_stops", 9) or excluded(f, fl.get("airline",""), fl["airline_name"])):
            return None
        return {"leg": leg, "kind": "combined", "price": price, "minutes": total, "changes": changes,
                "wait_minutes": int(wait.total_seconds() // 60), "onward": {
                    "origin": leg["destination"], "destination": dest, "depart_at": depart.isoformat(),
                    "airline": fl["airline_name"], "price": fl["price_pln"], "minutes": minutes,
                    "link": gflights.build_url(leg["destination"], dest, day, seat="economy")}}
    except (TypeError, KeyError, ValueError, OverflowError):
        return None


def build_results(f, boards, onward, now):
    matches, leads = {}, {}
    for leg, dest in first_legs(f, boards, now):
        key = (leg["origin"], leg["depart_at"], leg["number"], leg["destination"], dest)
        if not dest:
            matches[key] = {"kind": "direct", "leg": leg, "price": leg["price"], "minutes": leg["minutes"]}
            continue
        days = onward_days(leg)
        for day in days:
            for fl in onward.get((leg["destination"], dest, day), []):
                result = connection(leg, dest, day, fl, f)
                if result and (key not in matches or result["price"] < matches[key]["price"]):
                    matches[key] = result
        if key not in matches and days:
            leads[key] = {"kind": "lead", "leg": leg, "destination": dest,
                          "onward_link": gflights.build_url(leg["destination"], dest, days[0], seat="economy")}
    return (sorted(matches.values(), key=lambda x: (x["price"], x["minutes"]))[:30] +
            sorted(leads.values(), key=lambda x: x["leg"]["price"])[:5])


def run():
    now = datetime.now(timezone.utc)
    stamp = now.isoformat()
    slot = int(now.timestamp() // 21600)
    site = rainbow.PublicSite()
    catalog = rainbow.catalogue(site.read(rainbow.ROOT))
    radar.api("POST", "charter_catalog", body={
        "id": 1, "checked_at": stamp, "destinations": sorted(catalog.values(), key=lambda r: r["from_pln"])
    }, params={"on_conflict": "id"})
    active = radar.fetch_all_rows("monitors", {"status": "eq.active", "profiles.status": "eq.active",
        "select": "id,filters,queue_generation,profiles!inner(status)", "order": "id.asc"})
    active = [m for m in active if eligible(m["filters"])]
    boards, issues = {}, []
    needed = {d for m in active for d in wanted(m["filters"], catalog)}
    for code in rotated(needed, MAX_BOARDS, slot):
        try:
            time.sleep(1)
            boards[code] = rainbow.departures(site.read(rainbow.single_url(catalog[code]["link"])),
                                               catalog[code], now.astimezone(rainbow.WARSAW).date())
        except Exception as exc:
            issues.append(code)
            print("Rainbow %s: %s" % (code, str(exc)[:120]), flush=True)
            if isinstance(exc, urllib.error.HTTPError) and exc.code in {403, 429, 503}:
                break
    combos = {m["id"]: {(leg["destination"], dest, day) for leg, dest in first_legs(m["filters"], boards, now)
                        if dest for day in onward_days(leg)} for m in active}
    onward = {}
    for key in rotated((k for keys in combos.values() for k in keys), MAX_ONWARD, slot):
        try:
            _, onward[key] = gflights.fetch_gf(*key, seat="economy")
        except (gflights.BlockedError, gflights.SourceCapacityError):
            break
        except (OSError, gflights.SourceParseError) as exc:
            print("Nie potwierdzono dolotu %s: %s" % (key[0:2], str(exc)[:100]), flush=True)
        time.sleep(1.5)
    count = 0
    for m in active:
        filters = m["filters"]
        items = build_results(filters, boards, onward, now)
        targets = wanted(filters, catalog)
        # If all selected source reads failed, preserve the last good batch
        # (which expires automatically) rather than publishing a false zero.
        if targets and not targets.intersection(boards):
            continue
        partial = not targets.issubset(boards) or not combos[m["id"]].issubset(onward)
        radar.api("POST", "monitor_charters", body={"monitor_id": m["id"], "generation": m["queue_generation"],
                  "checked_at": stamp, "partial": partial, "items": items}, params={"on_conflict": "monitor_id"})
        count += len(items)
    print("Czartery: kierunki %d, odczytane tablice %d, sprawdzone doloty %d, propozycje %d" %
          (len(catalog), len(boards), len(onward), count), flush=True)
    if issues:
        raise RuntimeError("Nie udało się odczytać publicznych tablic: " + ", ".join(issues))


if __name__ == "__main__":
    run()
