"""Telegram notices for current charter matches and actionable admin incidents."""
import hashlib
import html
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from telegram_delivery import api, telegram
import google_incidents

CITIES = json.loads((Path(__file__).resolve().parents[1] / "site" / "airports.json").read_text())
CITIES.update(WAW="Warszawa", GDN="Gdańsk", KTW="Katowice", POZ="Poznań", WRO="Wrocław",
              KRK="Kraków", DJE="Dżerba", BKK="Bangkok")


def instant(value):
    return datetime.fromisoformat(value.replace("Z","+00:00"))


def charter_notice(item, now):
    kind = item.get("kind")
    if kind not in {"direct","combined","round_trip","feeder"}:
        return None
    legs = [item["leg"]]
    if kind == "feeder":
        legs.insert(0,item["feeder"])
    elif kind != "direct":
        legs.append(item["onward" if kind=="combined" else "return_leg"])
    if sum(l["price"] for l in legs) != item["price"] or item["price"] <= 0:
        return None
    lines = ["✈️ <b>Czarter · propozycja Rainbow</b>", "<b>%d zł za osobę%s</b>" %
             (item["price"]," łącznie" if len(legs)>1 else "")]
    identity = [kind]
    for i,leg in enumerate(legs):
        when = instant(leg["depart_at"])
        url = urlsplit(leg["link"])
        if (when <= now or url.scheme != "https" or
                url.netloc != ("www.google.com" if (i and kind=="combined") or (not i and kind=="feeder") else "r.pl")):
            return None
        label = "Wylot" if not i else "Powrót" if kind=="round_trip" else "Dalszy lot"
        if kind=="feeder":
            label = "Dolot" if not i else "Czarter do Polski"
        route = " → ".join("%s (%s)" % (CITIES.get(code, code),code) for code in (leg["origin"],leg["destination"]))
        lines += ["", "%s: %s" % (label,html.escape(route)), "%s · %s · %d zł" %
                  (when.strftime("%d.%m.%Y %H:%M"), html.escape(leg["airline"]),leg["price"]),
                  '<a href="%s">Sprawdź rejs %s</a>' % (html.escape(leg["link"]),html.escape(leg.get("number","")))]
        identity.append([leg["origin"],leg["destination"],leg["depart_at"],leg.get("number"),leg["airline"]])
    if len(legs)>1:
        lines.append("Dwa osobne bilety." + (" Samodzielna przesiadka." if kind in {"combined","feeder"} else ""))
    if kind=="feeder":
        lines.append("Sprawdź, czy organizator dopuszcza powrót bez wcześniejszego przylotu jego rejsem.")
    lines.append("Klasa niepotwierdzona. Sprawdź cenę, bagaż i warunki przewoźnika przed zakupem.")
    return "charter:"+hashlib.sha256(json.dumps(identity).encode()).hexdigest(), "\n".join(lines)


def send(user,key,message,monitor=None,item=None):
    claim = api("POST","rpc/claim_radar_notice",body={
        "p_user":user,"p_key":key,"p_monitor":(monitor or {}).get("id"),
        "p_generation":(monitor or {}).get("queue_generation"),"p_item":item})
    if not claim:
        return False
    response = telegram("sendMessage",{"chat_id":claim["chat_id"],"text":message,
        "parse_mode":"HTML","disable_web_page_preview":True})
    if not response or not response.get("ok"):
        raise RuntimeError("Telegram nie potwierdził wiadomości")
    receipt = {"sent_at":datetime.now(timezone.utc).isoformat(), "sent_price":(item or {}).get("price")}
    # Telegram has already accepted the message. Only retry the idempotent
    # receipt, using the same ticket even if a database response was lost.
    for delay in (0, 1, 3):
        if delay:
            time.sleep(delay)
        try:
            saved = api("PATCH","radar_receipts",body=receipt,
                        params={"user_id":"eq."+user,"notice_key":"eq."+key,"token":"eq."+claim["token"]})
            if not saved:
                raise RuntimeError("Brak potwierdzenia zapisu wysyłki")
            break
        except Exception:
            if delay == 3:
                raise
    return True


def charters(now):
    rows = api("GET","monitor_charters",params={"checked_at":"gt."+(now-timedelta(hours=12)).isoformat(),
        "select":"generation,items,monitors!inner(id,user_id,queue_generation,status)", "monitors.status":"eq.active"})
    total = failures = 0
    for row in rows:
        m = row["monitors"]
        if m["queue_generation"] != row["generation"]:
            continue
        for item in row["items"]:
            try:
                details = charter_notice(item,now)
                if details and send(m["user_id"],*details,m,item):
                    total += 1
                    time.sleep(1.05)
            except Exception as exc:
                failures += 1
                print("Czarter: nie udało się dostarczyć wiadomości:",type(exc).__name__)
    print("Czartery: wysłane %d, błędy %d" % (total,failures))
    if failures:
        raise RuntimeError("Nie dostarczono części powiadomień czarterowych")


