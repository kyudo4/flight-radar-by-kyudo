"""Shared, bounded search for public charter tickets and optional onward flights."""

import re
import sys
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
    trip = f.get("trip_type", "one_way")
    return (trip in {"one_way", "round_trip"} and (trip != "round_trip" or bool(f.get("return_from") and f.get("return_to")))
            and "ECONOMY" in (f.get("cabins") or [f.get("cabin")]) and bool(f.get("from") and f.get("to")))


def board_requests(f, catalog):
    """Keep the two boards of a direct round trip together when rotating work."""
    origins = set(f.get("origins") or [])
    dests = set(f.get("destinations") or [])
    cross = {(o, d) for o in origins for d in dests if (o in rainbow.POLISH_AIRPORTS) != (d in rainbow.POLISH_AIRPORTS)}
    if f.get("trip_type") == "round_trip":
        return {tuple(sorted((o,d))) for o,d in cross if o in catalog and d in catalog}
    boards = {d for _, d in cross if d in catalog}
    if origins & rainbow.POLISH_AIRPORTS and not f.get("direct_only") and f.get("max_stops") != 0:
        boards.update(code for code, (_, beyond) in HUBS.items() if code in catalog and beyond & dests)
    return {(code,) for code in boards}


def wanted(f, catalog):
    return {code for group in board_requests(f, catalog) for code in group}


def board_plan(public_out, arrivals, requests, slot):
    plan = list(public_out)
    if "WAW" in arrivals:
        plan.append("WAW")
    regional = set(arrivals) - {"WAW"}
    plan.extend(rotated(regional, 1, slot))
    groups = sorted(requests)
    if groups:
        i = slot % len(groups)
        for group in groups[i:] + groups[:i]:
            missing = [c for c in group if c not in plan]
            if len(plan) + len(missing) <= MAX_BOARDS:
                plan.extend(missing)
    if "KTW" in regional and "KTW" not in plan and len(plan) < MAX_BOARDS:
        plan.append("KTW")
    plan.extend(rotated(regional.difference(plan), MAX_BOARDS - len(plan), slot))
    return plan


def excluded(f, *values):
    return any(s.strip().casefold() in " ".join(values).casefold()
               for s in f.get("excluded_airlines") or [] if s.strip())


def flight_limit_minutes(leg):
    return max(leg["minutes"], leg.get("published_minutes", 0))


def fits(f, leg, origins, lo, hi, now):
    return (leg["origin"] in origins and lo <= leg["date"] <= hi and datetime.fromisoformat(leg["depart_at"]) > now
            and leg["price"] <= f["budget_pln"]
            and (not f.get("max_duration_h") or flight_limit_minutes(leg) <= 60 * f["max_duration_h"])
            and not excluded(f, leg["code"], leg["airline"]))


def first_legs(f, boards, now):
    if f.get("trip_type") == "round_trip":
        return  # round trips use two dated charter tickets, never an unpriced lead
    for code in wanted(f, boards):
        for leg in boards[code]:
            if not fits(f, leg, f["origins"], f["from"], f["to"], now):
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
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*([AP]M) on (?:\w+, )?([A-Za-z]+ \d{1,2})(?:, (\d{4}))?", stamp, re.I)
    if not m:
        return None
    try:
        dt = datetime.strptime(f"{m[4]} {m[5] or day[:4]} {m[1]}:{m[2] or '00'} {m[3]}", "%B %d %Y %I:%M %p")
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
                or (f.get("max_stops") is not None and changes > f["max_stops"])
                or excluded(f, fl.get("airline",""), fl["airline_name"])):
            return None
        return {"leg": leg, "kind": "combined", "price": price, "minutes": total, "changes": changes,
                "wait_minutes": int(wait.total_seconds() // 60), "onward": {
                    "origin": leg["destination"], "destination": dest, "depart_at": depart.isoformat(),
                    "airline": fl["airline_name"], "price": fl["price_pln"], "minutes": minutes,
                    "link": gflights.build_url(leg["destination"], dest, day, seat="economy")}}
    except (TypeError, KeyError, ValueError, OverflowError):
        return None


