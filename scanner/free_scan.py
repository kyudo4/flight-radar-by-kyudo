"""Independent, low-volume sources; never mark Google's queue as scanned."""
import hashlib
import os
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import friends_scanner as radar
import free_providers as providers
import rss


def rotated(groups, offset, limit):
    choices = sorted(groups)
    if not choices:
        return []
    i = offset % len(choices)
    return (choices[i:] + choices[:i])[:limit]


def load_scope(stats, now):
    today = now.astimezone(ZoneInfo("Europe/Warsaw")).date()
    monitors = radar.fetch_all_rows("monitors", {
        "status":"eq.active", "profiles.status":"eq.active", "select":"*,profiles!inner(status)",
        "or":"(expires_at.is.null,expires_at.gte."+today.isoformat()+")","order":"id.asc"})
    owners = defaultdict(list)
    rows = []
    monitors = [m for m in monitors if radar.monitor_combination_count(m.get("filters") or {}) <= radar.MAX_MONITOR_COMBINATIONS]
    for m in monitors:
        try:
            upcoming = radar.monitor_combinations(m, today)
        except (KeyError, ValueError, TypeError):
            stats["invalid"] += 1
            continue
        for row in upcoming:
            k = providers.key(row)
            if not owners[k]:
                rows.append(row)
            owners[k].append(m)
    stats.update(monitors=len(monitors), combinations=len(rows))
    return monitors, owners, rows


def news(rows, stats, retries, paused):
    # During a Google pause, skip even the two optional Google News feeds.
    feeds = [f for f in rss.FEEDS if not paused or urlsplit(f["url"]).hostname != "news.google.com"]
    rss.FEED_STATUS.clear()
    records = list(rss.read_feeds(retries, datetime.now(timezone.utc), feeds=feeds))
    stats.update(feeds=sum(bool(s.get("ok")) for s in rss.FEED_STATUS.values()), articles=len(records))
    hits = defaultdict(list)
    allowed = {urlsplit(feed["url"]).hostname for feed in feeds}
    routes = [dict(origin=a,destination=b) for a,b in {(r["origin"],r["destination"]) for r in rows}]
    for item in records:
        try:
            url = urlsplit(item["link"])
            if url.scheme != "https" or url.hostname not in allowed or url.username or len(item["link"])>1500:
                continue
            for key in rss.route_hints([item], routes):
                if len(hits[key]) < 3:
                    hits[key].append(dict(url=item["link"], title=item["title"][:180], source=item["source"]))
        except (ValueError, KeyError):
            continue
    return hits


def publish(monitors, provider, signals, checked, stats):
    payload = []
    for m in monitors:
        if m["id"] not in checked:
            continue
        items = signals.get(m["id"], [])
        items = sorted(items, key=lambda x:x.get("price", 0))[:40]
        payload.append(dict(monitor_id=m["id"],generation=m["queue_generation"],provider=provider,
                            checked_at=datetime.now(timezone.utc).isoformat(),items=items))
    if payload:
        radar.api("POST","radar_signals", body=payload, params={"on_conflict":"monitor_id,provider"})
        count = sum(len(row["items"]) for row in payload)
        stats["signals"] += count
        stats[provider+"_signals"] = count


def run_news(monitors, rows, owners, stats, previous, paused):
    retry = dict(previous.get("rss_retry") or {})
    hits = news(rows, stats, retry, paused)
    stats["rss_retry"] = retry
    if not stats["feeds"]:
        return
    signals = defaultdict(list)
    seen = set()
    for (a,b,_,_,cabin), matches in owners.items():
        for article in hits.get((a,b,cabin), []):
            for m in matches:
                k = m["id"], article["url"]
                if k not in seen:
                    signals[m["id"]].append(dict(article, origin=a, destination=b, cabin=cabin))
                    seen.add(k)
    publish(monitors, "rss", signals, {m["id"] for m in monitors}, stats)


def lead(k, price):
    a,b,day,back,cabin = k
    return dict(origin=a,destination=b,day=day,back=back,cabin=cabin,price=price)