def check_health(last,now):
    if not last:
        return "missing","Brak historii skanów.",False
    age = now-instant(last.get("finished_at") or last["started_at"])
    status = last["status"]
    if status in {"running","queued"} and age < timedelta(minutes=35):
        return None,None,False
    if status=="blocked":
        until = instant(last.get("finished_at") or last["started_at"]) + timedelta(hours=6)
        if now < until:
            local = until.astimezone(ZoneInfo("Europe/Warsaw")).strftime("%d.%m, %H:%M:%S")
            return "blocked",f"Google wstrzymał odczyt. Przerwa do {local} (czas w Polsce). Kolejka zachowana, wznowienie automatyczne.",False
        if now - until < timedelta(minutes=30):
            return None,None,False
        return "late","Przerwa po blokadzie minęła, ale skan nie ruszył.",True
    if status=="error":
        return "error","Skan zakończył się błędem. Sprawdź szczegóły w panelu administratora.",False
    if status=="partial" and (last.get("sources") or {}).get("google")=="unavailable":
        return "source","Google Flights nie zwrócił czytelnych wyników. Zaległe trasy nie zostały usunięte; skaner ponowi odczyt automatycznie.",age>timedelta(minutes=95)
    if status in {"running","queued"}:
        return "stuck","Poprzedni skan nie zakończył się w ciągu 35 minut.",False
    if age > timedelta(minutes=95) and last.get("deferred_count",0):
        return "late","Od ponad 95 minut nie wznowiono zaległej kolejki.",True
    if age > timedelta(hours=8):
        return "late","Brak zakończonego skanu od ponad 8 godzin.",True
    return None,None,False


def health(now):
    recent=api("GET","scan_runs",params={"select":"started_at,finished_at,status,deferred_count,sources",
                 "order":"started_at.desc","limit":"1"})
    last=recent[0] if recent else None
    problem,detail,recover=check_health(last,now)
    if os.getenv("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"],"a",encoding="utf-8") as out:
            print("recover="+str(recover).lower(),file=out)
    if problem:
        admins=api("GET","profiles",params={"role":"eq.admin","status":"eq.active","select":"id"})
        incident = (last or {}).get("started_at","missing")
        if last and last["status"] == "blocked":
            # The same outage can alternate between unreadable results,
            # an explicit block and a late automatic restart. Recovery is
            # still dispatched even when the warning has already been sent.
            problem = "source"
            incident = ((last.get("sources") or {}).get("google_incident_at")
                        or google_incidents.previous_state(api).get("google_incident_at")
                        or last.get("finished_at") or incident)
        elif problem == "source":
            incident = last["sources"].get("google_incident_at") or incident
        for admin in admins:
            send(admin["id"],"health:"+problem+":"+incident,
                 "⚠️ Flight Radar · "+detail)
    # Keep one small receipt per source incident/admin so a long outage never
    # starts sending again simply because the receipt reached its normal TTL.
    api("DELETE","radar_receipts",params={"expires_at":"lt."+now.isoformat(),
                                        "notice_key":"not.like.health:source:*"})


def pilot_report():
    result = api("POST","rpc/finish_radar_pilot",body={})
    if not result:
        return
    r = result["report"]
    text = ("📊 <b>Flight Radar · wynik testu 7 dni</b>\n"
            "Pomiary: {batches}, niedokończone: {incomplete}\n"
            "Google: zakończonych skanów {scans}, odczyt OK {google_ok}, blokady i błędy {google_bad}. "
            "Sprawdzone kombinacje z powtórkami: {checked}.\n"
            "Pomiary z działającym RSS: {rss_ok}, ze świeżym katalogiem Rainbow: {rainbow}.\n"
            "Aviasales: {avia_ok} pomiarów z danymi API. Kalendarz: {calendar_ok}, terminów: {calendar_dates}. "
            "Zapytania SerpApi: {requests}. Pomiary bez kluczy: Aviasales {avia_missing}, SerpApi {serp_missing}.\n"
            "Podpowiedzi z powtórkami: {signals}. Potwierdzone dopasowania SerpApi: {verified}.\n"
            "Telegram: {alerts} alertów lotniczych, {charters} powiadomień czarterowych.\n"
            "Brak danych nie oznacza braku lotów.").format(**r)
    for admin in api("GET","profiles",params={"role":"eq.admin","status":"eq.active","select":"id"}):
        send(admin["id"], "pilot:free:v1", text)


def mail_notifications():
    for row in api("POST","rpc/claim_radar_mail",body={}):
        result = telegram("sendMessage", {"chat_id":row["chat"],
            "text":"📨 Loty Google · Masz nowe powiadomienie w Gmailu. To sygnał do sprawdzenia, nie potwierdzona oferta radaru."})
        if result and result.get("ok"):
            api("PATCH","radar_mail_relay",body={"pending_at":None},
                params={"user_id":"eq."+row["owner_id"],"last_event":"eq."+row["event_id"],"select":"user_id"})


if __name__=="__main__":
    now=datetime.now(timezone.utc)
    if "--charters" in sys.argv:
        charters(now)
    elif "--extras" in sys.argv:
        for action in (pilot_report, mail_notifications):
            try:
                action()
            except Exception as exc:
                print("Opcjonalne powiadomienie odłożone:", action.__name__, type(exc).__name__)
    else:
        health(now)