def feeder_plan(f, boards, now):
    """Local scheduled flight to the charter's foreign departure airport."""
    if f.get("trip_type") == "round_trip" or f.get("direct_only") or f.get("max_stops")==0:
        return
    for dest in rainbow.POLISH_AIRPORTS.intersection(f["destinations"]):
        for leg in boards.get(dest, []):
            hub = leg["origin"]
            if hub not in HUBS or leg["destination"] != dest or excluded(f,leg["code"],leg["airline"]):
                continue
            start = datetime.fromisoformat(leg["depart_at"]).astimezone(timezone.utc)
            if start <= now+MIN_TRANSFER or leg["price"] >= f["budget_pln"]:
                continue
            for origin in sorted(HUBS[hub][1].intersection(f["origins"])):
                zone = rainbow.airport_zones().get(origin)
                if not zone:
                    continue
                # Bound local feeders to 12 hours. Include overnight connections.
                a = max(now,start-MAX_TRANSFER-timedelta(hours=12)).astimezone(ZoneInfo(zone)).date()
                b = (start-MIN_TRANSFER).astimezone(ZoneInfo(zone)).date()
                while a<=b:
                    if f["from"] <= a.isoformat() <= f["to"]:
                        yield leg,(origin,hub,a.isoformat())
                    a += timedelta(days=1)


def feeder_connection(f, leg, key, fl, now):
    origin, hub, day = key
    if not fl.get("rendered_card") or not isinstance(fl.get("departure"),str):
        return None
    stamp = fl["departure"].partition(" → ")[0]
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*([AP]M) on (?:\w+, )?([A-Za-z]+ \d{1,2})(?:, (\d{4}))?",stamp,re.I)
    if not m or f.get("direct_only") or hub!=leg["origin"]:
        return None
    try:
        wall = datetime.strptime(f"{m[4]} {m[5] or day[:4]} {m[1]}:{m[2] or '00'} {m[3]}","%B %d %Y %I:%M %p")
        zone = ZoneInfo(rainbow.airport_zones()[origin])
        instants = tuple(rainbow.local_instants(wall,zone))
        if wall.date().isoformat()!=day or len(instants)!=1 or instants[0]<=now:
            return None
        minutes = round(float(fl["duration_h"])*60)
        if not 0<minutes<=720 or not rainbow._money(fl["price_pln"]) or type(fl["stops"]) is not int or fl["stops"]<0:
            return None
        start = datetime.fromisoformat(leg["depart_at"]).astimezone(timezone.utc)
        wait = start - instants[0] - timedelta(minutes=minutes)
        if not MIN_TRANSFER<=wait<=MAX_TRANSFER:
            return None
        total = minutes + int(wait.total_seconds()/60) + flight_limit_minutes(leg)
        price = leg["price"]+fl["price_pln"]
        if (price>f["budget_pln"] or (f.get("max_duration_h") and total>60*f["max_duration_h"])
                or (f.get("max_stops") is not None and 1+fl["stops"]>f["max_stops"])
                or excluded(f,fl.get("airline",""),fl["airline_name"])):
            return None
        return {"kind":"feeder","leg":leg,"price":price,"wait_minutes":int(wait.total_seconds()/60),
                "minutes":total,"changes":1+fl["stops"],"feeder":{
                    "origin":origin,"destination":hub,"depart_at":instants[0].astimezone(zone).isoformat(),
                    "airline":fl["airline_name"],"price":fl["price_pln"],"minutes":minutes,
                    "link":gflights.build_url(origin,hub,day,seat="economy")}}
    except (TypeError,KeyError,ValueError,OverflowError):
        return None