def run_avia(monitors, owners, groups, stats, slot, candidates):
    token = os.environ.get("TRAVELPAYOUTS_TOKEN","").strip()
    if not token or not groups:
        stats["aviasales"] = "missing" if not token else "idle"
        return
    signals, checked = defaultdict(list), set()
    stats["aviasales"] = "ok"
    for group in rotated(groups, slot*12, 12):
        try:
            records = providers.aviasales(token, group, groups[group])
            stats["avia_calls"] += 1
            stats["avia_prices"] = stats.get("avia_prices", 0) + len(records)
            for k in groups[group]:
                checked.update(m["id"] for m in owners[k])
            for k, price, row in records:
                for m in owners[k]:
                    f = m["filters"]
                    if price <= f["budget_pln"] and providers.fits_cached(f, row, k[3]):
                        candidates[k] = min(candidates.get(k, price), price)
                        signals[m["id"]].append(lead(k,price))
            time.sleep(1)
        except Exception as exc:
            stats["aviasales"] = "partial" if stats["avia_calls"] else "error"
            print("Aviasales:", type(exc).__name__, exc.code if isinstance(exc, HTTPError) else "")
            break
    publish(monitors, "aviasales", signals, checked, stats)

def verify(k, owners, secret, stats):
    a,b,day,back,cabin = k
    task = dict(origin=a,dest=b,date=day,return_date=back or None,cabin=cabin,
                trip_type="round_trip" if back else "one_way")
    history, preferences = {}, {}
    seen, skipped = set(), set()
    for flight in sorted(providers.details(secret, stats, k, owners), key=lambda x:x["price_pln"]):
        fingerprint = radar.offer_fingerprint(task, flight)
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        for m in owners:
            mid = m["id"]
            if mid in skipped:
                continue
            try:
                f = m["filters"]
                if not radar.budget_ok(flight,f) or not radar.quality(flight,f):
                    continue
                if mid not in history:
                    current = radar.api("GET","monitors",params={"id":"eq."+mid, "status":"eq.active",
                        "queue_generation":"eq."+str(m["queue_generation"]), "select":"id,profiles!inner(status)",
                        "profiles.status":"eq.active"})
                    if not current:
                        skipped.add(mid)
                        continue
                    if m["user_id"] not in preferences:
                        preferences[m["user_id"]] = radar.fetch_preferences(m["user_id"])
                    history[mid] = radar.fetch_existing(mid)
                count, queued = radar.process_candidate(m, task, flight, history[mid],preferences[m["user_id"]])
                stats["verified"] += count
                stats["queued"] = stats.get("queued",0) + queued
            except Exception as exc:
                # Do not let one owner's storage failure suppress other monitors.
                if mid not in history:
                    skipped.add(mid)
                stats["serpapi"] = "partial"
                stats["match_errors"] = stats.get("match_errors",0) + 1
                print("Zapis dopasowania:",type(exc).__name__)


def group_tag(k):
    return hashlib.sha256("|".join(k).encode()).hexdigest()[:16]


