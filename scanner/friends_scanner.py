#!/usr/bin/env python3
"""Wspólny skaner Flight Radar by Kyudo: stan i dane są wyłącznie w Supabase."""
import hashlib
import html
import json
import math
import os
import statistics
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import gflights
import google_incidents
import rss
import telegram_io
import telegram_delivery

SUPABASE_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SERVICE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
TG_TOKEN = os.environ.get("TG_BOT_TOKEN", "")
INITIAL_STANDARD = max(1, min(1000, int(os.environ.get("MAX_STANDARD_QUERIES", "800"))))
INITIAL_FIRST = max(1, min(200, int(os.environ.get("MAX_FIRST_QUERIES", "150"))))
MAX_STANDARD = INITIAL_STANDARD
MAX_FIRST = INITIAL_FIRST
MAX_AIRPORTS_PER_SIDE = 5
MAX_MONITOR_COMBINATIONS = 200
MAX_MONITOR_DATE_WINDOW_DAYS = 14
SCAN_INTERVAL_HOURS = 6
FORCE_SCAN = os.environ.get("FORCE_SCAN", "false").lower() == "true"
OVERRIDE_SCAN_LEASE = os.environ.get("OVERRIDE_SCAN_LEASE", "false").lower() == "true"
FULL_QUEUE_SCAN = os.environ.get("FULL_QUEUE_SCAN", "false").lower() == "true"
TARGET_MONITOR_NAME = os.environ.get("TARGET_MONITOR_NAME", "").strip().casefold()
FULL_QUEUE_STANDARD_LIMIT = max(1, min(1000, int(os.environ.get("FULL_QUEUE_STANDARD_LIMIT", "800"))))
FULL_QUEUE_FIRST_LIMIT = max(1, min(200, int(os.environ.get("FULL_QUEUE_FIRST_LIMIT", "150"))))
PROCESS_TELEGRAM_ONLY = os.environ.get("PROCESS_TELEGRAM_ONLY", "false").lower() == "true"
RESERVED_RUN_ID = os.environ.get("RESERVED_RUN_ID", "").strip()
REQUEST_DELAY_SECONDS = max(0.5, min(5.0, float(os.environ.get("GOOGLE_REQUEST_DELAY_SECONDS", "1.5"))))
MAX_SCAN_RUNTIME_SECONDS = max(60, min(21600, int(os.environ.get("MAX_SCAN_RUNTIME_SECONDS", "3000"))))
PROGRESS_UPDATE_EVERY = max(1, min(50, int(os.environ.get("SCAN_PROGRESS_EVERY", "5"))))
FETCH_RETRIES = 2
PREFERENCE_FETCH_RETRIES = 3
STALE_AFTER_HOURS = 24
PRICE_HISTORY_LAST = {}
STALE_SCHEMA_SUPPORTED = None
ASIA_DESTINATION_CODES = frozenset({
    "BKK", "SIN", "KUL", "HKG", "HAN", "SGN", "HND", "NRT", "KIX", "ICN",
})
AIRPORTS_FILE = Path(__file__).resolve().parents[1] / "site" / "airports.json"
AIRPORT_NAME_OVERRIDES = {
    "GDN": "Gdańsk", "WAW": "Warszawa", "POZ": "Poznań", "OSL": "Oslo",
    "ARN": "Sztokholm", "CPH": "Kopenhaga", "VIE": "Wiedeń", "BUD": "Budapeszt",
    "MXP": "Mediolan", "IST": "Stambuł", "BKK": "Bangkok", "SIN": "Singapur",
    "KUL": "Kuala Lumpur", "HKG": "Hongkong", "HAN": "Hanoi", "SGN": "Ho Chi Minh",
    "HND": "Tokio", "NRT": "Tokio", "ICN": "Seul", "MNL": "Manila",
    "MXA": "Manila, Arkansas",
}