def round_trip_results(f, boards, now):
    returns = {}
    for code in set(f["origins"]) & boards.keys():
        for back in boards[code]:
            if fits(f, back, f["destinations"], f["return_from"], f["return_to"], now):
                returns.setdefault((back["origin"], back["destination"]), []).append(back)
    items = []
    for code in set(f["destinations"]) & boards.keys():
        for leg in boards[code]:
            if not fits(f, leg, f["origins"], f["from"], f["to"], now):
                continue
            arrival_utc = datetime.fromisoformat(leg["depart_at"]).astimezone(timezone.utc) + timedelta(minutes=flight_limit_minutes(leg))
            for back in returns.get((leg["destination"], leg["origin"]), []):
                price = leg["price"] + back["price"]
                if (back["date"] > leg["date"] and datetime.fromisoformat(back["depart_at"]) > arrival_utc
                        and price <= f["budget_pln"]):
                    items.append({"kind":"round_trip", "leg":leg, "return_leg":back, "price":price})
    return sorted(items, key=lambda x:(x["price"], x["leg"]["depart_at"], x["return_leg"]["depart_at"]))[:30]


def build_results(f, boards, onward, now):
    if f.get("trip_type") == "round_trip":
        return round_trip_results(f, boards, now)
    matches, leads = {}, {}
    for leg, query in feeder_plan(f,boards,now):
        key = ("feeder",query[0],leg["depart_at"],leg["number"],leg["destination"])
        for fl in onward.get(query,[]):
            result = feeder_connection(f,leg,query,fl,now)
            if result and (key not in matches or result["price"]<matches[key]["price"]):
                matches[key]=result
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


def featured(legs, now):
    until = now + timedelta(days=45)
    return [leg for leg in sorted(legs, key=lambda x: (x["price"], x["depart_at"]))
            if now < datetime.fromisoformat(leg["depart_at"]) <= until][:3]


def arrival_examples(legs, now):
    # Show each foreign origin, not just three cheap dates from one airport.
    by_origin = {}
    until = now + timedelta(days=45)
    for leg in sorted(legs, key=lambda x:(x["price"], x["depart_at"])):
        if now < datetime.fromisoformat(leg["depart_at"]) <= until:
            by_origin.setdefault(leg["origin"], leg)
    return list(by_origin.values())


def arrival_catalog(arrivals, boards, previous, now):
    old = {r["destination"]:r for r in previous if isinstance(r,dict) and r.get("destination")}
    result = []
    for code, board in arrivals.items():
        entry = {**board, "link":rainbow.single_url(board["link"])}
        if code in boards:
            entry.update(checked_at=now.isoformat(), examples=arrival_examples(boards[code], now))
        elif old.get(code, {}).get("checked_at"):
            checked = datetime.fromisoformat(old[code]["checked_at"])
            if now - timedelta(hours=12) < checked <= now:
                entry.update(checked_at=checked.isoformat(), examples=arrival_examples(old[code].get("examples", []), now))
        result.append(entry)
    return result