def choose_calendar(groups, owners, candidates, ranking, slot, previous):
    # One exploratory turn per four slots. Advance its own cursor instead of
    # stepping by four, which would skip groups when the count is even.
    if slot % 4 == 1:
        return rotated(groups, slot//4, 1)[0], "rotation"
    failed = {tuple(k) for row in ranking.values() for k in row.get("failed_keys", [])}
    def rank(g):
        keys = groups[g]
        wait = max((ranking.get(m["id"],{}).get("wait_hours",0) for k in keys for m in owners[k]),default=0)
        recovery = slot % 4 == 3 and bool(failed.intersection(keys))
        return (group_tag(g) == previous.get("calendar_tag"), not recovery,
                not any(k in candidates for k in keys), not bool(failed.intersection(keys)),
                -wait if wait>=24 else 0)
    group = min(rotated(groups,slot,len(groups)),key=rank)
    _, _, no_price, no_error, wait = rank(group)
    mode = ("recovery" if slot % 4 == 3 and not no_error else "signal" if not no_price else
            "recovery" if not no_error else "waiting" if wait else "rotation")
    return group, mode


def best_lead(candidates, owners, previous):
    return min(candidates, key=lambda k: (group_tag(k)==previous.get("lead_tag"),
               candidates[k]/max(m["filters"]["budget_pln"] for m in owners[k]), k))


def run_serp(monitors, owners, groups, stats, slot, candidates, paused, ranking=None, previous=None):
    secret = os.environ.get("SERPAPI_KEY","").strip()
    if not secret or not groups or paused:
        stats["serpapi"] = "missing" if not secret else "paused" if paused else "idle"
        return
    signals, checked = defaultdict(list), set()
    stats["serpapi"] = "ok"
    previous = previous or {}
    try:
        # A dated price can go straight to full verification. Leave two
        # calendar turns for discovery and recovery even with many hints.
        if candidates and slot % 4 in (0,2):
            k = best_lead(candidates, owners, previous)
            stats.update(strategy="direct", lead_tag=group_tag(k))
            verify(k, owners[k], secret, stats)
            return
        # Calendar operates on one route and cabin. For returns fix only the
        # outbound date, never the stay length. Do not mix in adjacent dates.
        group, mode = choose_calendar(groups,owners,candidates,ranking or {},slot,previous)
        stats.update(strategy=mode, calendar_tag=group_tag(group))
        keys = groups[group]
        stops = [0 if m["filters"].get("direct_only") else m["filters"].get("max_stops")
                 for k in keys for m in owners[k]]
        cap = max(stops) if None not in stops else None
        prices = providers.calendar_prices(secret,stats,keys,cap)
        for k in keys:
            checked.update(m["id"] for m in owners[k])
        for k, price in prices.items():
            for m in owners[k]:
                if price <= m["filters"]["budget_pln"]:
                    signals[m["id"]].append(lead(k,price))
                    candidates[k] = min(price, candidates.get(k, price))
        publish(monitors, "calendar", signals, checked, stats)
        if candidates:
            # Keep the verification aligned with the selected calendar.
            # Only fall back to another route if there is no affordable lead.
            selected = {k:candidates[k] for k in keys if k in candidates}
            if mode == "recovery":
                failed = {tuple(key) for row in (ranking or {}).values() for key in row.get("failed_keys", [])}
                selected = {k:p for k,p in selected.items() if k in failed} or selected
            k = best_lead(selected or candidates, owners, previous)
            stats["lead_tag"] = group_tag(k)
            verify(k, owners[k], secret, stats)
    except providers.QuotaStop as e:
        stats["serpapi"] = str(e)


def current_leads(slot, owners):
    """Re-use this slot's cached leads when SerpApi is activated separately."""
    since = datetime.fromtimestamp(slot * 21600, timezone.utc)
    rows = radar.api("GET","radar_signals",params={"provider":"eq.aviasales",
        "select":"monitor_id,generation,items","checked_at":"gte."+since.isoformat()})
    candidates = {}
    for row in rows:
        for item in row["items"]:
            k = item["origin"],item["destination"],item["day"],item.get("back") or "",item["cabin"]
            price = item.get("price")
            if providers.positive(price) and any(m["id"] == row["monitor_id"] and
                    m["queue_generation"] == row["generation"] and price <= m["filters"]["budget_pln"]
                    for m in owners.get(k, [])):
                candidates[k] = min(price, candidates.get(k, price))
    return candidates


def activate_missing(now, review=False):
    # Do not replay completed work or reset the pilot's counters.
    slot = int(now.timestamp()) // 21600
    params = {"slot":"eq."+str(slot)}
    rows = radar.api("GET","radar_batches",params={**params, "select":"stats"})
    stats = rows[0]["stats"] if rows else None
    if not stats:
        return None
    keys = {"aviasales":"TRAVELPAYOUTS_TOKEN","serpapi":"SERPAPI_KEY"}
    pending = {name for name, key in keys.items()
               if stats.get(name) == "missing" and os.environ.get(key,"").strip()}
    # At most one recovery of a failed calendar, never after verification.
    retry = (stats.get("serpapi") == "error" and not stats.get("calendar_retry")
             and stats.get("strategy") != "direct"
             and stats.get("requests") == 1 and not stats.get("calendars")
             and bool(os.environ.get("SERPAPI_KEY","").strip()))
    if retry:
        pending.add("serpapi")
    if review and "reconciled" not in stats and not stats.get("review_started"):
        pending.add("review")
    if not pending:
        return None
    reserved = dict(stats)
    if retry:
        reserved["calendar_retry"] = True
    for name in pending:
        if name == "review":
            params["stats->>reconciled"] = "is.null"
            params["stats->>review_started"] = "is.null"
            reserved["review_started"] = True
            continue
        params["stats->>"+name] = "eq."+stats[name]
        reserved[name] = "running"
    if radar.api("PATCH","radar_batches",params=params,body={"stats":reserved}):
        return slot, reserved, pending


def review_matches(monitors, stats):
    """Local fare reconciliation only: no Google/API lookup, including while paused."""
    prefs, sent, errors = {}, 0, 0
    for monitor in monitors:
        try:
            ids = radar.reconcile_existing_monitor_matches(monitor)
            if not ids:
                continue
            uid = monitor["user_id"]
            if uid not in prefs:
                prefs[uid] = radar.fetch_preferences(uid)
            sent += radar.enqueue_reconciled_alerts(monitor, ids, prefs[uid])
        except Exception as exc:
            errors += 1
            print("Kontrola dopasowań:", type(exc).__name__)
    stats["reconciled"] = stats.get("reconciled",0) + sent
    stats["reconcile_errors"] = errors
    stats.pop("review_started",None)


def run(review=False):
    slot = radar.api("POST","rpc/start_radar_batch",body={})
    now = datetime.now(timezone.utc)
    if type(slot) is int:
        pending = {"aviasales","serpapi","rss"}
        stats = dict(feeds=0, signals=0, verified=0, calendars=0, dates=0, requests=0, invalid=0, avia_calls=0)
    else:
        activation = activate_missing(now, review)
        if not activation:
            print("Źródła dodatkowe: sprawdzono już w tym oknie.")
            return
        slot, stats, pending = activation
        print("Aktywacja:", ", ".join(sorted(pending)))
    queued_before = stats.get("queued",0) + stats.get("reconciled",0)
    scope = {"invalid":0}
    monitors, owners, rows = load_scope(scope, now)
    stats.update(scope)
    calendars, avia = providers.group_queries(rows)
    stats["calendar_groups"] = len(calendars)
    prior = radar.api("GET", "radar_batches", params={"select":"stats","stats":"not.is.null","order":"slot.desc","limit":1}) if "rss" in pending else []
    previous = prior[0]["stats"] if prior else {}
    try:
        paused = radar.google_scan_paused()
    except Exception:
        paused = True
    stats["google_paused"] = paused
    ranking = radar.priority_context() if "serpapi" in pending and not paused else {}
    candidates = {}
    for provider, fn, args in (
        ("rss",run_news,(monitors,rows,owners,stats,previous,paused)),
        ("aviasales",run_avia,(monitors,owners,avia,stats,slot,candidates)),
        ("serpapi",run_serp,(monitors,owners,calendars,stats,slot,candidates,paused,ranking,previous))):
        if provider not in pending:
            continue
        try:
            if provider == "serpapi" and "aviasales" not in pending and not paused:
                candidates.update(current_leads(slot, owners))
            fn(*args)
        except Exception as exc:
            # URLs in HTTP exceptions may contain API keys. Never output them.
            stats[provider] = "error"
            print(provider, type(exc).__name__)
    if review:
        review_matches(monitors, stats)
        if pending == {"review"}:
            # The first pilot slot predated per-provider counters. Attribute
            # saved hints only if they still account for the full batch.
            since = datetime.fromtimestamp(slot * 21600, timezone.utc)
            try:
                saved = radar.api("GET","radar_signals",params={"select":"provider,items",
                    "checked_at":"gte."+since.isoformat()})
                if sum(len(r["items"]) for r in saved) == stats["signals"]:
                    for provider in ("aviasales","rss","calendar"):
                        stats[provider+"_signals"] = sum(len(r["items"]) for r in saved if r["provider"] == provider)
            except Exception as exc:
                print("Podział wskazówek niedostępny:",type(exc).__name__)
        secret = os.environ.get("SERPAPI_KEY","").strip()
        if secret and not paused:
            try:
                providers.account_snapshot(secret,stats)
            except providers.QuotaStop as exc:
                stats["serpapi"] = str(exc)
            except Exception as exc:
                print("Stan konta niedostępny:",type(exc).__name__)
    try:
        fresh = radar.api("GET","charter_catalog",params={"select":"id","checked_at":"gt."+(now-timedelta(hours=12)).isoformat()})
        stats["rainbow"] = "fresh" if fresh else "stale"
    except Exception:
        stats["rainbow"] = "unknown"
    radar.api("PATCH","radar_batches",params={"slot":"eq."+str(slot)},body={"stats":stats})
    if stats.get("queued",0) + stats.get("reconciled",0) > queued_before and os.getenv("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            print("deliver=true", file=output)
    if stats.get("reconcile_errors") or stats.get("match_errors") or "error" in (stats.get("aviasales"),stats.get("serpapi")):
        print("::warning title=Flight Radar::Niepełny odczyt lub błąd dopasowań. Sprawdź panel źródeł.")
    print("Radar:", {k:v for k,v in stats.items() if k not in {"rss_retry","account","lead_tag","calendar_tag"}})
    print("Test 168 h:", radar.api("GET","radar_pilot",params={"select":"started_at","id":"eq.1"}))


if __name__ == "__main__":
    run(review=True)
