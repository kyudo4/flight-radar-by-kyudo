"""Exercise the actual dashboard on a narrow phone and desktop, offline."""
from pathlib import Path
import sys
from datetime import datetime, timezone
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright, expect

SITE = Path(__file__).resolve().parents[1] / "site"
sys.path.insert(0,str(SITE.parent / "scanner"))
import gflights
MOCK = """
window.ASIA_RADAR_CONFIG={supabaseUrl:"https://test.supabase.co",supabaseAnonKey:"test",selectiveScans:window.testSelective};
window.testQueries=[];
window.supabase={createClient(){return {
  auth:{getSession:async()=>({data:{session:{user:{id:"owner"},access_token:"test"}}}),onAuthStateChange:()=>{}},
  from(table){
    const data={profiles:{status:"active",role:window.testAdmin?"admin":"user"},scan_runs:[],
      radar_signals:[0,1].map(generation=>({monitor_id:"m",generation,checked_at:new Date().toISOString(),
        provider:"calendar",items:[{origin:"WAW",destination:"HKT",cabin:"economy",day:"2027-01-30",price:1250}]})),
      monitors:[{id:"m",name:"Tajlandia",queue_generation:1,
      status:"active",filters:{origins:["WAW"],destinations:["HKT"],from:"2027-01-30",to:"2027-01-30",
      cabins:["ECONOMY"],max_stops:1,budget_pln:2000}}],
      charter_catalog:{destinations:[{destination:"BKK",from_pln:800,link:"https://r.pl/bilety-czarterowe",examples:[
        {origin:"KTW",destination:"BKK",depart_at:"2026-12-19T13:45:00+01:00",price:610,minutes:600,
         airline:"Example",number:"EX12",link:"https://r.pl/bilety-czarterowe/tajlandia/bangkok"},
        {origin:"WAW",destination:"BKK",depart_at:"2026-12-01T10:00:00+01:00",price:109,minutes:600,
         airline:"Example",number:"EX11",link:"https://r.pl/bilety-czarterowe/tajlandia/bangkok"}]}]},
      monitor_charters:{checked_at:"2026-12-12T10:00:00Z",items:[{kind:"lead",destination:"HKT",
        leg:{origin:"WAW",destination:"BKK",depart_at:"2027-01-30T18:00:00+01:00",price:1300,number:"LO1",
        airline:"LOT",link:"https://r.pl/bilety-czarterowe"},onward_link:"https://www.google.com/travel/flights"}]}};
    const arriving={origin:"AGA",destination:"WAW",depart_at:"2026-12-18T15:15:00+01:00",price:199,minutes:295,
      number:"EX9",airline:"Example",origin_country:"Maroko",link:"https://r.pl/bilety-czarterowe/polska/warszawa?oneWay=true&skad=AGA"};
    data.charter_catalog.arrivals=[{destination:"WAW",country:"Polska",checked_at:"2026-12-12T10:00:00Z",
      examples:[arriving],link:"https://r.pl/bilety-czarterowe/polska/warszawa"},
      {destination:"GDN",checked_at:"2026-12-11T10:00:00Z",examples:[{...arriving,price:98,destination:"GDN"}]}];
    data.monitors.push({id:"round",name:"Maroko w obie strony",status:"active",filters:{...data.monitors[0].filters,
      destinations:["AGA"],trip_type:"round_trip",return_from:"2026-12-18",return_to:"2026-12-18"}});
    if(window.mockAdminData) data.scan_runs=[{id:1,started_at:new Date().toISOString(),status:"partial",
      due_count:2515,selected_count:5,query_count:1,deferred_count:2515,offer_count:0,
      due_item_count:2515,total_queue_count:2516,coverage_percent:0,error:"WAW-BKK-"+ "x".repeat(120)}];
    const q={select(){return q},eq(k,v){
      if(table==="monitor_charters" && k==="monitor_id" && v==="round")
        data.monitor_charters={checked_at:"2026-12-12T10:00:00Z",items:[{kind:"round_trip",price:598,return_leg:arriving,
          leg:{...arriving,origin:"WAW",destination:"AGA",depart_at:"2026-12-15T10:00:00+01:00",price:399,
            link:"https://r.pl/bilety-czarterowe/maroko/agadir?oneWay=true"}}]};
      return q;
    },order(){if(table==="profiles") data.profiles=[data.profiles];return q},limit(){return q},single(){return q},maybeSingle(){return q},
      then(ok,err){return Promise.resolve({data:data[table],error:null}).then(ok,err)}}; return q;
  },
  async rpc(name,p){
    if(name==="radar_source_metrics") return {data:{reserved_day:3,reserved_month:5,
      account:{limit:250,remaining:248,at:new Date().toISOString()},latest:{serpapi:window.quotaState||"ok"},
      totals:{avia_calls:12,avia_prices:26,avia_signals:2,reconciled:2,errors:0}}};
    if(name==="radar_pilot_admin") return {data:{start:"2026-12-10T12:00:00Z",end:"2026-12-17T12:00:00Z",
      report:{batches:8,incomplete:0,alerts:2,charters:0,scans:3,checked:4,google_ok:1,rainbow:7,rss_ok:8,
      signals:1,calendar_dates:0,verified:0,requests:0},last:{serpapi:window.quotaState||"ok",aviasales:"missing",match_errors:1}}};
    if(name==="google_scan_pause_until") return {data:window.pauseUntil||null};
    if(name==="radar_route") return {data:p.p_monitor==="round"
      ? [{cabin:"premium-economy",back:"2027-02-02",report:{failed:1}}]
      : [{cabin:"economy",report:{matched:1,budget:4},priority:true}]};
    if(name==="radar_delivery") return {data:[{match_id:"match",state:"sent",price:1300,delivered:"2026-12-12T10:00:00Z"}]};
    if(name==="radar_recheck" && p.p_match==="match") return {data:"queued"};
    if(name==="radar_admin") return {data:{due_unique:3,completed_24h:48,rows:[{user_id:"owner",found:1,total:8,recent:5,due:3,unchecked:2,failed:1,sent:2}],
        sources:{first_checks:3,refreshes:2,shared_savings:1,...window.sourceState},
        timer:{tick:"2026-12-12T12:00:00Z",last_scan_request:"2026-12-12T11:50:00Z",scan_start:"2026-12-12T11:51:00Z"}}};
    if(name==="radar_overview")return {data:[{monitor_id:"m",offers:1,cheapest:1300,calendar:[{day:"2027-01-30",best:1300}]}]};
    if(name==="radar_bookmark"){ window.saved=p.p_saved; return {data:true}; }
    if(name==="radar_offers" || name==="get_my_offer_matches"){
    window.testQueries.push(p.p_query); document.documentElement.dataset.lastQuery=p.p_query;
    if(p.p_monitor==="m" && (!p.p_saved || window.saved)) return {data:[{
      match_id:"match",monitor_id:"m",offer_id:"o",bookmarked:window.saved,route:"WAW → HKT",
      total_count:1,other_min:1590,stars:5,price_pln:1300,airline_name:"Test",cabin:"ECONOMY",source:"Google Flights",
      travel_date:"2027-01-30",verification_status:"verified",last_seen_at:"2026-12-12T10:00:00Z"}]};
    if(p.p_query==="Bangkok") await new Promise(resolve=>window.releaseFirst=resolve);
  } return {data:name==="get_monitor_scan_progress"?{total_count:9,recent_count:p.p_monitor_id==="round"?0:4,scanned_count:5,
    failed:1,due_count:3,budget:7,lowest:1100,hours:24}:[],error:null};}
}}};
"""