def load_airport_codes():
    try:
        return set(json.loads(AIRPORTS_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return set()


VALID_AIRPORT_CODES = load_airport_codes()


def load_airport_names():
    try:
        data = json.loads(AIRPORTS_FILE.read_text(encoding="utf-8"))
        return {str(code).upper(): str(name).strip() for code, name in data.items() if str(name).strip()}
    except (OSError, ValueError, TypeError):
        return {}


AIRPORT_NAMES = load_airport_names()


def airport_label(value):
    code = str(value or "").strip().upper()
    city = AIRPORT_NAME_OVERRIDES.get(code) or AIRPORT_NAMES.get(code)
    return "%s (%s)" % (city, code) if city and city.upper() != code else code


def route_label(value):
    return " → ".join(airport_label(part) for part in str(value or "").split("→"))


def log(text):
    print("[%s] %s" % (datetime.utcnow().isoformat(timespec="seconds"), text), flush=True)


def scan_progress(total, selected, completed):
    return {"due_count": total, "selected_count": selected,
            "deferred_count": max(0, total - completed),
            "coverage_percent": round(100 * completed / total, 2) if total else 0}


def update_scan_progress(run_id, query_count, offer_count, progress):
    """Expose bounded progress without making a failed status write fatal."""
    try:
        api("PATCH", "scan_runs", body={
            "query_count": query_count,
            "offer_count": offer_count,
            **progress,
            "status": "running",
        }, params={"id": "eq." + run_id})
    except Exception as exc:
        log("Nie udało się zapisać postępu skanu: %s" % str(exc)[:120])


def api(method, path, body=None, params=None):
    if not SUPABASE_URL or not SERVICE_KEY:
        raise RuntimeError("Brak SUPABASE_URL albo SUPABASE_SERVICE_ROLE_KEY")
    url = SUPABASE_URL + "/rest/v1/" + path
    query_params = {key: value for key, value in (params or {}).items() if not str(key).startswith("_")}
    if query_params:
        url += "?" + urllib.parse.urlencode(query_params, doseq=True)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("apikey", SERVICE_KEY)
    req.add_header("Authorization", "Bearer " + SERVICE_KEY)
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json")
    if body is not None:
        preference = "return=representation"
        if params and "on_conflict" in params:
            resolution = params.get("_resolution", "merge-duplicates")
            preference = "resolution=%s,return=representation" % resolution
        req.add_header("Prefer", preference)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else []
    except urllib.error.HTTPError as exc:
        # PostgREST otherwise exposes only "HTTP Error 400", which hides the
        # constraint or column that rejected a particular candidate. Preserve
        # a bounded response body so the next scan can be diagnosed safely.
        try:
            detail = exc.read().decode("utf-8", "replace").strip()
        except Exception:
            detail = ""
        if detail:
            detail = " %s" % detail[:240]
        raise urllib.error.HTTPError(exc.url, exc.code, "%s%s" % (exc.reason, detail), exc.hdrs, None) from exc


def telegram(method, payload):
    if not TG_TOKEN:
        return None
    req = urllib.request.Request("https://api.telegram.org/bot%s/%s" % (TG_TOKEN, method), data=json.dumps(payload).encode(), method="POST")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=25) as resp:
        return json.loads(resp.read())


def parse_date(value):
    return datetime.strptime(value, "%Y-%m-%d").date()


def date_range(filters):
    start = parse_date(filters.get("from"))
    end = parse_date(filters.get("to") or filters.get("from"))
    if end < start:
        return []
    if (end - start).days + 1 > MAX_MONITOR_DATE_WINDOW_DAYS:
        return []
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def trip_type(filters):
    return "round_trip" if str((filters or {}).get("trip_type") or "one_way").lower() == "round_trip" else "one_way"


def valid_return_dates(filters, departure):
    """Zwraca tylko powroty zgodne z zakresem i długością pobytu."""
    if trip_type(filters) != "round_trip":
        return [None]
    return_from = parse_date(filters.get("return_from"))
    return_to = parse_date(filters.get("return_to") or filters.get("return_from"))
    if return_to < return_from or (return_to - return_from).days + 1 > MAX_MONITOR_DATE_WINDOW_DAYS:
        return []
    return [candidate for candidate in (return_from + timedelta(days=i) for i in range((return_to - return_from).days + 1))
            if (candidate - departure).days >= 1]


def monitor_combination_count(filters):
    """Zwraca bezpieczny górny limit kombinacji przed materializacją kolejki."""
    origins = {str(x).upper() for x in (filters or {}).get("origins", []) if x}
    destinations = {str(x).upper() for x in (filters or {}).get("destinations", []) if x}
    try:
        departure_days = (parse_date(filters["to"]) - parse_date(filters["from"])).days + 1
        if departure_days < 1 or departure_days > MAX_MONITOR_DATE_WINDOW_DAYS:
            return 0
        cabins = (filters.get("cabins") if isinstance(filters.get("cabins"), list)
                  else [filters.get("cabin") or "BUSINESS"])
        cabin_count = len({str(value).upper() for value in cabins if value})
        if trip_type(filters) == "round_trip":
            return_days = (parse_date(filters["return_to"]) - parse_date(filters["return_from"])).days + 1
            if return_days < 1 or return_days > MAX_MONITOR_DATE_WINDOW_DAYS:
                return 0
            return (len(origins) * len(destinations) *
                    valid_round_trip_pair_count(filters) * max(1, cabin_count))
        return len(origins) * len(destinations) * departure_days * max(1, cabin_count)
    except (KeyError, TypeError, ValueError):
        return 0


def valid_round_trip_pair_count(filters):
    """Count only return dates that are after their outbound date."""
    departure_start = parse_date(filters["from"])
    departure_end = parse_date(filters["to"])
    return_start = parse_date(filters["return_from"])
    return_end = parse_date(filters["return_to"])
    total = 0
    departure = departure_start
    while departure <= departure_end:
        first_valid_return = max(return_start, departure + timedelta(days=1))
        if first_valid_return <= return_end:
            total += (return_end - first_valid_return).days + 1
        departure += timedelta(days=1)
    return total


def monitor_combinations(monitor, as_of_date=None):
    """Expand a monitor into future queue items.

    ``as_of_date`` is injectable for deterministic tests. Production callers
    leave it unset and therefore use the real current date.
    """
    f = monitor.get("filters") or {}
    origins = sorted({x.upper() for x in f.get("origins", []) if x})
    destinations = sorted({x.upper() for x in f.get("destinations", []) if x})
    effective_today = as_of_date or date.today()
    dates = [day for day in date_range(f) if day >= effective_today]
    raw_cabins = f.get("cabins") if isinstance(f.get("cabins"), list) else [f.get("cabin") or "BUSINESS"]
    cabins = sorted({str(value).lower().replace("_", "-") for value in raw_cabins if str(value).upper() in {"BUSINESS", "FIRST", "PREMIUM_ECONOMY", "ECONOMY"}})
    if (not origins or not destinations or not dates
            or len(origins) > MAX_AIRPORTS_PER_SIDE
            or len(destinations) > MAX_AIRPORTS_PER_SIDE
            or monitor_combination_count(f) > MAX_MONITOR_COMBINATIONS
            or (VALID_AIRPORT_CODES and any(code not in VALID_AIRPORT_CODES for code in origins + destinations))):
        return []
    return [{"monitor_id": monitor["id"], "origin": origin, "destination": destination,
             "travel_date": day.isoformat(),
             "return_date": return_date.isoformat() if return_date else None,
             "trip_type": trip_type(f), "cabin": cabin}
            for origin in origins for destination in destinations for day in dates
            for return_date in valid_return_dates(f, day) for cabin in cabins]


def task_from_item(item):
    return {"origin": item["origin"], "dest": item["destination"], "date": item["travel_date"],
            "return_date": item.get("return_date"), "trip_type": item.get("trip_type") or ("round_trip" if item.get("return_date") else "one_way"),
            "cabin": item["cabin"].lower().replace("_","-"), "item_ids": [item["id"]], "monitor_ids": [item["monitor_id"]],
            "user_ids": [item["user_id"]]}


def tasks_from_items(items):
    """Collapse queue rows into the unique source queries they represent."""
    tasks_by_key = {}
    for item in items:
        task = task_from_item(item)
        key = task_key(task)
        tasks_by_key.setdefault(key, {**task, "item_ids": [], "monitor_ids": [], "user_ids": []})
        tasks_by_key[key]["item_ids"].extend(task["item_ids"])
        tasks_by_key[key]["monitor_ids"].extend(task["monitor_ids"])
        tasks_by_key[key]["user_ids"].extend(task["user_ids"])
    return list(tasks_by_key.values())


def sync_monitor_scan_items(monitor):
    """Materializuje każdą kombinację monitora jako niezależną pozycję kolejki."""
    desired = monitor_combinations(monitor)
    try:
        # Database-side reconciliation is atomic and idempotent.  It prevents
        # a concurrent monitor update from producing a false HTTP 409.
        result = api("POST", "rpc/sync_monitor_scan_items", body={
            "p_monitor_id": monitor["id"],
            "p_items": desired,
        })
        if isinstance(result, dict):
            desired_count = int(result.get("desired_count", len(desired)))
            queue_count = int(result.get("queue_count", desired_count))
            if desired_count != queue_count:
                raise RuntimeError(
                    "Niepełna kolejka monitora: oczekiwano %d, zapisano %d"
                    % (desired_count, queue_count)
                )
        return
    except urllib.error.HTTPError as exc:
        # Additive deployment: keep the old path working until migration 008
        # reaches production.  Other HTTP errors must remain visible.
        if exc.code not in {400, 404}:
            raise
        if any(marker in str(exc) for marker in ("Niepełna kolejka", "Kolejka zawiera nieprawidłową", "Kolejka monitora przekracza")):
            raise
    existing = fetch_all_rows("monitor_scan_items", {
        "monitor_id": "eq." + monitor["id"],
        "select": "id,origin,destination,travel_date,return_date,trip_type,cabin",
        "order": "created_at.asc,id.asc",
    })
    desired_keys = {(x["origin"], x["destination"], x["travel_date"], x.get("return_date"), x["trip_type"], x["cabin"]) for x in desired}
    stale = [x["id"] for x in existing if (x["origin"], x["destination"], x["travel_date"], x.get("return_date"), x.get("trip_type") or ("round_trip" if x.get("return_date") else "one_way"), x["cabin"]) not in desired_keys]
    for offset in range(0, len(stale), 500):
        ids = ",".join(stale[offset:offset + 500])
        if ids:
            api("DELETE", "monitor_scan_items", params={"id": "in.(%s)" % ids})
    existing_keys = {(x["origin"], x["destination"], x["travel_date"], x.get("return_date"), x.get("trip_type") or ("round_trip" if x.get("return_date") else "one_way"), x["cabin"]) for x in existing}
    missing = [x for x in desired if (x["origin"], x["destination"], x["travel_date"], x.get("return_date"), x["trip_type"], x["cabin"]) not in existing_keys]
    for offset in range(0, len(missing), 500):
        batch = missing[offset:offset + 500]
        if not batch:
            continue
        # Missing rows were resolved against the complete key above. The
        # one-way and round-trip partial indexes intentionally have different
        # conflict targets, so a plain insert is safer than pretending there
        # is one universal PostgREST on_conflict target.
        try:
            api("POST", "monitor_scan_items", body=batch)
        except urllib.error.HTTPError as exc:
            if exc.code != 409:
                raise
            # Rare race with an edit trigger: retry individually and accept a
            # 409 only after the exact queue row is confirmed to exist.
            for item in batch:
                try:
                    api("POST", "monitor_scan_items", body=item)
                except urllib.error.HTTPError as item_exc:
                    if item_exc.code != 409 or not _scan_item_exists(item):
                        raise


def refresh_monitor_status(monitor_id):
    """Synchronize the human-facing monitor timestamps with its queue."""
    try:
        return api("POST", "rpc/refresh_monitor_scan_status", body={"p_monitor_id": monitor_id})
    except Exception as exc:
        # Queue processing remains valid even if the cosmetic summary cannot
        # be updated. The next run repairs it again.
        log("Nie udało się odświeżyć statusu monitora %s: %s" % (monitor_id, str(exc)[:120]))
        return None


def _scan_item_exists(item):
    params = {
        "monitor_id": "eq." + item["monitor_id"],
        "origin": "eq." + item["origin"],
        "destination": "eq." + item["destination"],
        "travel_date": "eq." + item["travel_date"],
        "trip_type": "eq." + item["trip_type"],
        "cabin": "eq." + item["cabin"],
        "return_date": ("eq." + item["return_date"]) if item.get("return_date") else "is.null",
        "select": "id",
        "limit": "1",
    }
    return bool(api("GET", "monitor_scan_items", params=params))


def scanner_warning(flag, message):
    print("::warning title=Google Flights::" + message, flush=True)
    if os.getenv("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            print(flag + "=true", file=output)


def report_controlled_pause():
    """Only call after persisting the Google block and preserving the queue."""
    scanner_warning("google_paused", "Przerwa 6 h po blokadzie. Kolejka zachowana.")


class CandidateVerificationDeferred(RuntimeError):
    """The candidate may fit, but the exact rendered source must be retried."""


def force_due_scan_items(monitors, now):
    """Ręczny workflow omija oczekiwanie na kolejny zaplanowany cykl."""
    monitor_ids = [monitor["id"] for monitor in monitors if monitor.get("id")]
    if not monitor_ids:
        return
    stamp = now.isoformat() + "Z"
    ids = ",".join(monitor_ids)
    api("PATCH", "monitor_scan_items", body={"next_scan_at": stamp},
        params={"monitor_id": "in.(%s)" % ids})
    api("PATCH", "monitors", body={"next_scan_at": stamp},
        params={"id": "in.(%s)" % ids})


def fetch_due_scan_items(active_ids, now):
    if not active_ids:
        return []
    base_params = {
        "monitor_id": "in.(%s)" % ",".join(active_ids),
        "or": "(next_scan_at.is.null,next_scan_at.lte.%s)" % (now.isoformat() + "Z"),
        "select": "*",
        "order": "next_scan_at.asc,created_at.asc,id.asc",
    }
    if os.getenv("FAILED_ONLY") == "true":
        base_params.pop("or")
        base_params["last_report->>failed"] = "eq.1"
    # Pobieramy kolejkę stronami, żeby duża liczba monitorów nie obcinała
    # późniejszych użytkowników na stałym limicie jednego zapytania REST.
    # Supabase/PostgREST commonly caps a single response at 1000 rows even if
    # a larger limit is requested. Using that size guarantees the next page is
    # fetched instead of mistaking the server cap for the end of the queue.
    return fetch_all_rows("monitor_scan_items", base_params, page_size=1000)


def fetch_scan_queue_summary():
    """Read stable queue metrics separately from the due workset.

    ``due_count`` in a scan run is the number of unique Google queries after
    deduplication. It is intentionally not the same as the number of stored
    monitor rows, so both values must be recorded to avoid confusing queue
    sizes between runs.
    """
    try:
        summary = api("POST", "rpc/scan_queue_summary", body={})
        return summary if isinstance(summary, dict) else {}
    except Exception as exc:
        # The migration is additive. Older deployments can still scan and use
        # the due workset; they simply do not get the extra queue counters.
        log("Nie udało się odczytać pełnych statystyk kolejki: %s" % str(exc)[:120])
        return {}


def previous_scan_state():
    return google_incidents.previous_state(api)


def google_incident_state(previous, *, unavailable, clean_batch, idle, at):
    """Keep the original Telegram deduplication key until two clean batches."""
    incident = previous.get("google_incident_at")
    if not incident:
        return (at if unavailable else None), 0
    clean_scans = previous.get("google_clean_scans", 0)
    if idle and not unavailable:
        return incident, clean_scans
    if not clean_batch or unavailable:
        return incident, 0
    if clean_scans >= 1:
        return None, 0
    return incident, 1


def fetch_all_rows(path, params, page_size=1000):
    """Read every PostgREST page so history-dependent rules stay durable."""
    result = []
    offset = 0
    while True:
        page = api("GET", path, params={**params, "limit": str(page_size), "offset": str(offset)})
        result.extend(page)
        if len(page) < page_size:
            return result
        offset += page_size


# Persist the stage, not just the effective limit: hourly and manual scans
# have different caps. Never let a manual full pass skip the recovery steps.
RECOVERY_LIMITS = ((4, 1), (8, 2), (16, 3), (32, 5), (64, 10), (120, 18),
                   (200, 30), (300, 45), (400, 60), (550, 90), (700, 120))


def recovery_stage(recent):
    """Require two completed batches. Tolerate isolated source errors only."""
    if not recent:
        return 0
    latest = recent[0]
    if latest.get("blocked") or latest.get("status") == "blocked":
        return 0
    stage = (latest.get("sources") or {}).get("recovery_stage")
    if not isinstance(stage, int) or not 0 <= stage <= len(RECOVERY_LIMITS):
        return 0
    if stage == len(RECOVERY_LIMITS):
        return stage
    attempted = failures = affected = 0
    for row in recent[:2]:
        source = row.get("sources") or {}
        failed = row.get("failed_count")
        count = row.get("query_count")
        if (row.get("blocked") or row.get("status") not in {"ok", "partial"}
                or source.get("recovery_stage") != stage or source.get("degraded")
                or not count or count != row.get("selected_count")
                or failed is None or failed != source.get("google_errors", 0)
                or source.get("google") != ("partial" if failed else "ok")
                or failed * 5 > count):
            return stage
        attempted += count
        failures += failed
        affected += int(failed > 0)
    return stage + 1 if len(recent) >= 2 and affected < 2 and failures * 10 <= attempted else stage


def adaptive_query_limits():
    try:
        # Empty runs, paused jobs and unrelated errors cannot hide a block.
        recent = api("GET", "scan_runs", params={
            "select": "status,blocked,query_count,selected_count,failed_count,sources",
            "or": "(status.eq.blocked,blocked.eq.true,query_count.gt.0)",
            "finished_at": "not.is.null", "order": "finished_at.desc", "limit": "2",
        })
        stage = recovery_stage(recent)
        # A pair of small successful runs must not erase a recent block.
        if stage > 1:
            since = datetime.now(timezone.utc) - timedelta(hours=24)
            if api("GET", "scan_runs", params={
                "select": "id", "or": "(status.eq.blocked,blocked.eq.true)",
                "finished_at": "gte." + since.isoformat(), "limit": "1",
            }):
                stage = 1
                log("Blokada w ostatniej dobie: utrzymuję limit do 8 + 2 First.")
    except Exception as exc:
        log("Brak historii skanów (%s); używam limitu kontrolnego" % type(exc).__name__)
        stage = 0
    if stage < len(RECOVERY_LIMITS):
        standard, first = RECOVERY_LIMITS[stage]
        return {"standard": min(INITIAL_STANDARD, standard), "first": min(INITIAL_FIRST, first),
                "stage": stage}
    if FULL_QUEUE_SCAN:
        return {"standard": FULL_QUEUE_STANDARD_LIMIT, "first": FULL_QUEUE_FIRST_LIMIT, "stage": stage}
    return {"standard": INITIAL_STANDARD, "first": INITIAL_FIRST, "stage": stage}


def mark_stale_offers():
    """Oznacza ceny, których Google nie potwierdził przez dobę jako nieaktualne."""
    global STALE_SCHEMA_SUPPORTED
    if STALE_SCHEMA_SUPPORTED is False:
        return
    cutoff = (datetime.utcnow() - timedelta(hours=STALE_AFTER_HOURS)).isoformat() + "Z"
    try:
        # Older Supabase projects may not have applied the quality migration
        # yet. Detect that once and keep scanning with the legacy offer shape
        # instead of emitting the same HTTP 400 on every run.
        api("GET", "flight_offers", params={
            "select": "id,verification_status",
            "limit": "1",
        })
        STALE_SCHEMA_SUPPORTED = True
        api("PATCH", "flight_offers", body={"verification_status": "stale", "verification_note": "Brak potwierdzenia ceny od ponad 24 godzin"},
            params={"last_seen_at": "lt." + cutoff, "verification_status": "neq.stale"})
    except urllib.error.HTTPError as exc:
        if exc.code == 400:
            STALE_SCHEMA_SUPPORTED = False
            log("Pomijam oznaczanie starych ofert: baza nie ma jeszcze migracji jakości ofert")
            return
        raise
    except Exception as exc:
        # Czyszczenie pomocnicze nie może zatrzymać skanowania ofert.
        log("Nie udało się oznaczyć starych ofert: %s" % str(exc)[:120])


def can_mark_stale_after_scan(*, selected_tasks, total_tasks, executed_tasks,
                              successful_google_tasks, failed_google_tasks,
                              blocked, source_degraded, source_capacity_reached,
                              runtime_limit_reached, sync_errors, task_errors=None):
    """Return whether this run proved enough source health to age old offers.

    Staleness is a global property of prices, so a partial or failed queue
    must never update it. In particular, a Google parser/CAPTCHA failure can
    otherwise make every previously seen offer disappear from the default
    "current prices" view even though the database still contains it.
    """
    return bool(
        selected_tasks > 0
        and selected_tasks == total_tasks
        and executed_tasks == selected_tasks
        and successful_google_tasks == selected_tasks
        and failed_google_tasks == 0
        and not blocked
        and not source_degraded
        and not source_capacity_reached
        and not runtime_limit_reached
        and not sync_errors
        and not task_errors
    )


def fetch_task(task):
    """Ponawia przejściowy błąd sieci lub parsera dla jednej trasy.

    Google czasem renderuje niepełną stronę tylko przy pojedynczym żądaniu.
    Jedna dodatkowa próba może wtedy uratować trasę, ale blokady i limity
    pozostają natychmiast zatrzymywane, żeby nie dokładać ruchu do Google.
    """
    last_error = None
    for attempt in range(FETCH_RETRIES):
        try:
            return gflights.fetch_gf(task["origin"], task["dest"], task["date"], seat=task["cabin"],
                                     return_date=task.get("return_date"), probe=task.get("probe", False))
        except (gflights.BlockedError, gflights.RenderedReadExhausted):
            raise
        except (gflights.SourceParseError, urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
            if attempt + 1 < FETCH_RETRIES:
                time.sleep(2 ** attempt)
    raise last_error


def task_label(task):
    """Human-readable identity for a failed queue item and scan history."""
    route = "%s-%s-%s" % (task.get("origin"), task.get("dest"), task.get("date"))
    if task.get("return_date"):
        route += "-powrót-%s" % task["return_date"]
    return "%s/%s" % (route, str(task.get("cabin") or "unknown").upper())


def task_error(task, error):
    """Keep route, return date, cabin and error type in the bounded log."""
    return "%s [%s]: %s" % (task_label(task), type(error).__name__, str(error)[:180])


def _queue_item_priority(item):
    """Finish unscanned work before refreshing already completed queries."""
    return (not bool(item.get("recheck_at")),
            item.get("recheck_at") or "",
            item.get("last_scanned_at") or "",
            item.get("next_scan_at") or "",
            item.get("created_at") or "",
            item.get("id") or "")


def _rotate_bucket(items, max_count, allowed_cabins):
    """Wybiera unikalne zapytania rotacyjnie po klasie i monitorze.

    Rotacja po klasie jest dynamiczna: gdy w kolejce występują Economy i
    Business, obie dostają kolejno miejsce, ale gdy istnieje tylko jedna klasa,
    wykorzystuje cały limit. Powiązane monitory dla identycznego zapytania są
    zwracane razem, więc deduplikacja nie odbiera wyniku żadnemu użytkownikowi.
    """
    if max_count <= 0:
        return []
    by_cabin_monitor = defaultdict(lambda: defaultdict(list))
    by_key = defaultdict(list)
    for item in items:
        cabin = str(item.get("cabin") or "").lower().replace("_", "-")
        if cabin not in allowed_cabins:
            continue
        key = "%s|%s|%s|%s|%s" % (item["origin"], item["destination"], item["travel_date"], item.get("return_date") or "", cabin)
        by_cabin_monitor[cabin][item["monitor_id"]].append((key, item))
        by_key[key].append(item)

    for groups in by_cabin_monitor.values():
        for entries in groups.values():
            entries.sort(key=lambda entry: _queue_item_priority(entry[1]))
            # At most one headline hint per monitor/cabin. Do not displace
            # manual checks, refreshes or other monitors' turns.
            if not entries[0][1].get("recheck_at"):
                hint = next((i for i, (_, row) in enumerate(entries)
                             if row.get("_hint") and not row.get("last_scanned_at")
                             and not (row.get("last_report") or {}).get("failed")), None)
                if hint is not None:
                    entries.insert(0, entries.pop(hint))

    cabin_priority = {"business": 0, "economy": 1, "premium-economy": 2, "first": 3}
    # Give a new/edited monitor a first result even on short passes. Keep the
    # round-robin turns and separate First budget after choosing the start.
    def cabin_order(cabin):
        heads = [entries[0][1] for entries in by_cabin_monitor[cabin].values()]
        return (not any(x.get("recheck_at") for x in heads),
                all(x.get("last_scanned_at") for x in heads),
                cabin_priority.get(cabin, 99), cabin)
    cabins = sorted(by_cabin_monitor, key=cabin_order)
    # A short timed-out pass must not start at the same monitor on every run.
    # Successful items move to the back, while untouched items retain priority.
    monitor_ids = {cabin: sorted(
        by_cabin_monitor[cabin],
        key=lambda monitor_id: (
            not bool(by_cabin_monitor[cabin][monitor_id][0][1].get("recheck_at")),
            by_cabin_monitor[cabin][monitor_id][0][1].get("_monitor_checked") or "",
            _queue_item_priority(by_cabin_monitor[cabin][monitor_id][0][1]),
            monitor_id,
        ),
    ) for cabin in cabins}
    monitor_cursor = {cabin: 0 for cabin in cabins}
    positions = {cabin: {monitor_id: 0 for monitor_id in monitor_ids[cabin]} for cabin in cabins}
    selected_keys = []
    selected_key_set = set()

    while len(selected_keys) < max_count and cabins:
        progress = False
        exhausted = []
        for cabin in cabins:
            if len(selected_keys) >= max_count:
                break
            ids = monitor_ids[cabin]
            picked = False
            for _ in range(len(ids)):
                monitor_id = ids[monitor_cursor[cabin]]
                monitor_cursor[cabin] = (monitor_cursor[cabin] + 1) % len(ids)
                entries = by_cabin_monitor[cabin][monitor_id]
                while positions[cabin][monitor_id] < len(entries):
                    key, item = entries[positions[cabin][monitor_id]]
                    positions[cabin][monitor_id] += 1
                    if key in selected_key_set:
                        continue
                    selected_key_set.add(key)
                    selected_keys.append(key)
                    progress = picked = True
                    break
                if picked or len(selected_keys) >= max_count:
                    break
            if not picked and all(positions[cabin][monitor_id] >= len(by_cabin_monitor[cabin][monitor_id]) for monitor_id in ids):
                exhausted.append(cabin)
        cabins = [cabin for cabin in cabins if cabin not in exhausted]
        if not progress:
            break

    return [item for key in selected_keys for item in by_key[key]]


def _select_fair_bucket(items, max_count, allowed_cabins, offset=0):
    """Reserve turns for first reads, good fares, old refreshes and retries.

    Rank the shared query once but keep every matching monitor attached.
    """
    if max_count <= 0:
        return []
    def key(row):
        return (row["origin"], row["destination"], row["travel_date"],
                row.get("return_date") or "", row["cabin"].lower().replace("_", "-"))

    groups = defaultdict(list)
    first_reads = {}
    for row in items:
        identity = key(row)
        if identity[-1] not in allowed_cabins:
            continue
        groups[identity].append(row)
        if row.get("_first_read") and not (row.get("last_report") or {}).get("failed"):
            mid = row["monitor_id"]
            if mid not in first_reads or _queue_item_priority(row) < _queue_item_priority(first_reads[mid]):
                first_reads[mid] = row
    preferred = {key(row) for row in first_reads.values()}
    pools = defaultdict(list)
    boosted = []
    for identity, rows in groups.items():
        good = [row for row in rows if not (row.get("last_report") or {}).get("failed")]
        if identity in preferred or any(row.get("recheck_at") for row in rows):
            pool = "priority"
        elif not good:
            pool = "retry"
        elif any(not row.get("last_scanned_at") for row in good):
            pool = "new"
        elif any((row.get("last_report") or {}).get("deal") for row in good):
            pool = "deal"
        else:
            pool = "refresh"
        pools[pool].extend(rows)
        if pool not in ("priority", "retry"):
            for row in good:
                wait = row.get("_wait_hours", 0)
                if wait >= 24 or row.get("_dated"):
                    boosted.append((not row.get("_dated"), -wait,
                                    _queue_item_priority(row), identity, row["monitor_id"]))
    ordered = {}
    for name, rows in pools.items():
        selected = _rotate_bucket(rows, max_count, allowed_cabins)
        ordered[name] = list(reversed(dict.fromkeys(key(row) for row in selected)))
    # Priority first; unused slots spill over to other available work.
    # Borrow at most two new-query turns per cycle. Keep the protected
    # retry/refresh turns and never spend both boosts on a single monitor.
    boosts, used, owners = [], set(), set()
    for *_, identity, mid in sorted(boosted):
        if mid not in owners and identity not in used:
            boosts.append(identity)
            owners.update(row["monitor_id"] for row in groups[identity])
            used.add(identity)
    boosts.reverse()
    result, chosen = [], set()
    for i in range(max_count):
        turn = (offset + i) % len(QUEUE_CYCLE)
        slot = QUEUE_CYCLE[turn]
        ordered["boost"] = boosts if turn in (0, 4) else []
        for name in ("priority", "boost", slot, "new", "deal", "refresh", "retry"):
            while ordered.get(name) and ordered[name][-1] in chosen:
                ordered[name].pop()
            if ordered.get(name):
                identity = ordered[name].pop()
                chosen.add(identity)
                result.extend(groups[identity])
                break
        else:
            break
    return result


QUEUE_CYCLE = ("new","new","deal","new","new","retry","new","refresh","new","new")


def select_scan_items(due_items, max_standard=MAX_STANDARD, max_first=MAX_FIRST, offsets=None):
    """Wybiera zadania fair-use po monitorze i klasie, bez głodzenia Economy."""
    offsets = offsets or {}
    standard = _select_fair_bucket(due_items, max_standard, {"business", "economy", "premium-economy"}, offsets.get("standard", 0))
    first = _select_fair_bucket(due_items, max_first, {"first"}, offsets.get("first", 0))
    return standard + first


def advance_rotation(offsets, tasks):
    """Only finished attempts consume a turn, not the unstarted tail of a batch."""
    updated = dict(offsets)
    for task in tasks:
        key = "first" if task["cabin"] == "first" else "standard"
        updated[key] = (updated.get(key, 0) + 1) % len(QUEUE_CYCLE)
    return updated


def interleave_scan_tasks(standard_tasks, first_tasks):
    """Spread both budgets through the run so a timeout cannot starve First."""
    ranked = [(index / len(bucket), bucket_index, task)
              for bucket_index, bucket in enumerate((standard_tasks, first_tasks))
              for index, task in enumerate(bucket)]
    return [task for _, _, task in sorted(ranked, key=lambda row: row[:2])]


def fair_runtime(tasks, clock=time.monotonic):
    """Spend wall time fairly, not just query slots. Preserve each monitor's
    internal ordering; charge a shared request once, split among its owners."""
    queues = defaultdict(list)
    for pos, task in enumerate(tasks):
        for owner, monitor in zip(task["user_ids"], task["monitor_ids"]):
            queues[owner, monitor].append(pos)
    spent, per_monitor = defaultdict(float), defaultdict(float)
    done = set()
    for queue in queues.values():
        queue.reverse()
    while queues:
        for pair, queue in list(queues.items()):
            while queue and queue[-1] in done:
                queue.pop()
            if not queue:
                del queues[pair]
        if not queues:
            break
        pair = min(queues, key=lambda p: (spent[p[0]], per_monitor[p], queues[p][-1]))
        pos = queues[pair].pop()
        done.add(pos)
        task = tasks[pos]
        start = clock()
        yield task
        owners = set(task["user_ids"])
        share = max(0.01, clock() - start) / len(owners)
        for owner in owners:
            spent[owner] += share
            monitors = {m for u,m in zip(task["user_ids"], task["monitor_ids"]) if u == owner}
            for m in monitors:
                per_monitor[owner,m] += share / len(monitors)


def rejection(flight, f):
    if not budget_ok(flight, f):
        return "budget"
    if trip_type(f) == "round_trip" and not flight.get("round_trip_verified"):
        return "unconfirmed"
    if not quality(flight, {**f, "max_stops":None, "direct_only":False, "excluded_airlines":[]}):
        return "duration"
    if not quality(flight, {**f, "excluded_airlines":[]}):
        return "stops"
    if not quality(flight, f):
        return "airline"
    return "matched"


def record_task(task, reports, failed, at):
    # One atomic write per shared task, with separate diagnostics for each
    # monitor. Never overwrite another generation after an edit.
    rows = [{"id":item, "generation":task["generations"][mid], "report":dict(reports[mid])}
            for item,mid in zip(task["item_ids"],task["monitor_ids"])]
    return api("POST","rpc/finish_radar_task_and_check_pause",
               body={"p_items":rows,"p_failed":failed,"p_at":at.isoformat()+"Z"})


def continuation_budget(tasks, executed, completed, timed_out, degraded, limits):
    if not timed_out or degraded or completed < 5 or completed * 10 < executed * 9:
        return None
    first = sum(t["cabin"] == "first" for t in tasks[:executed])
    return {"standard":max(0, limits["standard"] - (executed-first)),
            "first":max(0, limits["first"]-first)}


def task_key(task):
    return "%s|%s|%s|%s|%s" % (task["origin"], task["dest"], task["date"], task.get("return_date") or "", task["cabin"])


def offer_fingerprint(task, flight):
    # Version the identity so old rows are not silently merged with the
    # corrected identity after adding the outbound leg details.
    raw = "|".join(str(value) for value in (
        "v2",
        task["origin"], task["dest"], task["date"], task.get("return_date") or "",
        task.get("trip_type") or ("round_trip" if task.get("return_date") else "one_way"),
        task["cabin"], flight.get("airline", ""), flight.get("departure", ""),
        flight.get("duration_h", ""), flight.get("stops", ""),
        flight.get("outbound_duration_h", ""), flight.get("outbound_stops", ""),
        flight.get("return_departure", ""), flight.get("return_duration_h", ""),
        flight.get("return_stops", ""), flight.get("aircraft", ""),
        flight.get("flight_numbers", ""), flight.get("segments", ""),
    ))
    # A newsletter must never overwrite a verified fare with the same details.
    source = str(flight.get("source") or "Google Flights")
    if "google" not in source.lower():
        raw += "|lead|" + source
    return hashlib.sha1(raw.encode()).hexdigest()


def market_observations(task, flights, filters):
    """Return quality fares with a stable identity shared with stored offers."""
    return [
        {**flight, "_market_key": offer_fingerprint(task, flight)}
        for flight in flights
        if quality(flight, filters)
    ]


def quality(flight, filters, allow_unverified=False):
    trip = trip_type(filters)
    if trip == "round_trip" and not flight.get("round_trip_verified", False) and not allow_unverified:
        # A round-trip result without a confirmed inbound leg cannot be
        # proven to satisfy the same time/stop rules in both directions.
        return False
    raw_max_duration = filters.get("max_duration_h")
    if raw_max_duration in (None, ""):
        max_duration = None
    else:
        try:
            max_duration = float(raw_max_duration)
        except (TypeError, ValueError):
            return False
    duration_values = [flight.get("outbound_duration_h") or flight.get("duration_h")]
    if trip == "round_trip":
        duration_values.append(flight.get("return_duration_h"))
    if max_duration is not None and any(
        value is None and not (allow_unverified and trip == "round_trip")
        or value is not None and float(value) > max_duration
        for value in duration_values
    ):
        return False
    max_stops = filters.get("max_stops")
    stops_values = [flight.get("outbound_stops") if flight.get("outbound_stops") is not None else flight.get("stops")]
    if trip == "round_trip":
        stops_values.append(flight.get("return_stops"))
    if max_stops is not None and any(
        value is None and not (allow_unverified and trip == "round_trip")
        or value is not None and int(value) > int(max_stops)
        for value in stops_values
    ):
        return False
    if filters.get("direct_only") and any(value != 0 for value in stops_values):
        return False
    excluded = [str(x).strip().casefold() for x in filters.get("excluded_airlines") or []]
    name = (flight.get("airline_name") or "").casefold()
    code = (flight.get("airline") or "").casefold()
    codes = {code, *(str(c).casefold() for c in flight.get("carrier_codes") or [])}
    return not any(x and (x in name or x in codes) for x in excluded)


def budget_ok(flight, filters):
    """Budżet monitora jest zawsze twardym limitem ceny."""
    price = flight.get("price_pln")
    if price is None:
        return False
    budget = float(filters.get("budget_pln") or 999999)
    return float(price) <= budget


def purchase_link_verified(flight):
    """Whether this exact itinerary reached a booking/payment URL.

    A generic Google search URL and an RSS article are leads, not proof of an
    available purchasable fare. Scanner-produced records must carry an
    explicit True flag from the rendered itinerary picker.
    """
    return flight.get("purchase_link_verified") is True


def verification_task_key(task):
    return "|".join(str(task.get(key) or "") for key in (
        "origin", "dest", "date", "return_date", "cabin"))


def same_verified_offer(candidate, flight):
    """Match a rendered exact itinerary to its lightweight candidate."""
    if candidate.get("price_pln") != flight.get("price_pln"):
        return False
    candidate_airline = airline_identity(candidate)
    flight_airline = airline_identity(flight)
    if candidate_airline and flight_airline and candidate_airline != flight_airline:
        return False
    for key in ("stops", "outbound_stops", "return_stops"):
        expected = flight.get(key)
        actual = candidate.get(key)
        if expected is not None and actual is not None and int(expected) != int(actual):
            return False
    # Google’s initial ds:1 payload can contain the right price, carrier and
    # flight but calculate the elapsed time from local timestamps without the
    # airport time-zone correction.  The rendered card is the authoritative
    # value for duration and the exact itinerary link, so a duration mismatch
    # is precisely the condition this verification pass is meant to repair.
    return True


def verified_candidate(flight, task, verification_cache):
    """Return the exact rendered match, caching one browser pass per query."""
    if purchase_link_verified(flight):
        return flight
    source = str(flight.get("source") or "Google Flights").lower()
    if "google" not in source:
        return flight
    key = verification_task_key(task)
    if key not in verification_cache:
        try:
            verification_cache[key] = gflights.verify_purchase_links(
                task["origin"], task["dest"], task["date"],
                seat=task["cabin"], return_date=task.get("return_date"))
        except gflights.google_browser.BrowserBlockedError as exc:
            raise gflights.BlockedError(str(exc)) from exc
        except gflights.BlockedError:
            raise
        except Exception as exc:
            # A capacity, CAPTCHA or transient renderer failure is not proof
            # that the candidate is invalid. Propagate it so the queue item is
            # retried instead of being marked successfully scanned.
            raise CandidateVerificationDeferred(
                "Nie udało się potwierdzić dokładnej rezerwacji %s: %s"
                % (key, str(exc)[:160])
            ) from exc
    for candidate in verification_cache[key]:
        if same_verified_offer(candidate, flight):
            return {**flight, **candidate, "purchase_link_verified": purchase_link_verified(candidate)}
    return flight


def recover_rendered_quality_candidate(flight, task, filters, verification_cache):
    """Retry a rejected cheap Google result against the rendered card.

    The lightweight payload is normally enough, but an incorrect server-side
    duration can reject a fare that Google visibly shows within the monitor’s
    limit.  Only budget-fitting Google results are eligible for this recovery;
    excluded airlines are never reintroduced by a browser retry.
    """
    if flight.get("rendered_card"):
        # A visible card already supplied these times/stops. Reading the
        # same page again cannot make this particular flight fit the monitor.
        return None
    if budget_ok(flight, filters):
        airline_text = (flight.get("airline_name") or "").lower()
        excluded = [str(value).lower() for value in filters.get("excluded_airlines", [])]
        if not any(value and value in airline_text for value in excluded):
            source = str(flight.get("source") or "Google Flights").lower()
            if "google" in source:
                rendered = verified_candidate(flight, task, verification_cache)
                if rendered is not flight and quality(rendered, filters):
                    return rendered
    return None


def preference_adjustment(flight, filters, preferences=None, route="", destination="", cabin=""):
    """Translate durable cross-monitor preference signals into a star adjustment."""
    if preferences is None:
        return 0
    airline = airline_identity(flight)
    durations = [flight.get("duration_h"), flight.get("outbound_duration_h"), flight.get("return_duration_h")]
    known_durations = [float(value) for value in durations if value is not None and float(value) > 0]
    duration_bucket = int(math.ceil(max(known_durations) / 2) * 2) if known_durations else None
    budget = float(filters.get("budget_pln") or 0)
    price = float(flight.get("price_pln") or 0)
    price_bucket = max(10, min(200, int(math.ceil((price / budget) * 10) * 10))) if budget > 0 and price > 0 else None
    total = 0
    for signal in preferences:
        signal_cabin = str(signal.get("cabin") or "*").upper().replace("-", "_")
        if signal_cabin not in {"*", str(cabin or "").upper().replace("-", "_")}:
            continue
        dimension = str(signal.get("dimension") or "")
        value = str(signal.get("value") or "")
        signal_score = int(signal.get("score") or 0)
        if dimension == "airline" and value == airline:
            total += signal_score
        elif dimension == "route" and value == route:
            total += signal_score
        elif dimension == "destination" and value.upper() == str(destination or "").upper():
            total += signal_score
        elif dimension == "duration" and duration_bucket is not None:
            try:
                learned_bucket = int(value)
            except ValueError:
                continue
            if (signal_score < 0 and duration_bucket >= learned_bucket) or (signal_score > 0 and abs(duration_bucket - learned_bucket) <= 2):
                total += signal_score
        elif dimension == "price" and price_bucket is not None:
            try:
                learned_bucket = int(value)
            except ValueError:
                continue
            if (signal_score < 0 and price_bucket >= learned_bucket) or (signal_score > 0 and price_bucket <= learned_bucket):
                total += signal_score
    if total >= 6:
        return 2
    if total >= 2:
        return 1
    if total <= -6:
        return -2
    if total <= -2:
        return -1
    return 0


def market_price_reference(market_prices):
    """Return a route/cabin benchmark only when enough live observations exist.

    One isolated fare is not a market benchmark. Three or more observations
    from the same Google query or the same route history are the minimum
    needed to avoid turning a sparse result into an overconfident five-star
    rating.
    """
    values = []
    seen = set()
    for value in market_prices or []:
        if isinstance(value, dict):
            raw_price = value.get("price_pln")
            explicit_key = value.get("_market_key")
            identity = (
                airline_identity(value),
                str(value.get("departure") or ""),
                value.get("duration_h"),
                value.get("stops"),
                value.get("return_duration_h"),
                value.get("return_stops"),
            )
        else:
            raw_price = value
            explicit_key = None
            identity = None
        try:
            number = float(raw_price)
        except (TypeError, ValueError):
            continue
        if number <= 0:
            continue
        if explicit_key:
            observation_key = ("offer", str(explicit_key))
        elif identity and any(part not in (None, "") for part in identity):
            # Google potrafi zwrócić tę samą kartę kilka razy. Usuwamy tylko
            # dokładny duplikat oferty, ale zachowujemy niezależne linie lub
            # godziny odlotu sprzedawane w tej samej cenie.
            observation_key = ("offer", number) + identity
        else:
            # Starsza historia nie ma pełnej tożsamości oferty, więc może być
            # bezpiecznie odszumiona wyłącznie po wartości ceny.
            observation_key = ("price", number)
        if observation_key not in seen:
            seen.add(observation_key)
            values.append(number)
    return statistics.median(values) if len(values) >= 3 else None


def reset_source_error_streak():
    """Start a fresh consecutive source-error window after a good response."""
    return 0, set()


def record_source_error(count, routes, route):
    updated_routes = set(routes)
    updated_routes.add(route)
    return count + 1, updated_routes


def source_circuit_open(count, routes):
    # A queue consisting of only one or two routes must have a bound too.
    return count >= 6 or (count >= 3 and len(routes) >= 3)


def market_price_stars(price, market_prices):
    reference = market_price_reference(market_prices)
    if not reference or price <= 0:
        return 0
    ratio = float(price) / reference
    if ratio <= 0.65:
        return 5
    if ratio <= 0.82:
        return 4
    if ratio <= 1.00:
        return 3
    if ratio <= 1.15:
        return 2
    return 1


def sparse_asia_economy_exceptional(flight, budget, destination, cabin):
    """Recognize a genuinely strong Asia Economy fare without a benchmark.

    Google sometimes returns only one comparable card. In that case the
    market-median score intentionally stays conservative, but a fare at or
    below 4,500 PLN with a short, one-stop itinerary is still a meaningful
    top-tier signal for the monitored Asia routes.
    """
    if str(cabin or "").lower().replace("_", "-") != "economy":
        return False
    if str(destination or "").strip().upper() not in ASIA_DESTINATION_CODES:
        return False
    try:
        price = float(flight.get("price_pln") or 0)
        budget_limit = float(budget) * 0.90
    except (TypeError, ValueError):
        return False
    if price <= 0 or price > min(4500, budget_limit):
        return False
    durations = [
        flight.get("duration_h"),
        flight.get("outbound_duration_h"),
        flight.get("return_duration_h"),
    ]
    try:
        if any(float(value) > 18.5 for value in durations if value is not None):
            return False
        stops = [flight.get("stops"), flight.get("outbound_stops"), flight.get("return_stops")]
        if any(int(value) > 1 for value in stops if value is not None):
            return False
    except (TypeError, ValueError):
        return False
    return True


def score(flight, filters, feedback=None, preferences=None, route="", destination="", cabin="", market_prices=None):
    price = flight.get("price_pln") or 999999
    budget = int(filters.get("budget_pln") or 999999)
    reference = market_price_reference(market_prices)
    if reference:
        # When a real route benchmark exists, it is the primary rating. A fare
        # that fits the user's budget can still be a poor deal for this route.
        stars = market_price_stars(price, market_prices)
    else:
        # A sparse route still needs a useful first-pass rating.  A fare at
        # least 10% below the user's hard ceiling is interesting even when
        # Google returned fewer than three comparable cards; otherwise a good
        # offer could be hidden by a 4/5-star Telegram threshold.
        stars = 5 if price <= budget * .55 else 4 if price <= budget * .90 else 3 if price <= budget else 2 if price <= budget * 1.15 else 1
    # This is a deliberately narrow override for an objectively exceptional
    # Asia Economy fare. It must also apply when the route already has enough
    # history for a market benchmark; otherwise the same fare can fall back to
    # four stars merely because older observations were stored.
    if sparse_asia_economy_exceptional(flight, budget, destination, cabin):
        stars = 5
    preferred = {str(value).strip().upper() for value in filters.get("preferred_airlines", []) if str(value).strip()}
    airline_code = str(flight.get("airline") or "").strip().upper()
    airline_name = str(flight.get("airline_name") or "").strip().upper()
    preferred_match = preferred and any(value == airline_code or value in airline_name for value in preferred)
    if preferred_match:
        # Airline preference is explicitly configured per monitor. There is
        # no hidden global carrier bonus.
        stars = min(5, stars + 1)
    scored_durations = [
        flight.get("duration_h"),
        flight.get("outbound_duration_h"),
        flight.get("return_duration_h"),
    ]
    if any(float(value) > 20 for value in scored_durations if value is not None):
        stars = max(1, stars - 1)
    for verdict in feedback or []:
        if verdict == "buy": stars = min(5, stars + 1)
        elif verdict in {"expensive", "toolong", "skip", "badairline"}: stars = max(1, stars - 1)
    stars = max(1, min(5, stars + preference_adjustment(
        flight, filters, preferences, route=route, destination=destination, cabin=cabin
    )))
    return stars


def fetch_existing(monitor_id):
    return fetch_all_rows("user_matches", {
        "monitor_id": "eq." + monitor_id,
        "select": "id,offer_id,visible,notified_at,notified_generation,last_notified_price,min_price_for_user,telegram_eligible,new_airline,feedback,flight_offers(fingerprint,source,route,origin,destination,travel_date,return_date,trip_type,cabin,airline,airline_name,price_pln,duration_minutes,stops,aircraft,link,tags,raw,verification_status,verification_note,first_seen_at,last_seen_at)",
        "order": "updated_at.asc,id.asc",
    })


def reconcile_existing_monitor_matches(monitor):
    """Restore shared offers that already satisfy this monitor's filters.

    The database function is idempotent and also creates missing assignments.
    Returning the changed offer ids lets the current scan enqueue an alert
    immediately, even when the source query itself is not due yet.
    """
    result = api("POST", "rpc/reconcile_monitor_offers", body={
        "p_monitor_id": monitor["id"],
    })
    # A missing RPC or an unreadable reply cannot certify an empty outbox.
    fields = ("new_offer_ids", "reactivated_offer_ids", "pending_offer_ids")
    if not isinstance(result, dict) or not any(field in result for field in fields):
        raise ValueError("Brak wyniku kontroli powiadomień")
    ids = set()
    for key in fields:
        values = result.get(key, [])
        if not isinstance(values, list):
            raise ValueError("Nieprawidłowa lista dopasowań")
        ids.update(str(value) for value in values if value)
    return ids


def reconcile_active_monitor_offers(monitors, preference_cache):
    """Propagate offers saved during this run to every matching monitor.

    A Google query can be shared by several monitors, but the source task is
    processed only for the monitors that currently own that queue row.  A
    newly saved offer therefore needs one final, global reconciliation pass so
    another monitor with matching route/date/cabin/filter rules does not wait
    for its own queue item to be selected in a later batch.
    """
    sent = 0
    errors = []
    for monitor in monitors:
        try:
            offer_ids = reconcile_existing_monitor_matches(monitor)
            if offer_ids:
                sent += enqueue_reconciled_alerts(
                    monitor, offer_ids, preference_cache[monitor["user_id"]]
                )
        except Exception as exc:
            message = "Uzgadnianie końcowe ofert/%s: %s" % (
                monitor["id"], str(exc)[:160]
            )
            errors.append(message)
            log("Nie udało się uzgodnić ofert po skanie: %s" % message)
    return sent, errors


def enqueue_reconciled_alerts(monitor, offer_ids, preferences=None):
    """Create durable Telegram alerts for offers restored by reconciliation."""
    if not offer_ids:
        return 0
    previous = fetch_existing(monitor["id"])
    filters = monitor.get("filters") or {}
    connection_rows = api("GET", "telegram_connections", params={
        "user_id": "eq." + monitor["user_id"],
        "select": "chat_id",
    })
    connection = connection_rows[0] if connection_rows else None
    if not connection:
        return 0
    sent = 0
    for row in previous:
        if str(row.get("offer_id")) not in offer_ids or not row.get("visible", True):
            continue
        offer = row.get("flight_offers") or {}
        raw = offer.get("raw") if isinstance(offer.get("raw"), dict) else {}
        flight = {**raw}
        for field in ("airline", "airline_name", "price_pln", "duration_minutes", "stops", "aircraft", "source"):
            if offer.get(field) is not None:
                flight[field] = offer[field]
        flight["duration_h"] = flight.get("duration_h") or (
            float(offer["duration_minutes"]) / 60 if offer.get("duration_minutes") is not None else None
        )
        if not budget_ok(flight, filters) or not quality(flight, filters):
            continue
        route = offer.get("route") or "%s → %s" % (offer.get("origin", ""), offer.get("destination", ""))
        cabin = str(offer.get("cabin") or "").upper().replace("-", "_")
        match = dict(row)
        match["stars"] = score(
            flight, filters, preferences or [], route=route,
            destination=offer.get("destination", ""), cabin=cabin,
            market_prices=[],
        )
        match["telegram_eligible"] = True
        match["_new_filter_scope"] = True
        match["_same_offer"] = True
        match["_monitor_generation"] = int(monitor.get("queue_generation") or 0)
        match["_pending_unnotified"] = not bool(row.get("notified_at"))
        api("PATCH", "user_matches", body={"stars": match["stars"]}, params={"id": "eq." + row["id"]})
        if send_due_alert(match, offer, monitor, connection):
            sent += 1
    return sent


def fetch_preferences(user_id):
    """Read durable preferences or fail closed before rating/sending offers."""
    last_error = None
    for attempt in range(PREFERENCE_FETCH_RETRIES):
        try:
            return fetch_all_rows("user_preference_signals", {
                "user_id": "eq." + user_id,
                "select": "dimension,value,cabin,score",
                "order": "updated_at.desc,dimension.asc,value.asc",
            })
        except Exception as exc:
            last_error = exc
            if attempt + 1 < PREFERENCE_FETCH_RETRIES:
                time.sleep(2 ** attempt)
    raise RuntimeError(
        "Nie udało się bezpiecznie odczytać preferencji użytkownika %s: %s"
        % (user_id, str(last_error)[:160])
    ) from last_error


def offer_payload(task, flight):
    trip_type_value = task.get("trip_type") or ("round_trip" if task.get("return_date") else "one_way")
    tags = list(flight.get("tags") or [])
    source_is_google = "google" in str(flight.get("source") or "Google Flights").lower()
    verified = source_is_google and (
        trip_type_value == "one_way" or bool(flight.get("round_trip_verified", False))
    )
    if not verified:
        pending_tag = "Powrót do potwierdzenia" if trip_type_value == "round_trip" else "Do potwierdzenia"
        if pending_tag not in tags:
            tags.append(pending_tag)
    verification_status = "verified" if verified else "pending_verification"
    verification_note = "" if verified else "Oferta nie pochodzi z potwierdzonego odczytu Google Flights"
    payload = {"fingerprint": offer_fingerprint(task, flight), "source": flight.get("source") or "Google Flights (cena na żywo)", "route": "%s → %s" % (task["origin"], task["dest"]), "origin": task["origin"], "destination": task["dest"], "travel_date": task["date"], "return_date": task.get("return_date"), "trip_type": trip_type_value, "cabin": task["cabin"].upper().replace("-", "_"), "airline": flight.get("airline", ""), "airline_name": flight.get("airline_name", ""), "price_pln": flight.get("price_pln"), "duration_minutes": round((flight.get("duration_h") or 0) * 60) or None, "stops": flight.get("stops"), "departure": flight.get("departure", ""), "aircraft": flight.get("aircraft", ""), "tags": tags, "verification_status": verification_status, "verification_note": verification_note, "link": flight.get("link", ""), "last_seen_at": datetime.utcnow().isoformat() + "Z", "raw": flight}
    return payload


def save_rendered_batch(task, flights, related):
    """Save shared, already verified cards once. Return only this task's cache."""
    pending = {}
    collisions = set()
    for flight in flights:
        if not flight.get("rendered_card"):
            continue
        if task.get("return_date") and not flight.get("round_trip_verified"):
            continue
        if not any(budget_ok(flight, m["filters"]) and quality(flight, m["filters"]) for m in related):
            continue
        key = offer_fingerprint(task, flight)
        if key in pending and pending[key] != flight:
            # Two prices or links under one identity must retain the original
            # sequential semantics, never overwrite a cheaper card in a dict.
            collisions.add(key)
        pending[key] = flight

    records = [offer_payload(task, f) for k, f in pending.items() if k not in collisions]
    saved = {}
    for start in range(0, len(records), 50):
        batch = records[start:start+50]
        try:
            rows = api("POST", "rpc/save_radar_fares", body={"p_fares": batch})
            by_key = {r["fingerprint"]:r for r in rows}
            for record in batch:
                row = by_key.get(record["fingerprint"])
                if row and row.get("id") and row.get("price_pln") == record["price_pln"]:
                    saved[record["fingerprint"]] = row
                    PRICE_HISTORY_LAST[row["id"]] = row["price_pln"]
        except Exception as exc:
            # Older schemas and individual row errors fall back to save_offer.
            log("Brak zapisu grupowego (%s); używam pojedynczych zapisów" % type(exc).__name__)
            break
    return saved


def save_offer(task, flight):
    payload = offer_payload(task, flight)
    try:
        rows = api("POST", "flight_offers", body=payload, params={"on_conflict": "fingerprint"})
    except urllib.error.HTTPError as exc:
        if exc.code != 400:
            raise
        # The quality columns are additive. Until Supabase applies the new
        # migration, keep saving the core offer instead of stopping scans.
        legacy_payload = dict(payload)
        legacy_payload.pop("verification_status", None)
        legacy_payload.pop("verification_note", None)
        rows = api("POST", "flight_offers", body=legacy_payload, params={"on_conflict": "fingerprint"})
    offer = rows[0] if rows else api("GET", "flight_offers", params={"fingerprint": "eq." + payload["fingerprint"], "select": "*"})[0]
    try:
        if flight.get("price_pln"):
            offer_id = offer["id"]
            current_price = int(flight["price_pln"])
            previous_price = PRICE_HISTORY_LAST.get(offer_id)
            if previous_price is None:
                latest = api("GET", "offer_price_history", params={
                    "offer_id": "eq." + offer_id,
                    "select": "price_pln",
                    "order": "observed_at.desc",
                    "limit": "1",
                })
                previous_price = int(latest[0]["price_pln"]) if latest else None
            if previous_price != current_price:
                api("POST", "offer_price_history", body={"offer_id": offer_id, "price_pln": current_price})
            PRICE_HISTORY_LAST[offer_id] = current_price
    except Exception as exc:
        log("Nie udało się zapisać historii ceny: %s" % str(exc)[:120])
    return offer


def alert_text(offer, stars, match_id):
    def duration_label(value_minutes=None, value_hours=None):
        try:
            total_minutes = round(float(value_minutes)) if value_minutes is not None else round(float(value_hours) * 60)
        except (TypeError, ValueError):
            return "—"
        hours, minutes = divmod(max(0, total_minutes), 60)
        return "%dh %02dm" % (hours, minutes)

    def stop_label(value):
        try:
            count = int(value)
        except (TypeError, ValueError):
            return "%s przesiad." % html.escape(str(value), quote=True)
        if count == 0:
            return "bez przesiadek"
        if count == 1:
            return "1 przesiadka"
        if count < 5:
            return "%d przesiadki" % count
        return "%d przesiadek" % count

    duration = offer.get("duration_minutes")
    raw = offer.get("raw") if isinstance(offer.get("raw"), dict) else {}
    route = html.escape(route_label(offer.get("route", "")), quote=True)
    cabin = html.escape(str(offer.get("cabin") or "").replace("_", " ").replace("-", " ").title(), quote=True)
    airline = html.escape(str(offer.get("airline_name", "")), quote=True)
    aircraft = html.escape(str(offer.get("aircraft") or ""), quote=True)
    travel_date = html.escape(str(offer.get("travel_date", "")), quote=True)
    return_date = html.escape(str(offer.get("return_date") or ""), quote=True)
    link = str(offer.get("link", "")) if str(offer.get("link", "")).lower().startswith(("http://", "https://")) else ""
    tags = [str(tag) for tag in (offer.get("tags") or []) if str(tag).strip()]
    tag_line = "\n🏷 " + html.escape(" · ".join(tags), quote=True) if tags else ""
    aircraft_line = "\n🛫 " + aircraft if aircraft else ""
    dates = travel_date + (" → " + return_date if return_date else "")
    if offer.get("return_date") and raw.get("round_trip_verified") and raw.get("return_duration_h") is not None:
        outbound_duration = raw.get("outbound_duration_h") or 0
        return_duration = raw.get("return_duration_h") or 0
        outbound_stops = raw.get("outbound_stops", "?")
        return_stops = raw.get("return_stops", "?")
        travel_quality = "🛫 Tam: %s · %s\n↩️ Powrót: %s · %s" % (
            duration_label(value_hours=outbound_duration), stop_label(outbound_stops),
            duration_label(value_hours=return_duration), stop_label(return_stops),
        )
    else:
        travel_quality = "%s · %s" % (duration_label(value_minutes=duration), stop_label(offer.get("stops", "?")))
    quality_separator = "\n" if "\n" in travel_quality else " · "
    return ("<b>%s</b>\n🧭 <b>%s</b> · %s\n✈️ %s%s\n💰 <b>%s PLN</b>\n🗓 %s%s%s\n🔗 <a href=\"%s\">Otwórz ofertę</a>" % ("⭐" * stars, route, cabin, airline, aircraft_line, f"{offer.get('price_pln') or 0:,}".replace(",", " "), dates, quality_separator, travel_quality + tag_line, html.escape(link, quote=True)))


def airline_identity(flight):
    code = str(flight.get("airline") or "").strip().upper()
    if code:
        return code
    return " ".join(str(flight.get("airline_name") or "").lower().split())


def offer_seen_after_filter_change(offer, baseline_after):
    if not baseline_after:
        return True
    seen_at = (offer or {}).get("first_seen_at")
    if not seen_at:
        return False
    try:
        seen = datetime.fromisoformat(str(seen_at).replace("Z", "+00:00"))
        changed = datetime.fromisoformat(str(baseline_after).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return False
    return seen >= changed


def historical_duplicate(previous, route, cabin, airline, travel_date, price,
                         return_date=None, trip_type_value="one_way",
                         baseline_after=None):
    if price is None or not airline:
        return False
    prices = []
    for old in previous:
        offer = old.get("flight_offers") or {}
        # After a monitor edit, offers seen before the new filter scope must
        # not suppress newly discovered dates at the same price. Missing or
        # invalid legacy timestamps are treated as old in this comparison.
        if baseline_after and not offer_seen_after_filter_change(offer, baseline_after):
            continue
        old_cabin = str(offer.get("cabin") or "").upper().replace("-", "_")
        old_trip = offer.get("trip_type") or ("round_trip" if offer.get("return_date") else "one_way")
        exact_same_query = offer.get("travel_date") == travel_date and offer.get("return_date") == return_date
        if (offer.get("route") != route or old_cabin != cabin or old_trip != trip_type_value
                or airline_identity(offer) != airline or exact_same_query):
            continue
        for value in (offer.get("price_pln"), old.get("min_price_for_user")):
            if value is not None:
                prices.append(int(value))
    return bool(prices) and price >= min(prices)


def price_drop_eligible(old_price, current_price, drop_percent):
    return old_price is not None and current_price <= old_price * (1 - drop_percent / 100)


def process_link_updates():
    telegram_io.process_link_updates(api, telegram, TG_TOKEN)


def send_due_alert(match, offer, monitor, connection):
    rules = monitor.get("telegram_rules") or {}
    stars = match["stars"]
    if not connection:
        return False
    if offer.get("verification_status", "verified") != "verified":
        return False
    if offer.get("last_seen_at"):
        seen = datetime.fromisoformat(offer["last_seen_at"].replace("Z","+00:00"))
        if seen.replace(tzinfo=seen.tzinfo or timezone.utc) <= datetime.now(timezone.utc) - timedelta(hours=STALE_AFTER_HOURS):
            return False
    source_is_google = "google" in str(offer.get("source") or "Google Flights").lower()
    if not source_is_google:
        return False
    if "Powrót do potwierdzenia" in (offer.get("tags") or []):
        return False
    price = offer.get("price_pln") or 0
    budget = int((monitor.get("filters") or {}).get("budget_pln") or 999999)
    if price > budget:
        return False
    old = match.get("last_notified_price")
    drop = float(rules.get("drop_percent") or 10) / 100
    is_drop = price_drop_eligible(old, price, drop * 100)
    is_new_low = bool(match.get("telegram_eligible"))
    is_new_airline = bool(match.get("new_airline"))
    is_new_filter_scope = bool(match.get("_new_filter_scope"))
    same_offer = bool(match.get("_same_offer"))
    pending_unnotified = bool(match.get("_pending_unnotified"))
    # A new lowest price is always alerted. The setting is intentionally no
    # longer user-configurable; only duplicate/repeat safeguards still apply.
    immediate_new_low = not same_offer
    if not is_drop and not is_new_airline and not is_new_filter_scope and not pending_unnotified and not (is_new_low and immediate_new_low):
        return False
    markup = {"inline_keyboard": [[
        {"text": "👍 Kupiłbym", "callback_data": "fb|%s|buy" % match["id"]},
        {"text": "💸 Za drogo", "callback_data": "fb|%s|expensive" % match["id"]},
    ], [
        {"text": "🙅 Nie interesuje", "callback_data": "fb|%s|skip" % match["id"]},
        {"text": "⏱ Za długo", "callback_data": "fb|%s|toolong" % match["id"]},
        {"text": "✈️ Zła linia", "callback_data": "fb|%s|badairline" % match["id"]},
    ]]}
    generation = int(match.get("_monitor_generation") or 0)
    dedupe_key = "%s:%s:%s" % (match["id"], price, generation)
    inserted = api("POST", "telegram_outbox", body={
        "user_id": monitor["user_id"],
        "monitor_id": monitor["id"],
        "match_id": match["id"],
        "chat_id": connection["chat_id"],
        "dedupe_key": dedupe_key,
        "price_pln": price,
        "generation": generation,
        "message_text": alert_text(offer, stars, match["id"]),
        "reply_markup": markup,
        "status": "pending",
        "available_at": datetime.utcnow().isoformat() + "Z",
    }, params={"on_conflict": "dedupe_key", "_resolution": "ignore-duplicates"})
    # PostgREST returns no rows on an ignored duplicate. Do not count
    # it as another new notification in the scanner's totals.
    return bool(inserted)


def process_candidate(monitor, task, flight, previous=None, preferences=None, market_prices=None, verification_cache=None, saved_offer=None):
    filters = monitor.get("filters") or {}
    verification_cache = verification_cache if verification_cache is not None else {}
    if not budget_ok(flight, filters):
        return 0, 0
    if not quality(flight, filters, allow_unverified=True):
        # Do not discard a budget-fitting result merely because Google’s
        # lightweight payload reported a stale/time-zone-distorted duration
        # or stop count. The rendered card can correct those fields once per
        # query and remains the source of truth for the final filter decision.
        recovered = recover_rendered_quality_candidate(
            flight, task, filters, verification_cache
        )
        if recovered is None:
            return 0, 0
        flight = recovered
    if previous is None:
        previous = fetch_existing(monitor["id"])
    active_previous = [old for old in previous if old.get("visible", True)]
    route = "%s → %s" % (task["origin"], task["dest"])
    cabin = str(task.get("cabin") or "").upper().replace("-", "_")
    return_date = task.get("return_date")
    trip_type_value = task.get("trip_type") or ("round_trip" if return_date else "one_way")
    monitor_generation = int(monitor.get("queue_generation") or 0)
    conn_key = ("connection", monitor["user_id"])
    if conn_key not in verification_cache:
        verification_cache[conn_key] = api("GET", "telegram_connections", params={"user_id": "eq." + monitor["user_id"], "select": "chat_id"})
    connection = verification_cache[conn_key]
    # Re-apply the two-leg quality rules after the rendered picker has had a
    # chance to provide separate outbound/return details.
    if not quality(flight, filters):
        return 0, 0
    airline = airline_identity(flight)
    previous_prices = []
    route_prices = list(market_prices or [])
    matching_feedback = []
    route_airlines = set()
    filter_baseline = monitor.get("filters_changed_at")
    for old in active_previous if airline else []:
        old_offer = old.get("flight_offers") or {}
        old_airline = airline_identity(old_offer)
        old_cabin = str(old_offer.get("cabin") or "").upper().replace("-", "_")
        old_trip = old_offer.get("trip_type") or ("round_trip" if old_offer.get("return_date") else "one_way")
        same_route_kind = old_offer.get("route") == route and old_cabin == cabin and old_trip == trip_type_value
        same_month = not old_offer.get("travel_date") or old_offer.get("travel_date", "")[:7] == task["date"][:7]
        exact_same_query = old_offer.get("travel_date") == task["date"] and old_offer.get("return_date") == return_date
        in_current_filter_scope = exact_same_query or offer_seen_after_filter_change(old_offer, filter_baseline)
        if same_route_kind and in_current_filter_scope:
            route_airlines.add(old_airline)
        if same_route_kind and same_month:
            historical_price = old_offer.get("price_pln")
            if historical_price is None:
                historical_price = old.get("min_price_for_user")
            if historical_price is not None:
                route_prices.append({
                    "price_pln": historical_price,
                    "_market_key": old_offer.get("fingerprint") or "history:%s" % (old.get("offer_id") or old.get("id") or "unknown"),
                })
        if (old_offer.get("route") == route and old_cabin == cabin
                and old_trip == trip_type_value and old_offer.get("return_date") == return_date
                and old_airline == airline and in_current_filter_scope):
            if old.get("feedback"):
                matching_feedback.append(old["feedback"])
            for value in (old_offer.get("price_pln"), old.get("min_price_for_user")):
                if value is not None:
                    previous_prices.append(int(value))
    # Another date's lower price must never suppress saving this exact fare.
    # Per-match Telegram dedupe and price-drop rules are applied below.
    offer = saved_offer or save_offer(task, flight)
    row = next((x for x in active_previous if x["offer_id"] == offer["id"]), None)
    previously_notified_generation = int((row or {}).get("notified_generation") or 0)
    new_filter_scope = bool(row and previously_notified_generation < monitor_generation)
    current_price = flight.get("price_pln")
    previous_min = min(previous_prices) if previous_prices else None
    prices = previous_prices + ([current_price] if current_price is not None else [])
    stars = score(
        flight, filters,
        matching_feedback if preferences is None else None,
        preferences=preferences, route=route,
        destination=task["dest"], cabin=cabin,
        market_prices=route_prices,
    )
    is_new_low = bool(current_price is not None and (previous_min is None or current_price < previous_min))
    is_new_airline = bool(airline and airline not in route_airlines)
    round_trip_verified = "Powrót do potwierdzenia" not in (offer.get("tags") or [])
    source_is_google = "google" in str(flight.get("source") or "Google Flights").lower()
    verified_for_alert = source_is_google and (
        trip_type_value == "one_way" or bool(flight.get("round_trip_verified", False))
    )
    match = {"user_id": monitor["user_id"], "monitor_id": monitor["id"], "offer_id": offer["id"], "stars": stars,
             "visible": True,
             "telegram_eligible": verified_for_alert and round_trip_verified and (not row or is_new_low or is_new_airline or new_filter_scope),
             "new_airline": is_new_airline,
             "min_price_for_user": min(prices) if prices else None}
    # Jeżeli alert nie został jeszcze wysłany (brak połączenia Telegram albo
    # chwilowy błąd API), zachowujemy jego kwalifikację na następny przebieg.
    # Po skutecznym wysłaniu notified_at jest ustawione i kwalifikacja może
    # zostać wyliczona od nowa, aby nie wysyłać duplikatów.
    if row and not row.get("notified_at"):
        match["telegram_eligible"] = bool(match["telegram_eligible"] or row.get("telegram_eligible"))
        match["new_airline"] = bool(match["new_airline"] or row.get("new_airline"))
    saved = api("POST", "user_matches", body=match, params={"on_conflict": "user_id,monitor_id,offer_id"})
    current = saved[0] if saved else (row or match)
    current["_same_offer"] = bool(row)
    current["_new_filter_scope"] = new_filter_scope
    current["_monitor_generation"] = monitor_generation
    current["_pending_unnotified"] = bool(row and not row.get("notified_at") and (row.get("telegram_eligible") or match["telegram_eligible"]))
    sent = int(send_due_alert(current, offer, monitor, connection[0] if connection else None))
    if sent:
        current["notified_at"] = datetime.utcnow().isoformat() + "Z"
        current["last_notified_price"] = offer.get("price_pln")
        current["notified_generation"] = monitor_generation
        current["_pending_unnotified"] = False
    cache_entry = {**current, "flight_offers": offer}
    if row:
        for index, old in enumerate(previous):
            if old.get("offer_id") == offer.get("id"):
                previous[index] = cache_entry
                break
    else:
        previous.append(cache_entry)
    return 1, sent


def dated_hints(active_by_id):
    rows = api("GET", "radar_signals", params={"provider":"in.(calendar,aviasales)",
        "select":"monitor_id,generation,items",
        "checked_at":"gt."+(datetime.now(timezone.utc)-timedelta(hours=12)).isoformat()})
    return {(r["monitor_id"],x["origin"],x["destination"],x["day"],x.get("back") or "",x["cabin"])
            for r in rows if r["monitor_id"] in active_by_id
            and r["generation"] == active_by_id[r["monitor_id"]].get("queue_generation")
            for x in r["items"]}


def priority_context():
    """Optional live ranking metadata. A missing migration must not stall scans."""
    try:
        rows = api("POST","rpc/radar_priority_context",body={})
        return {r["monitor_id"]:r for r in rows}
    except Exception as exc:
        log("Standardowa rotacja monitorów: "+type(exc).__name__)
        return {}


def run_reserved_scan(remaining=None):
    now = datetime.utcnow()
    if RESERVED_RUN_ID:
        # A GitHub rerun reuses its inputs. Only the original queued job may
        # start: do not reopen a blocked/completed run or create a second one.
        claimed = api("PATCH", "scan_runs", body={"status":"running"}, params={
            "id": "eq." + RESERVED_RUN_ID, "status": "eq.queued", "finished_at": "is.null",
            "started_at": "gte." + (now - timedelta(minutes=30)).isoformat() + "Z",
        })
        if not claimed:
            log("Pominięto przebieg: rezerwacja została już wykorzystana lub wygasła")
            return None
    active_profiles = api("GET", "profiles", params={"status": "eq.active", "select": "id", "limit": "20"})
    active_ids = [row["id"] for row in active_profiles]
    monitors = api("GET", "monitors", params={"status": "eq.active", "user_id": "in.(%s)" % ",".join(active_ids) if active_ids else "in.(00000000-0000-0000-0000-000000000000)", "select": "*", "limit": "100"})
    if TARGET_MONITOR_NAME:
        monitors = [
            monitor for monitor in monitors
            if str(monitor.get("name") or "").strip().casefold() == TARGET_MONITOR_NAME
        ]
        log("Skan ograniczony do monitora: %s" % TARGET_MONITOR_NAME)
    active = []
    for monitor in monitors:
        expiry = monitor.get("expires_at") or ""
        if expiry and expiry < date.today().isoformat():
            api("PATCH", "monitors", body={"status": "expired"}, params={"id": "eq." + monitor["id"]})
            continue
        # A legacy monitor may still have thousands of stored rows while the
        # migration is rolling out. Do not fetch them or sync an empty queue.
        if monitor_combination_count(monitor.get("filters") or {}) > MAX_MONITOR_COMBINATIONS:
            log("Pominięto monitor przekraczający limit %d kombinacji" % MAX_MONITOR_COMBINATIONS)
            continue
        active.append(monitor)
    sync_errors = []
    for monitor in active:
        try:
            sync_monitor_scan_items(monitor)
            monitor["_reconciled_offer_ids"] = reconcile_existing_monitor_matches(monitor)
            state = refresh_monitor_status(monitor["id"])
            if isinstance(state, dict):
                monitor["last_scanned_at"] = state.get("last_scanned_at")
        except Exception as exc:
            error = "Kolejka monitora %s: %s" % (monitor["id"], str(exc)[:160])
            sync_errors.append(error)
            log("Nie udało się odświeżyć kolejki monitora: %s" % error)
    limits = adaptive_query_limits()
    stage = limits.pop("stage")
    recovering = stage < len(RECOVERY_LIMITS)
    if recovering:
        log("Ostrożne wznowienie Google: etap %d/%d" % (stage + 1, len(RECOVERY_LIMITS)))
    if FORCE_SCAN and not recovering and os.getenv("FAILED_ONLY") != "true":
        force_due_scan_items(active, now)
        log("Ręczny start: wymuszono sprawdzenie kolejki aktywnych monitorów")

    all_due_items = fetch_due_scan_items([m["id"] for m in active], now)
    queue_summary = fetch_scan_queue_summary()
    due_item_count = int(queue_summary.get("due_item_count") or len(all_due_items))
    total_queue_count = int(queue_summary.get("total_queue_count") or due_item_count)
    active_by_id = {m["id"]: m for m in active}
    previous_state = previous_scan_state()
    feed_retries = previous_state.get("rss_retry") or {}
    rss.FEED_STATUS.clear()
    records = []
    hints = set()
    if active and os.getenv("FAILED_ONLY") != "true":
        try:
            records = rss.collect(feed_retries)
            hints = rss.route_hints(records, all_due_items)
        except Exception as exc:
            log("Brak wskazówek RSS (%s); zachowuję kolejność monitora" % type(exc).__name__)
            rss.FEED_STATUS["Wskazówki"] = {"ok":False, "error":type(exc).__name__}
            records = []
    price_hints = set()
    ranking = {}
    if all_due_items and os.getenv("USE_DATED_HINTS") == "true":
        ranking = priority_context()
        try:
            price_hints = dated_hints(active_by_id)
        except Exception as exc:
            log("Brak dodatkowych cen orientacyjnych: "+type(exc).__name__)
    for item in all_due_items:
        owner = active_by_id[item["monitor_id"]]
        item["user_id"] = owner["user_id"]
        item["_wait_hours"] = ranking.get(owner["id"],{}).get("wait_hours",0)
        item["_monitor_checked"] = owner.get("last_scanned_at")
        item["_hint"] = (item["origin"], item["destination"], item["cabin"]) in hints
        if (item["monitor_id"], item["origin"], item["destination"], item["travel_date"],
                item.get("return_date") or "", item["cabin"]) in price_hints:
            item["_hint"] = True
            item["_dated"] = True
        item["_first_read"] = not owner.get("last_scanned_at") and not item.get("last_scanned_at")
    if os.getenv("WATCHDOG") == "true" or os.getenv("GITHUB_EVENT_NAME") == "schedule":
        limits = {"standard":min(16,limits["standard"]), "first":min(3,limits["first"])}
    if remaining is not None:
        limits = {k:min(v,remaining[k]) for k,v in limits.items()}
    offsets = previous_state.get("queue_offsets") or {}
    due_items = select_scan_items(all_due_items, max_standard=limits["standard"], max_first=limits["first"],
                                  offsets=offsets)
    unchecked = {item["id"] for item in due_items if not item.get("last_scanned_at")}
    # Keep the unbounded unique queue as the completion reference. Comparing
    # against a list created after select_scan_items() made a partial scan look
    # complete and could age unrelated offers globally.
    all_tasks = tasks_from_items(all_due_items)
    selected_tasks = tasks_from_items(due_items)
    first_tasks = [task for task in selected_tasks if task["cabin"] == "first"][:limits["first"]]
    standard_tasks = [task for task in selected_tasks if task["cabin"] != "first"][:limits["standard"]]
    tasks = interleave_scan_tasks(standard_tasks, first_tasks)
    # Test recovery on actual due work, not an extra synthetic request. A
    # readable page continues the entire planned batch in the same run.
    probing = bool(previous_state.get("google_incident_at") and not previous_state.get("google_clean_scans"))
    probe_turn = previous_state.get("probe_turn", 0)
    if probing and tasks:
        priority_ids = {row["id"] for row in due_items if row.get("recheck_at")}
        first = next((i for i,t in enumerate(tasks) if priority_ids.intersection(t["item_ids"])),
                     probe_turn % len(tasks))
        tasks.insert(0, tasks.pop(first))
        tasks[0]["probe"] = True
        probe_turn += 1
        log("Wznowienie po awarii: sprawdzam dostępność na pierwszej trasie z kolejki.")
    log("Aktywne monitory: %d, zaległe kombinacje: %d, wybrane elementy: %d, zaplanowane zapytania: %d, limity: %d + %d First" % (len(active), len(all_due_items), len(due_items), len(tasks), limits["standard"], limits["first"]))
    initial = {"status": "running", "query_count": 0, "due_item_count": due_item_count,
               "total_queue_count": total_queue_count, "failed_count": 0,
               **scan_progress(len(all_tasks), len(tasks), 0),
               "standard_limit": limits["standard"], "first_limit": limits["first"],
               "blocked": False, "error": None}
    if os.getenv("WATCHDOG") == "true":
        initial["sources"] = {"watchdog": True, "google": "running", "at": datetime.now(timezone.utc).isoformat()}
    if RESERVED_RUN_ID:
        updated = api("PATCH", "scan_runs", body=initial, params={
            "id": "eq." + RESERVED_RUN_ID, "status":"eq.running", "finished_at":"is.null"})
        if not updated or google_scan_paused():
            if updated:
                api("PATCH", "scan_runs", body={"status":"paused", "finished_at":datetime.now(timezone.utc).isoformat()},
                    params={"id":"eq."+RESERVED_RUN_ID,"status":"eq.running"})
            return None
        run = updated[0]
    else:
        run = api("POST", "scan_runs", body=initial)[0]
    offers_count = 0
    sent_count = 0
    task_errors = list(sync_errors)
    blocked = False
    blocked_at = None
    executed_count = 0
    source_errors_in_row, source_error_routes = reset_source_error_streak()
    successful_google_tasks = 0
    completed_tasks = 0
    first_checks = shared_savings = 0
    failed_google_tasks = 0
    source_degraded = False
    source_capacity_reached = False
    runtime_limit_reached = False
    history_cache = {}
    preference_cache = {}
    verification_cache = {}
    scan_started_monotonic = time.monotonic()
    initial_pages, initial_reuse, initial_errors = gflights.google_browser.scan_counters()
    source_seconds = 0.0
    batched_fares = 0
    try:
        # Preferencje są częścią reguł alertu. Jeżeli baza nie pozwala ich
        # odczytać, kończymy przed pierwszym zapytaniem Google zamiast oceniać
        # i wysyłać oferty z pominięciem wyuczonych decyzji użytkownika.
        for user_id in sorted({monitor["user_id"] for monitor in active}):
            preference_cache[user_id] = fetch_preferences(user_id)
        # Restore shared offers before consuming the Google queue. This makes
        # a stored current fare visible and alertable immediately after a
        # monitor edit, instead of waiting for its old queue item to become due.
        for monitor in active:
            reconciled_ids = monitor.get("_reconciled_offer_ids") or set()
            if not reconciled_ids:
                continue
            try:
                sent_count += enqueue_reconciled_alerts(
                    monitor, reconciled_ids, preference_cache[monitor["user_id"]]
                )
            except Exception as exc:
                task_errors.append("Uzgadnianie ofert/%s: %s" % (monitor["id"], str(exc)[:160]))
                log("Nie udało się uzgodnić istniejących ofert: %s" % task_errors[-1])
        attempted = []
        for task in fair_runtime(tasks):
            if time.monotonic() - scan_started_monotonic >= MAX_SCAN_RUNTIME_SECONDS:
                task_errors.append(
                    "Skan zatrzymany po osiągnięciu limitu czasu; pozostałe pozycje wrócą w następnym przebiegu"
                )
                runtime_limit_reached = True
                log(task_errors[-1])
                break
            executed_count += 1
            attempted.append(task)
            task["generations"] = {mid:active_by_id[mid].get("queue_generation",0) for mid in task["monitor_ids"]}
            reports = defaultdict(lambda: defaultdict(int))
            task_failed = False
            probe_failed = False
            try:
                started = time.perf_counter()
                try:
                    _level, flights = fetch_task(task)
                finally:
                    source_seconds += time.perf_counter() - started
                source_errors_in_row, source_error_routes = reset_source_error_streak()
            except gflights.BlockedError as exc:
                # Jedna twarda blokada zatrzymuje cały kolektor Google. Kolejne
                # pozycje pozostają zaległe i wrócą w następnym przebiegu.
                # The history field is bounded: always keep the actual stop reason first.
                task_errors.insert(0, task_error(task, exc))
                log("Przerwano Google po wykryciu blokady: %s" % task_errors[0])
                blocked = True
                blocked_at = register_google_block("skan monitorów", run["id"], exc)
                break
            except gflights.SourceCapacityError as exc:
                task_errors.append("Google [%s]: %s; pozostałe kombinacje zachowano na kolejny skan" % (task_label(task), str(exc)[:180]))
                log(task_errors[-1])
                source_capacity_reached = True
                break
            except (gflights.SourceParseError, OSError) as exc:
                probe_failed = bool(task.get("probe") and isinstance(exc, gflights.EmptyResultsPage))
                task_errors.append(task_error(task, exc))
                log("Pominięto zapytanie po błędzie źródła: %s" % task_errors[-1])
                source_errors_in_row, source_error_routes = record_source_error(
                    source_errors_in_row,
                    source_error_routes,
                    (task["origin"], task["dest"]),
                )
                failed_google_tasks += 1
                task_failed = True
            else:
                successful_google_tasks += 1
                related = [m for m in active if m["id"] in task["monitor_ids"]]
                observations = {m["id"]:market_observations(task, flights, m.get("filters") or {}) for m in related}
                preferred_codes = set()
                for monitor in related:
                    for airline in (monitor.get("filters") or {}).get("preferred_airlines", []):
                        code = gflights.airline_code(str(airline))
                        if code:
                            preferred_codes.add(code)
                # Process every source card before applying each user's
                # filters. Preferred carriers are ordered first, but neither
                # another group nor another card from the same carrier may be
                # hidden before budget/time/stops are checked.
                ordered = gflights.cheapest_picks(flights, preferred_codes)
                try:
                    saved_fares = save_rendered_batch(task, ordered, related)
                except (KeyError, TypeError, ValueError, OverflowError) as exc:
                    log("Nie udało się przygotować grupy (%s); sprawdzam oferty osobno" % type(exc).__name__)
                    saved_fares = {}
                batched_fares += len(saved_fares)
                for flight in ordered:
                    saved_offer = None
                    if saved_fares and flight.get("rendered_card"):
                        saved_offer = saved_fares.get(offer_fingerprint(task, flight))
                    for monitor in related:
                        try:
                            if monitor["id"] not in history_cache:
                                history_cache[monitor["id"]] = fetch_existing(monitor["id"])
                            user_id = monitor["user_id"]
                            added, sent = process_candidate(
                                monitor, task, flight, history_cache[monitor["id"]],
                                preference_cache[user_id],
                                market_prices=observations[monitor["id"]],
                                verification_cache=verification_cache,
                                saved_offer=saved_offer,
                            )
                            # The rendered fallback can correct an initially rejected duration.
                            reason = "matched" if added else rejection(flight, monitor["filters"])
                            report = reports[monitor["id"]]
                            report[reason] += 1
                            price = flight.get("price_pln")
                            budget = monitor["filters"].get("budget_pln")
                            if (type(price) is int and price > 0 and
                                    (trip_type(monitor["filters"]) == "one_way" or flight.get("round_trip_verified"))):
                                report["lowest"] = min(price, report.get("lowest",price))
                            if added and price and budget and price <= 0.9 * float(budget):
                                report["deal"] = 1
                            if reason in {"budget","duration","stops"} and price and price > 0:
                                # A suggestion should require relaxing only ONE criterion.
                                trial = dict(monitor["filters"])
                                if reason == "duration":
                                    trial["max_duration_h"] = None
                                if reason == "stops":
                                    trial.update(max_stops=None, direct_only=False)
                                if quality(flight,trial) and price < report.get("near",float("inf")):
                                    report.update(near=price,reason=reason)
                            offers_count += added; sent_count += sent
                        except gflights.BlockedError as exc:
                            task_errors.insert(0, task_error(task, exc))
                            blocked = True
                            blocked_at = register_google_block("weryfikacja oferty", run["id"], exc)
                            break
                        except Exception as exc:
                            task_errors.append("%s-%s-%s/%s: %s" % (task["origin"], task["dest"], task["date"], monitor["id"], str(exc)[:120]))
                            log("Pominięto ofertę po błędzie zapisu/alertu: %s" % task_errors[-1])
                            # A candidate/database/verification failure means
                            # the source query was not fully processed. Keep
                            # the queue item due for the hourly retry instead
                            # of advancing it by the normal six-hour interval.
                            task_failed = True
                    if blocked:
                        break
                if blocked:
                    break
            finally:
                # Keep the inter-request throttle active after parse/network
                # errors too. A malformed Google response must not turn into
                # a burst of unthrottled requests.
                if not blocked:
                    time.sleep(REQUEST_DELAY_SECONDS)
            pause_until = record_task(task, reports, task_failed, datetime.utcnow())
            stop_source = probe_failed or (task_failed and source_circuit_open(source_errors_in_row, source_error_routes))
            if stop_source:
                task_errors.insert(0, "Google: próba wznowienia bez wyników; kolejka zachowana." if probe_failed
                                   else "Google: seria błędów odczytu (%d zapytań, trasy: %d); reszta kolejki zachowana."
                                   % (source_errors_in_row, len(source_error_routes)))
                log(task_errors[0])
                source_degraded = True
            if not task_failed:
                completed_tasks += 1
                first_checks += int(any(item in unchecked for item in task["item_ids"]))
                shared_savings += len(task["item_ids"]) - 1
            if pause_until:
                # Another collector saw a block. Do not start a fresh six hours.
                task_errors.append("Przerwa po blokadzie Google do %s" % pause_until)
                log(task_errors[-1])
                source_degraded = True
                break
            if stop_source:
                break
            if executed_count % PROGRESS_UPDATE_EVERY == 0 or executed_count == len(tasks):
                update_scan_progress(run["id"], executed_count, offers_count,
                                     scan_progress(len(all_tasks), len(tasks), completed_tasks))
                log("Postęp skanu: wykonano %d/%d zaplanowanych zapytań, udane: %d, błędy źródła: %d, oferty: %d" % (
                    executed_count, len(tasks), successful_google_tasks, failed_google_tasks, offers_count))
        google_matches = offers_count
        # RSS nie zużywa limitu zapytań Google, ale przechodzi ten sam filtr
        # dat, klasy, trasy i osobnych reguł Telegrama.
        rss_active = [m for m in active if trip_type(m.get("filters") or {}) == "one_way"]
        try:
            rss_candidates = rss.candidates(rss_active, records=records)
        except Exception as exc:
            rss.FEED_STATUS["Dopasowania"] = {"ok":False, "error":type(exc).__name__}
            rss_candidates = []
        for source_name, source_state in rss.FEED_STATUS.items():
            if source_state.get("waiting"):
                continue
            if not source_state.get("ok"):
                task_errors.append("RSS-%s: źródło niedostępne: %s" % (source_name, source_state.get("error") or "nieznany błąd"))
                log("RSS nie odpowiada: %s" % task_errors[-1])
        for monitor, flight, origin, dest, travel_date in rss_candidates:
            task = {"origin": origin, "dest": dest, "date": travel_date,
                    "cabin": str(flight.get("cabin") or "BUSINESS").lower().replace("_", "-")}
            try:
                if monitor["id"] not in history_cache:
                    history_cache[monitor["id"]] = fetch_existing(monitor["id"])
                user_id = monitor["user_id"]
                added, sent = process_candidate(
                    monitor, task, flight, history_cache[monitor["id"]],
                    preference_cache[user_id], verification_cache=verification_cache,
                )
                offers_count += added; sent_count += sent
            except Exception as exc:
                task_errors.append("RSS-%s-%s-%s/%s: %s" % (origin, dest, travel_date, monitor["id"], str(exc)[:120]))
                log("Pominięto ofertę RSS po błędzie: %s" % task_errors[-1])
        # A source task is shared only with monitors that own that exact queue
        # row. Reconcile once more after Google/RSS processing so offers saved
        # in this run become visible and alertable for every other active
        # monitor whose filters also match them.
        reconciled_sent, reconciliation_errors = reconcile_active_monitor_offers(
            active, preference_cache
        )
        sent_count += reconciled_sent
        task_errors.extend(reconciliation_errors)
        try:
            delivery = telegram_delivery.deliver_pending()
            log("Telegram: wysłano %d, ponowienia %d, trwale odrzucone %d" % (
                delivery.get("sent", 0), delivery.get("retried", 0), delivery.get("dead", 0)))
        except Exception as exc:
            # The outbox remains durable; a separate Telegram workflow will
            # retry it. Do not turn a successful Google scan into a source
            # failure merely because Telegram is temporarily unavailable.
            log("Nie udało się opróżnić kolejki Telegrama: %s" % str(exc)[:160])
        for monitor in active:
            refresh_monitor_status(monitor["id"])
        source_unavailable = not blocked and failed_google_tasks > 0 and successful_google_tasks == 0
        final_status = "blocked" if blocked else (
            "partial" if task_errors or source_degraded or source_capacity_reached or runtime_limit_reached
            or completed_tasks < len(all_tasks) else "ok"
        )
        clean_batch = (not (blocked or sync_errors or source_degraded or source_capacity_reached
                            or runtime_limit_reached or TARGET_MONITOR_NAME or os.getenv("FAILED_ONLY") == "true")
                       and 0 < len(tasks) == executed_count == successful_google_tasks == completed_tasks)
        incident_at, clean_scans = google_incident_state(
            previous_state, unavailable=source_unavailable or blocked, clean_batch=clean_batch,
            idle=not (tasks or blocked or sync_errors), at=blocked_at or datetime.now(timezone.utc).isoformat(),
        )
        # Do this only after every queued Google task in this run succeeded.
        # A failed/partial source response must preserve the previous offer
        # state; otherwise one Google outage hides all prices from the default
        # current-price view before we know whether the source is healthy.
        if (not TARGET_MONITOR_NAME and queue_summary.get("total_queue_count") == len(all_due_items)
                and can_mark_stale_after_scan(
            selected_tasks=len(tasks), total_tasks=len(all_tasks),
            executed_tasks=executed_count,
            successful_google_tasks=successful_google_tasks,
            failed_google_tasks=failed_google_tasks,
            blocked=blocked, source_degraded=source_degraded,
            source_capacity_reached=source_capacity_reached,
            runtime_limit_reached=runtime_limit_reached,
            sync_errors=sync_errors,
            task_errors=task_errors,
        )):
            mark_stale_offers()
        due_count = len(all_tasks)
        selected_count = len(tasks)
        failed_count = failed_google_tasks + (successful_google_tasks - completed_tasks) + len(sync_errors)
        deferred_count = max(0, due_count - completed_tasks)
        coverage_percent = round((completed_tasks / due_count) * 100, 2) if due_count else 100.00
        api("PATCH", "scan_runs", body={
            "finished_at": blocked_at or datetime.utcnow().isoformat() + "Z",
            "query_count": executed_count,
            "due_count": due_count,
            "due_item_count": due_item_count,
            "total_queue_count": total_queue_count,
            "selected_count": selected_count,
            "failed_count": failed_count,
            "deferred_count": deferred_count,
            "coverage_percent": coverage_percent,
            "offer_count": offers_count,
            "sources": {"watchdog": os.getenv("WATCHDOG") == "true",
                        "queue_offsets": advance_rotation(offsets, attempted),
                        "first_checks": first_checks,
                        "refreshes": completed_tasks - first_checks,
                        "shared_savings": shared_savings,
                        "matches": google_matches,
                        "route_hints": len(hints),
                        "recovery_stage": stage,
                        "google_errors": failed_google_tasks,
                        "degraded": source_degraded or source_capacity_reached or runtime_limit_reached,
                        "google_incident_at": incident_at,
                        "google_clean_scans": clean_scans,
                        "probe_turn": probe_turn if incident_at else 0,
                        "google": "blocked" if blocked else "unavailable" if source_unavailable else
                        "partial" if failed_google_tasks or source_capacity_reached else "ok" if successful_google_tasks else "idle",
                        "rss": {name:bool(value.get("ok")) for name,value in rss.FEED_STATUS.items()
                                if not value.get("waiting")},
                        "rss_retry": feed_retries,
                        "at":datetime.now(timezone.utc).isoformat()},
            "status": final_status,
            "blocked": blocked,
            "error": " | ".join(task_errors)[:500] or None,
        }, params={"id": "eq." + run["id"]})
        pages, reused, early_errors = gflights.google_browser.scan_counters()
        log("Wydajność: odczyt źródła %.1f s, strony Chrome %d, powroty bez przeładowania %d, "
            "skrócone oczekiwania na błędach %d, oferty zapisane grupowo %d" % (
                source_seconds, pages - initial_pages, reused - initial_reuse,
                early_errors - initial_errors, batched_fares))
        log("Wykonane zapytania: %d/%d zaplanowanych, udane: %d, błędy źródła: %d, pozostałe: %d, pokrycie: %.2f%%" % (
            executed_count, selected_count, successful_google_tasks, failed_google_tasks, deferred_count, coverage_percent))
        log("Oferty: %d, alerty Telegram dodane do kolejki: %d" % (offers_count, sent_count))
        log("Pierwsze sprawdzenia: %d, odświeżenia: %d, dodatkowe pozycje obsłużone wspólnie: %d" %
            (first_checks, completed_tasks - first_checks, shared_savings))
        if blocked:
            report_controlled_pause()
            return None
        if sync_errors:
            # A failed queue sync is not an upstream outage. Still fail CI.
            raise RuntimeError("Nie udało się uzgodnić kolejki: " + sync_errors[0])
        if source_unavailable:
            scanner_warning("google_unavailable", "Google nie zwrócił czytelnych wyników. Kolejka zachowana; następny skan automatyczny ponowi odczyt.")
            return None
        if final_status == "partial":
            # A bounded queue is expected to finish over several runs. The
            # partial state is already persisted in scan_runs and failed
            # items are scheduled for the hourly retry. Returning success
            # here prevents GitHub from sending a false "scan failed" email
            # when the scanner safely reaches its runtime/query budget.
            log("Skan częściowy: pozostałe pozycje pozostają w kolejce i wrócą w kolejnym przebiegu")
        if recovering:
            return None
        return continuation_budget(attempted, executed_count, completed_tasks, runtime_limit_reached,
                                   source_degraded or source_capacity_reached or bool(sync_errors), limits)
    except Exception as exc:
        api("PATCH", "scan_runs", body={"finished_at": blocked_at or datetime.utcnow().isoformat() + "Z", "query_count": executed_count, "offer_count": offers_count, **scan_progress(len(all_tasks), len(tasks), completed_tasks), "status": "blocked" if blocked else "error", "blocked": blocked, "error": str(exc)[:500]}, params={"id": "eq." + run["id"]})
        raise


def reserve_scan_slot_legacy():
    """Reserve a scan when the new database RPC is not deployed yet.

    This is only a compatibility path for databases caught between the code
    deployment and the migration deployment. The RPC remains the authoritative
    atomic lease once available; this fallback prevents an old database from
    turning every scheduled run into an immediate failure.
    """
    now = datetime.utcnow()
    recent_since = (now - timedelta(minutes=30)).isoformat() + "Z"
    recent = api("GET", "scan_runs", params={
        "started_at": "gte." + recent_since,
        "select": "id,status,started_at",
        "order": "started_at.desc",
        "limit": "50",
    })
    for row in recent or []:
        try:
            started_at = datetime.fromisoformat(str(row.get("started_at") or "").replace("Z", "+00:00"))
            if started_at.tzinfo is not None:
                started_at = started_at.astimezone(timezone.utc).replace(tzinfo=None)
        except (TypeError, ValueError):
            # A malformed timestamp is not evidence of an active lease. The
            # database RPC remains authoritative once its migration lands.
            continue
        active_recently = row.get("status") in {"queued", "running"} and started_at >= now - timedelta(minutes=30)
        any_run_just_started = started_at >= now - timedelta(minutes=10)
        if active_recently or any_run_just_started:
            return None
    reserved = api("POST", "scan_runs", body={
        "query_count": 0,
        "status": "queued",
        "blocked": False,
    })
    if not reserved:
        raise RuntimeError("Awaryjna rezerwacja skanu nie zwróciła identyfikatora")
    return str(reserved[0]["id"])


def missing_scan_lease_rpc(exc):
    text = str(exc).lower()
    return any(marker in text for marker in (
        "pgrst202",
        "could not find the function",
        "reserve_scan_slot()",
        "function public.reserve_scan_slot",
    ))


def google_scan_paused():
    """Consult the same DB clock as both reservation functions, even on reruns."""
    until = api("POST", "rpc/google_scan_pause_until", body={})
    if not until:
        return False
    log("Przerwa po blokadzie Google do %s. Nie uruchamiam zapytań." % until)
    return True


def register_google_block(source, run_id=None, reason=None):
    """Persist immediately, before RSS/notification work or closing the browser."""
    at = datetime.now(timezone.utc).isoformat()
    detail = "Google wstrzymał odczyt: " + source
    if reason:
        detail += " — " + str(reason)[:180]
    log(detail)
    body = {"status": "blocked", "blocked": True, "finished_at": at, "error": detail}
    if run_id:
        api("PATCH", "scan_runs", body=body, params={"id": "eq." + run_id})
    else:
        api("POST", "scan_runs", body={**body, "query_count": 1})
    return at


def main(remaining=None):
    global RESERVED_RUN_ID
    if not SUPABASE_URL or not SERVICE_KEY or not TG_TOKEN:
        raise SystemExit("Brak SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY albo TG_BOT_TOKEN")
    if PROCESS_TELEGRAM_ONLY:
        # Odpowiedzi Telegrama obsługuje wyłącznie dedykowany workflow.
        # Ta gałąź chroni stare ręczne uruchomienia przed rozpoczęciem skanu.
        log("Odbiór Telegrama jest obsługiwany przez telegram_feedback.py")
        return
    if not RESERVED_RUN_ID:
        # Scheduled runs must reserve the same database slot as manual runs.
        # GitHub can start two cron jobs close together; the database is the
        # durable source of truth and lets the losing job exit successfully.
        try:
            reservation_rpc = "force_reserve_scan_slot" if OVERRIDE_SCAN_LEASE else "reserve_scan_slot"
            reserved = api("POST", "rpc/" + reservation_rpc, body={})
        except Exception as exc:
            if OVERRIDE_SCAN_LEASE or not missing_scan_lease_rpc(exc):
                raise SystemExit("Nie udało się zarezerwować slotu skanu: %s" % str(exc)[:180])
            log("Brak nowej funkcji reserve_scan_slot; używam awaryjnej rezerwacji zgodnej ze starszą bazą")
            reserved = reserve_scan_slot_legacy()
        if not reserved:
            if not google_scan_paused():
                log("Pominięto przebieg: inny skan już trwa lub został uruchomiony przed chwilą")
            return
        RESERVED_RUN_ID = str(reserved)
    try:
        # A manual reservation may predate a block, including a GitHub rerun.
        # Close only a queued lease, never overwrite a completed blocked run.
        if google_scan_paused():
            api("PATCH", "scan_runs", body={
                "status": "paused", "finished_at": datetime.now(timezone.utc).isoformat(),
                "error": "Pominięto skan podczas 6-godzinnej przerwy po blokadzie Google.",
            }, params={"id": "eq." + RESERVED_RUN_ID, "status": "eq.queued"})
            return
        return run_reserved_scan(remaining) if remaining is not None else run_reserved_scan()
    except BaseException as exc:
        # If startup failed before the normal scan finalizer was installed,
        # close only a still-active reservation. Completed blocked/error runs
        # are left untouched by this conditional update.
        try:
            api("PATCH", "scan_runs", body={
                "finished_at": datetime.utcnow().isoformat() + "Z",
                "status": "error",
                "error": str(exc)[:500],
            }, params={
                "id": "eq." + RESERVED_RUN_ID,
                "status": "in.(queued,running)",
            })
        except Exception as close_error:
            log("Nie udało się zamknąć rezerwacji skanu: %s" % str(close_error)[:160])
        raise


if __name__ == "__main__":
    left = main()
    if (left and any(left.values()) and os.getenv("ALLOW_SCAN_CONTINUATION") == "true"
            and not (FORCE_SCAN or TARGET_MONITOR_NAME or OVERRIDE_SCAN_LEASE or FULL_QUEUE_SCAN)):
        # A fresh lease and queue read; no reset of the browser's page cap.
        RESERVED_RUN_ID = ""
        log("Wznawiam zaległą kolejkę w ramach pozostałego limitu zapytań.")
        main(left)