def run(catalog_only=False):
    now = datetime.now(timezone.utc)
    stamp = now.isoformat()
    slot = int(now.timestamp() // 21600)
    site = rainbow.PublicSite()
    index = site.read(rainbow.ROOT)
    catalog = rainbow.catalogue(index)
    arrivals = rainbow.arrival_boards(index)
    all_boards = {**catalog, **arrivals}
    active = [] if catalog_only else radar.fetch_all_rows("monitors", {"status": "eq.active", "profiles.status": "eq.active",
        "select": "id,filters,queue_generation,profiles!inner(status)", "order": "id.asc"})
    active = [m for m in active if eligible(m["filters"])
              and radar.monitor_combination_count(m["filters"]) <= radar.MAX_MONITOR_COMBINATIONS]
    boards, issues = {}, []
    needed = {group for m in active for group in board_requests(m["filters"], all_boards)}
    ordered = sorted(catalog.values(), key=lambda r: (r["from_pln"],r["destination"]))
    public_examples = [board["destination"] for board in ordered[:2]]
    for code in board_plan(public_examples, arrivals, needed, slot):
        try:
            time.sleep(1)
            boards[code] = rainbow.departures(site.read(rainbow.single_url(all_boards[code]["link"])),
                                               all_boards[code], now.astimezone(rainbow.WARSAW).date())
        except (OSError, ValueError) as exc:
            issues.append(code)
            print("Rainbow %s: %s" % (code, str(exc)[:120]), flush=True)
            if isinstance(exc, urllib.error.HTTPError) and exc.code in {403, 429, 503}:
                break
    for code in public_examples:
        catalog[code]["examples"] = featured(boards.get(code, []), now)
    public_count = sum(len(catalog[code]["examples"]) for code in public_examples)
    prev = radar.api("GET", "charter_catalog", params={"id":"eq.1", "select":"arrivals",
                     "checked_at":"gt." + (now - timedelta(hours=12)).isoformat()})
    arriving = arrival_catalog(arrivals, boards, prev[0].get("arrivals", []) if prev else [], now)
    radar.api("POST", "charter_catalog", body={
        "id": 1, "checked_at": stamp, "destinations": ordered, "arrivals":arriving
    }, params={"on_conflict": "id"})
    combos = {m["id"]: {(leg["destination"], dest, day) for leg, dest in first_legs(m["filters"], boards, now)
                        if dest for day in onward_days(leg)} for m in active}
    onward = {}
    for m in active:
        combos[m["id"]].update(key for _,key in feeder_plan(m["filters"],boards,now))
    to_check = rotated((k for keys in combos.values() for k in keys), MAX_ONWARD, slot)
    for key in to_check:
        if radar.google_scan_paused():
            break
        try:
            _, onward[key] = gflights.fetch_gf(*key, seat="economy")
        except gflights.BlockedError as exc:
            radar.register_google_block("doloty do czarterów", reason=exc)
            radar.report_controlled_pause()
            break
        except gflights.SourceCapacityError:
            break
        except (OSError, gflights.SourceParseError) as exc:
            print("Nie potwierdzono dolotu %s: %s" % (key[0:2], str(exc)[:100]), flush=True)
        time.sleep(1.5)
    count = 0
    for m in active:
        filters = m["filters"]
        items = build_results(filters, boards, onward, now)
        targets = wanted(filters, all_boards)
        # If all selected source reads failed, preserve the last good batch
        # (which expires automatically) rather than publishing a false zero.
        requests = board_requests(filters, all_boards)
        if requests and not any(set(group).issubset(boards) for group in requests):
            continue
        partial = not targets.issubset(boards) or not combos[m["id"]].issubset(onward)
        radar.api("POST", "monitor_charters", body={"monitor_id": m["id"], "generation": m["queue_generation"],
                  "checked_at": stamp, "partial": partial, "items": items}, params={"on_conflict": "monitor_id"})
        count += len(items)
    print("Czartery: kierunki %d, odczytane tablice %d, sprawdzone doloty %d, propozycje %d" %
          (len(catalog), len(boards), len(onward), count), flush=True)
    print("Datowane okazje katalogowe: %d; uprawnione monitory: %d; trasy/daty dolotu do sprawdzenia: %d" %
          (public_count, len(active), len(set().union(*combos.values()))), flush=True)
    for code in public_examples:
        for leg in catalog[code]["examples"][:1]:
            print("Publiczny bilet Rainbow: {origin} → {destination}, {date}, {price} PLN w jedną stronę".format(**leg), flush=True)
    fresh_inbound = [l for entry in arriving if entry.get("checked_at") == stamp for l in entry.get("examples", [])]
    print("Do Polski: %d sprawdzonych lotnisk, %d osobno wycenionych tras na 45 dni" %
          (len(arrivals.keys() & boards.keys()), len(fresh_inbound)), flush=True)
    for leg in sorted(fresh_inbound, key=lambda x:x["price"])[:2]:
        print("Bilet do Polski: {origin} → {destination}, {date}, {price} PLN".format(**leg), flush=True)
    if issues and not boards:
        raise RuntimeError("Nie udało się odczytać publicznych tablic: " + ", ".join(issues))
    if issues:
        print("::warning title=Rainbow::Częściowy odczyt tablic: " + ", ".join(issues), flush=True)


if __name__ == "__main__":
    run(catalog_only="--catalog-only" in sys.argv)