def run():
    with sync_playwright() as p:
        try:
            b = p.chromium.launch(channel="chrome", headless=True)
        except Exception:
            b = p.chromium.launch(headless=True)
        for width in (320, 360, 412, 1280):
            page = b.new_page(viewport={"width":width,"height":800}, has_touch=width < 760)
            page.clock.set_fixed_time(datetime(2026,12,12,12,tzinfo=timezone.utc))
            errors=[]
            page.on("pageerror", lambda err: errors.append(str(err)))
            def serve(route):
                u = urlsplit(route.request.url)
                name = u.path.rsplit("/",1)[-1] or "index.html"
                if u.hostname != "radar.test":
                    return route.abort()
                if name == "config.js":
                    return route.fulfill(content_type="text/javascript",body=MOCK)
                if name in {"index.html","styles.css","app.js","charters.js","airports.json"}:
                    return route.fulfill(path=SITE/name)
                route.abort()
            page.route("**/*",serve)
            page.goto("https://radar.test/")
            search=page.locator("#offerSearch")
            expect(page.locator("#offerList")).to_contain_text("Nie ma ofert")
            expect(page.locator("#signalTitle")).to_contain_text("Potencjalne okazje (1)")
            page.locator("#signalTitle").click()
            expect(page.locator("#signalList a")).to_have_attribute("href",gflights.build_url(
                "WAW","HKT","2027-01-30","economy").replace("hl=en","hl=pl"))
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            search.fill("Bangkok")
            expect(page.locator("#signalBox")).to_be_hidden()
            expect(page.locator("html")).to_have_attribute("data-last-query","Bangkok")
            search.fill("GDN")
            page.wait_for_timeout(350)
            page.evaluate("window.releaseFirst()")
            expect(page.locator("html")).to_have_attribute("data-last-query","GDN")
            page.get_by_role("button",name="Moje monitory").click()
            expect(page.locator("#monitorList")).to_contain_text("Tajlandia")
            expect(page.locator(".observations").first).to_contain_text("Najniższa cena przed filtrami")
            expect(page.locator(".observations").first.locator("dd")).to_have_text(["4 / 9","4","3","1100 zł"])
            expect(page.locator("#newMonitorButton")).to_be_disabled()
            page.locator("#monitorList button[data-action=edit]").first.click()
            page.locator("input[name=monitorCabin][value=BUSINESS]").check()
            estimate = page.locator("#monitorQueryEstimate")
            expect(estimate).to_contain_text("sprawdzenia: 2 / 200")
            info = page.get_by_role("button", name="Jak liczymy kombinacje?")
            tip = page.locator("#estimateTip")
            expect(tip).to_be_hidden()
            if width < 760:
                info.tap()
            else:
                info.hover()
            expect(tip).to_be_visible()
            expect(tip).to_contain_text("1 × 1 × 2 = 2")
            expect(info).to_have_attribute("aria-expanded", "true")
            assert tip.evaluate("el=>{const b=el.getBoundingClientRect(),d=el.closest('dialog').getBoundingClientRect();return b.left>=d.left && b.right<=d.right && b.top>=d.top && b.bottom<=d.bottom}")
            if width < 760:
                info.tap()
            else:
                page.mouse.move(0,0)
            expect(tip).to_be_hidden()
            page.locator("input[name=monitorCabin]").first.focus()
            page.keyboard.press("Shift+Tab")
            expect(info).to_be_focused()
            expect(tip).to_be_visible()
            page.keyboard.press("Escape")
            expect(tip).to_be_hidden()
            expect(page.locator("#monitorDialog")).to_be_visible()
            page.locator("#monitorTripType").select_option("round_trip")
            page.locator("#monitorTo").fill("2027-02-08")
            page.locator("#monitorReturnFrom").fill("2027-02-10")
            page.locator("#monitorReturnTo").fill("2027-02-19")
            expect(estimate).to_contain_text("200 / 200")
            page.locator("#monitorReturnTo").fill("2027-02-20")
            expect(estimate).to_contain_text("220 / 200")
            page.get_by_role("button", name="Zapisz monitoring").click()
            expect(estimate).to_be_focused()
            expect(estimate).to_contain_text("Przekroczono limit")
            page.locator("input[name=monitorCabin][value=BUSINESS]").uncheck()
            page.locator("#monitorTo").fill("2027-02-12")
            page.locator("#monitorReturnFrom").fill("2027-02-13")
            page.locator("#monitorReturnTo").fill("2027-02-26")
            expect(estimate).to_contain_text("196 / 200")
            expect(tip).to_contain_text("1 × 196 × 1 = 196")
            expect(estimate).not_to_contain_text("Przekroczono limit")
            page.locator("#monitorOrigins").fill("Gdansk")
            expect(page.locator("#monitorOriginsSuggestions")).to_contain_text("GDN")
            assert page.locator("#monitorDialog").evaluate("el=>el.scrollWidth<=el.clientWidth")
            page.locator("#cancelDialog").click()
            diagnostic = page.locator("#monitorList .route-check").first
            diagnostic.locator("summary").click()
            diagnostic.locator("[data-diagnose]").click()
            expect(diagnostic).to_contain_text("Dopasowania: 1")
            expect(diagnostic).to_contain_text("cena: 4")
            expect(diagnostic.locator("a")).to_have_attribute("href",gflights.build_url(
                "WAW","HKT","2027-01-30","economy").replace("hl=en","hl=pl"))
            second = page.locator("#monitorList .route-check").nth(1)
            second.locator("summary").click()
            second.locator("[data-diagnose]").click()
            expect(second).to_contain_text("Błąd odczytu")
            expect(second.locator("a")).to_have_attribute("href",gflights.build_url(
                "WAW","AGA","2027-01-30","premium-economy","2027-02-02").replace("hl=en","hl=pl"))
            expect(page.locator("#monitorList")).to_contain_text("To nie oznacza braku lotów")
            report = page.locator("#monitorList details.scan-error-details").first
            report.locator("summary").click()
            expect(report).to_contain_text("Sprawdzone w 24 h: 4 z 9")
            expect(report).to_contain_text("cena: 7")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            expect(search).not_to_be_visible()
            page.locator("[data-open-monitor=m]").click()
            expect(page.locator("#offerMonitor")).to_have_value("m")
            expect(page.locator("#offerList")).to_contain_text("Najtańszy inny termin")
            expect(page.locator("[data-age]")).to_contain_text("2 godz. temu")
            expect(page.locator(".delivery-note")).to_contain_text("wysłano")
            page.locator("[data-recheck]").click()
            expect(page.locator(".price-check")).to_contain_text("Dodano priorytet")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.locator("#fareCalendar summary").click()
            page.locator("[data-day]").first.click()
            expect(page.locator("[data-day]")).to_have_attribute("aria-pressed","true")
            page.locator("[data-bookmark]").click()
            expect(page.locator("[data-bookmark]")).to_have_attribute("aria-pressed","true")
            page.locator("#favoritesOnly").click()
            expect(page.locator("#favoritesOnly")).to_have_attribute("aria-pressed","true")
            page.locator("[data-bookmark]").click()
            expect(page.locator("#offerList")).to_contain_text("Nie ma ulubionych")
            page.get_by_role("button",name="Czartery",exact=True).click()
            expect(page.locator("#charterList")).to_contain_text("cena całości nieznana")
            expect(page.get_by_text("Poszukaj dalszego lotu ↗")).to_have_attribute("href","https://www.google.com/travel/flights")
            page.locator("#charterIdeas summary").click()
            expect(page.locator("#charterExamples article")).to_have_count(1)
            expect(page.locator("#charterExamples")).to_contain_text("610 zł za osobę")
            expect(page.locator("#charterExamples")).to_contain_text("19.12.2026, 13:45")
            expect(page.locator("#charterCatalog")).to_contain_text("800")
            page.locator("#charterSearch").fill("zzz")
            expect(page.locator("#charterCatalog")).to_contain_text("Brak takiego kierunku")
            page.locator("#charterSearch").fill("")
            page.get_by_role("button",name="Do Polski",exact=True).click()
            expect(page.locator("#charterExamples article")).to_have_count(1)
            expect(page.locator("#charterExamples")).to_contain_text("199 zł za osobę")
            expect(page.locator("#charterExamples a")).to_have_attribute("href","https://r.pl/bilety-czarterowe/polska/warszawa?oneWay=true&skad=AGA")
            page.locator("#charterSearch").fill("maroko")
            expect(page.locator("#charterExamples article")).to_have_count(1)
            page.locator("#charterSearch").fill("CUN")
            expect(page.locator("#charterExamples")).to_contain_text("Brak sprawdzonych biletów")
            page.locator("#charterSearch").fill("")
            page.locator("#charterMonitor").select_option("round")
            expect(page.locator("#charterList")).to_contain_text("598 zł łącznie za osobę")
            expect(page.locator("#charterList a")).to_have_count(2)
            expect(page.locator("#charterList")).not_to_contain_text("NaN")
            expect(page.locator("#charterToPL")).to_have_attribute("aria-pressed","true")
            page.get_by_role("button",name="Z Polski",exact=True).click()
            expect(page.locator("#charterExamples")).to_contain_text("610 zł za osobę")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert not errors, errors
            page.close()
        for width, enabled in ((320, False), (412, True), (1280, True)):
            page = b.new_page(viewport={"width":width,"height":800}, has_touch=width<760)
            page.add_init_script("window.testAdmin=true;window.mockAdminData=true;window.testSelective="+str(enabled).lower())
            if width == 412:
                page.add_init_script("localStorage.setItem('afr-theme','dark')")
            errors=[]
            page.on("pageerror", lambda err: errors.append(str(err)))
            page.route("**/*",serve)
            requests = []
            def intercept_scan(route):
                requests.append(route.request.post_data_json)
                route.fulfill(status=202,headers={"Access-Control-Allow-Origin":"*"},json={"ok":True})
            page.route("https://test.supabase.co/functions/v1/admin-scan",intercept_scan)
            page.goto("https://radar.test/")
            page.locator("#adminTab").click()
            expect(page.locator("#adminHealth")).to_contain_text("start potwierdzony")
            expect(page.locator("#adminHealth")).to_contain_text("pierwsze sprawdzenia: 3 · odświeżenia: 2")
            expect(page.locator(".radar-metrics").first).to_contain_text("1/1")
            expect(page.locator("#scannerDetails")).to_contain_text("ok. 2 godz.")
            expect(page.locator("#liveQueue strong")).to_have_text(["3","1","1/1","48"])
            expect(page.locator("#scanStatus dd")).to_have_text(["5","1","0","0"])
            for panel in ("scanHistory","adminPeople","adminSources","adminOverview"):
                tab = page.locator(f'.admin-nav [aria-controls="{panel}"]')
                tab.tap() if width<760 else tab.click()
                expect(tab).to_have_attribute("aria-pressed","true")
                expect(page.locator("#"+panel)).to_be_visible()
                if panel == "scanHistory":
                    expect(page.locator("#scanHistory")).to_contain_text("2515")
                    page.locator("#scanHistory summary").first.click()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (panel,width)
            expect(page.locator("#adminHealth")).to_contain_text("orientacyjnie do")
            expect(page.locator("#pilotReport")).to_contain_text("SerpApi: działa")
            expect(page.locator("#pilotReport")).to_contain_text("błędy zapisu dopasowań: 1")
            expect(page.locator("#pilotReport")).to_contain_text("wykorzystano 2 z 250")
            expect(page.locator("#pilotReport")).to_contain_text("3/8 w 24 h")
            expect(page.locator("#adminHealth")).to_contain_text("Bez aktualnych ofert: 0 z 1")
            expect(page.locator("#pilotReport")).not_to_contain_text("NaN")
            expect(page.locator("#adminHealth .health-row")).to_contain_text("62,5%")
            expect(page.locator("#adminHealth .health-row progress")).to_have_attribute("value","5")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            expect(page.locator("#scanUpgrade")).to_be_visible(visible=not enabled)
            for button, full, failed in (("scanDueButton",False,False),("scanErrorsButton",False,True),("scanFullButton",True,False)):
                control = page.locator("#"+button)
                if not enabled and not full:
                    expect(control).to_be_disabled()
                    continue
                with page.expect_response("https://test.supabase.co/functions/v1/admin-scan"):
                    control.click()
                assert requests.pop() == {"full_queue_scan":full,"failed_only":failed}
            page.add_init_script("window.pauseUntil=new Date(Date.now()+3600000).toISOString()")
            page.add_init_script("window.quotaState='not_free'")
            page.add_init_script("window.sourceState={google:'unavailable',google_incident_at:'2026-12-12T11:00:00Z',google_clean_scans:0}")
            page.reload()
            page.locator("#adminTab").click()
            expect(page.locator("#scanPause")).to_contain_text("czas w Polsce")
            expect(page.locator("#pilotReport")).to_contain_text("plan niepotwierdzony")
            expect(page.locator("#pilotReport")).not_to_contain_text("wykorzystano 2 z 250")
            expect(page.locator("#adminHealth")).to_contain_text("pełne skany po awarii: 0/2")
            expect(page.locator("#adminHealth")).to_contain_text("brak prognozy")
            expect(page.locator("#adminHealth")).not_to_contain_text("orientacyjnie do")
            for button in ("scanDueButton","scanErrorsButton","scanFullButton"):
                expect(page.locator("#"+button)).to_be_disabled()
            assert not requests
            assert not errors, errors
            page.close()
        b.close()
    print("Dashboard: 320/360/412px + desktop, filters, offers, admin navigation and scan metrics OK")

if __name__ == "__main__":
    run()
