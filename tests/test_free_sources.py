import sys
import unittest
from pathlib import Path
from unittest.mock import mock_open, patch
from urllib.error import HTTPError
from datetime import date

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scanner"))
import free_providers as providers
import free_scan
import friends_scanner as radar
import radar_notices
import rss


def monitor(ident="m", **filters):
    f = dict(origins=["WAW"],destinations=["BKK"],cabins=["ECONOMY"],
             to="2027-01-14",budget_pln=2000,max_stops=1,max_duration_h=20)
    f["from"]="2027-01-01"
    return dict(id=ident,user_id="owner",queue_generation=3,filters={**f, **filters})


def trip(ident="m", **filters):
    return monitor(ident,trip_type="round_trip",return_from="2027-02-01",return_to="2027-02-14",**filters)


KEY = ("WAW","BKK","2027-01-01","2027-02-01","economy")


def leg(a,b,day,minutes=700,price=1450):
    return dict(total_duration=minutes,price=price,departure_token="choice",
                flights=[dict(departure_airport=dict(id=a,time=day+" 12:45"),
                              arrival_airport=dict(id=b),airline="Test",duration=minutes,
                              flight_number="FR 123",travel_class="Economy")])


class FreeRadarTests(unittest.TestCase):
    def test_delivery_step_only_triggered_for_new_outbox_entries(self):
        baseline=dict(signals=2,requests=3,serpapi="ok",aviasales="ok",queued=1)
        for count in (0,1):
            output=mock_open()
            with patch.dict(free_scan.os.environ,{"GITHUB_OUTPUT":"test-output"}), \
                 patch.object(free_scan,"activate_missing",return_value=(1,baseline.copy(),{"review"})), \
                 patch.object(radar,"api",return_value=None),patch.object(radar,"google_scan_paused",return_value=True), \
                 patch.object(free_scan,"load_scope",return_value=([trip()],{},[])), \
                 patch.object(radar,"reconcile_existing_monitor_matches",return_value={"one"}), \
                 patch.object(radar,"fetch_preferences",return_value=[]), \
                 patch.object(radar,"enqueue_reconciled_alerts",return_value=count), \
                 patch("builtins.open",output):
                free_scan.run(review=True)
            if count:
                output().write.assert_any_call("deliver=true")
            else:
                output.assert_not_called()

    def test_existing_review_claim_is_not_available_twice(self):
        with patch.object(radar,"api",return_value=[{"stats":{"review_started":True}}]) as db:
            self.assertIsNone(free_scan.activate_missing(free_scan.datetime.now(free_scan.timezone.utc),True))
            db.assert_called_once()

    def test_repair_does_not_report_database_errors_as_zero_alerts(self):
        stats = {}
        with patch.object(radar,"api",side_effect=[HTTPError("test",400,"missing",None,None),
                HTTPError("test",404,"missing",None,None),None,{},{"new_offer_ids":"not-list"}]):
            free_scan.review_matches([trip(str(n)) for n in range(5)],stats)
        self.assertEqual(stats["reconcile_errors"],5)

    def test_one_owner_failure_does_not_hide_the_best_shared_fare(self):
        owners = [monitor("old"),monitor("timeout"),monitor("second")]
        flight = dict(price_pln=1500,stops=1,duration_h=12)
        stats = {"verified":0}
        with patch.object(providers,"details",return_value=[dict(flight,price_pln=1900),flight]), \
             patch.object(radar,"api",side_effect=[[],TimeoutError(),[{"id":"second"}]]), \
             patch.object(radar,"fetch_preferences",return_value=[]), \
             patch.object(radar,"fetch_existing",return_value=[]), \
             patch.object(radar,"process_candidate",return_value=(1,1)) as save:
            free_scan.verify((*KEY[:3],"","economy"),owners,"test",stats)
        save.assert_called_once()
        self.assertEqual(save.call_args.args[0]["id"],"second")
        self.assertEqual(save.call_args.args[2]["price_pln"],1500)
        self.assertEqual(stats,dict(serpapi="partial",match_errors=1,verified=1,queued=1))

    def test_recovery_verifies_failed_pair_not_a_cheaper_unrelated_lead(self):
        alt=("GDN","KIX",*KEY[2:])
        other=(*KEY[:3],"2027-02-05","economy")
        owners={KEY:[trip()],other:[trip()],alt:[trip("b")]}
        with patch.dict(free_scan.os.environ,{"SERPAPI_KEY":"test"}), \
             patch.object(providers,"calendar_prices",return_value={KEY:1500,other:1000}), \
             patch.object(free_scan,"publish"),patch.object(free_scan,"verify") as verify:
            stats={}
            free_scan.run_serp([],owners,{("A",):{KEY,other},("B",):{alt}},stats,3,{alt:900},False,
                               {"m":{"failed_keys":[list(KEY)]}})
            self.assertEqual(stats["strategy"],"recovery")
            self.assertEqual(verify.call_args.args[0],KEY)

    def test_calendar_recovery_waiting_and_exploration(self):
        alt = ("GDN","KIX",*KEY[2:])
        groups={("A",):{KEY},("B",):{alt}}
        owners={KEY:[trip("a")],alt:[trip("b")]}
        rank={"b":{"wait_hours":48,"failed_keys":[]}}
        self.assertEqual(free_scan.choose_calendar(groups,owners,{},rank,0,{}),(("B",),"waiting"))
        rank["a"]={"failed_keys":[list(KEY)]}
        self.assertEqual(free_scan.choose_calendar(groups,owners,{alt:900},rank,3,{}),(("A",),"recovery"))
        self.assertEqual({free_scan.choose_calendar(groups,owners,{},rank,i,{})[0] for i in [1,5]},set(groups))

    def test_direct_check_skips_calendar_but_never_skips_pause(self):
        with patch.dict(free_scan.os.environ,{"SERPAPI_KEY":"test"}), \
             patch.object(free_scan,"verify") as verify, patch.object(providers,"calendar_prices") as calendar:
            stats={}
            args=([trip()],{KEY:[trip()]},{("A",):{KEY}},stats,2,{KEY:1500})
            free_scan.run_serp(*args,True)
            verify.assert_not_called()
            free_scan.run_serp(*args,False)
            self.assertEqual(stats["strategy"],"direct")
            verify.assert_called_once_with(KEY,[trip()],"test",stats)
            calendar.assert_not_called()

    def test_periodic_repair_isolates_failed_monitor_without_provider_requests(self):
        with patch.object(radar,"reconcile_existing_monitor_matches",side_effect=[TimeoutError(),{"one"},set()]), \
             patch.object(radar,"fetch_preferences",return_value=[]) as prefs, \
             patch.object(radar,"enqueue_reconciled_alerts",return_value=1) as enqueue, \
             patch.object(providers,"get_json") as external:
            stats={}
            free_scan.review_matches([trip(),trip("friend"),trip("ok")],stats)
            enqueue.assert_called_once_with(trip("friend"),{"one"},[])
            prefs.assert_called_once()
            external.assert_not_called()
            self.assertEqual(stats,dict(reconciled=1,reconcile_errors=1))

    def test_review_while_google_paused_cannot_call_external_sources(self):
        latest = [{"stats":{"signals":2,"requests":3,"serpapi":"ok","aviasales":"ok"}}]
        def db(method,path,body=None,params=None):
            if path=="rpc/start_radar_batch":
                return None
            if path=="radar_batches":
                if method=="PATCH":
                    latest[0]=body
                return latest
            return []
        with patch.dict(free_scan.os.environ,{"SERPAPI_KEY":"test","TRAVELPAYOUTS_TOKEN":"test"}), \
             patch.object(radar,"api",side_effect=db),patch.object(radar,"google_scan_paused",return_value=True), \
             patch.object(free_scan,"load_scope",return_value=([trip()],{},[])), \
             patch.object(radar,"reconcile_existing_monitor_matches",return_value=set()) as reconcile, \
             patch.object(providers,"get_json") as external:
            free_scan.run(review=True)
            free_scan.run(review=True)
            external.assert_not_called()
            reconcile.assert_called_once_with(trip())
            self.assertEqual(latest[0]["stats"]["requests"],3)

    def test_account_snapshot_keeps_only_quota_and_timestamp(self):
        account=dict(plan_id="free",account_status="Active",plan_monthly_price=0,api_key="hidden",
                     extra_credits=0,plan_searches_left=248,searches_per_month=250)
        stats={}
        with patch.object(providers,"get_json",return_value=account),patch.object(radar,"api") as reserve:
            self.assertEqual(providers.account_snapshot("k",stats),248)
            self.assertEqual(set(stats["account"]),{"at","limit","remaining"})
            reserve.assert_not_called()

    def test_enable_new_source_only_once_mid_batch(self):
        baseline = dict(feeds=7, signals=2, verified=1, requests=2, invalid=0,
                        avia_calls=0, aviasales="missing", serpapi="ok")
        latest = [{"stats": baseline}]
        def db(method, path, body=None, params=None):
            if path == "rpc/start_radar_batch":
                return None
            if path in ("radar_pilot", "charter_catalog"):
                return []
            self.assertEqual(path, "radar_batches")
            if method == "PATCH":
                if body["stats"]["aviasales"] == "running":
                    self.assertEqual(params["stats->>aviasales"], "eq.missing")
                latest[0] = body
            return latest
        route = radar.monitor_combinations(monitor(),date(2027,1,1))[0]
        with patch.dict(free_scan.os.environ,{"TRAVELPAYOUTS_TOKEN":"test","SERPAPI_KEY":"test"}), \
             patch.object(radar,"api",side_effect=db),patch.object(radar,"google_scan_paused",return_value=False), \
             patch.object(free_scan,"load_scope",return_value=([monitor()],{providers.key(route):[monitor()]},[route])), \
             patch.object(free_scan,"run_news") as news,patch.object(free_scan,"run_serp") as serp, \
             patch.object(free_scan,"publish"),patch.object(free_scan.time,"sleep"), \
             patch.object(providers,"aviasales",return_value=[]) as avia:
            free_scan.run()
            free_scan.run()
            avia.assert_called_once()
            news.assert_not_called()
            serp.assert_not_called()
            stats = latest[0]["stats"]
            self.assertEqual((stats["aviasales"],stats["avia_calls"]),("ok",1))
            for key in ("signals","requests","verified","feeds"):
                self.assertEqual(stats[key],baseline[key])

    def test_lost_activation_claim_skips_new_source(self):
        with patch.dict(free_scan.os.environ,{"TRAVELPAYOUTS_TOKEN":"test"}), \
             patch.object(radar,"api",side_effect=[None,[{"stats":{"aviasales":"missing"}}],[]]), \
             patch.object(free_scan,"load_scope") as scope:
            free_scan.run()
            scope.assert_not_called()

    def test_batch_size_and_shared_monitors(self):
        for m,count,total in [(monitor(),1,14),(trip(),14,196)]:
            rows=radar.monitor_combinations(m,date(2027,1,1))
            calendar,avia=providers.group_queries(rows+rows)
            self.assertEqual(len(calendar),count)
            self.assertEqual(sum(map(len,calendar.values())),total)
            self.assertEqual(len(avia),1)

    def test_calendar_keeps_requested_pairs_only(self):
        keys={KEY,(*KEY[:3],"2027-02-07","economy")}
        sample=dict(outbound_date=KEY[2],return_date=KEY[3],price=1300)
        data={"prices":[sample,dict(sample,price=0),dict(sample,return_date="2027-02-02")]}
        stats=dict(calendars=0,dates=0)
        with patch.object(providers,"search",return_value=data) as lookup:
            self.assertEqual(providers.calendar_prices("k",stats,keys,1),{KEY:1300})
            self.assertEqual(stats["dates"],1)
            args=lookup.call_args.args[-1]
            self.assertEqual(args["fixed_outbound_date"],"true")
            self.assertEqual(args["date_range_end"],"2027-02-07")
            self.assertEqual(args["stops"],2)

    def test_plan_and_database_fail_closed(self):
        account=dict(plan_id="free",account_status="Active",plan_monthly_price=0,
                     extra_credits=0,plan_searches_left=200,searches_per_month=250)
        for override in [dict(plan_id="starter"),dict(plan_id="nonfree"),dict(plan_monthly_price=25),dict(extra_credits=3),
                         dict(plan_monthly_price=None),dict(plan_searches_left=1),{}]:
            with patch.object(providers,"get_json",return_value={**account,**override}) as request, \
                 patch.object(radar,"api",return_value=False):
                with self.assertRaises(providers.QuotaStop):
                    providers.search("k",{"requests":0},{})
                request.assert_called_once()

    def test_explicit_empty_calendar_can_still_verify_cached_leads(self):
        account=dict(plan_id="free",account_status="Active",plan_monthly_price=0,
                     extra_credits=0,plan_searches_left=200,searches_per_month=250)
        params=dict(providers.query(KEY,"google_flights_calendar"),currency="PLN")
        empty=dict(search_metadata={"status":"Success"},search_parameters=params,
                   error="Google Flights Calendar hasn't returned any results for this query.")
        stats=dict(calendars=0,dates=0,requests=0)
        owners={KEY:[trip()]}
        with patch.dict(free_scan.os.environ,{"SERPAPI_KEY":"test"}), \
             patch.object(radar,"api",return_value=True),patch.object(free_scan,"publish"), \
             patch.object(providers,"get_json",side_effect=[account,empty]), \
             patch.object(free_scan,"verify") as verify:
            free_scan.run_serp([trip()],owners,{"group":{KEY}},stats,1,{KEY:1450},False)
            verify.assert_called_once_with(KEY,owners[KEY],"test",stats)
            self.assertEqual((stats["empty_results"],stats["calendars"],stats["dates"]),(1,1,0))
        for bad in [dict(error="invalid plan"),dict(search_metadata={"status":"Error"}),
                    dict(search_parameters=dict(params,currency="USD")),dict(prices=[{"price":10}])]:
            with patch.object(radar,"api",return_value=True), \
                 patch.object(providers,"get_json",side_effect=[account,dict(empty,**bad)]):
                with self.assertRaises(ValueError):
                    providers.calendar_prices("k",stats,{KEY},1)

    def test_activation_rechecks_owner_and_generation_before_using_hints(self):
        row = dict(monitor_id="m",generation=3,items=[free_scan.lead(KEY,1450)])
        with patch.object(radar,"api",return_value=[row]):
            self.assertEqual(free_scan.current_leads(1,{KEY:[trip()]}),{KEY:1450})
            for m in [trip("other"),trip(budget_pln=1000),dict(trip(),queue_generation=4)]:
                self.assertEqual(free_scan.current_leads(1,{KEY:[m]}),{})

    def test_one_calendar_recovery_only(self):
        stats = dict(serpapi="error",requests=1,calendars=0,aviasales="ok")
        now = free_scan.datetime.now(free_scan.timezone.utc)
        with patch.dict(free_scan.os.environ,{"SERPAPI_KEY":"test"}), \
             patch.object(radar,"api",side_effect=[[{"stats":stats}], [True]]):
            slot, new, pending = free_scan.activate_missing(now)
            self.assertEqual(pending,{"serpapi"})
            self.assertTrue(new["calendar_retry"])
            self.assertEqual(new["requests"],1)
        for change in [dict(calendar_retry=True),dict(strategy="direct"),dict(calendars=1),dict(requests=2),dict(serpapi="limit")]:
            with patch.object(radar,"api",return_value=[{"stats":dict(stats,**change)}]) as db:
                self.assertIsNone(free_scan.activate_missing(now))
                db.assert_called_once()

    def test_wrong_currency(self):
        account=dict(plan_id="free",account_status="Active",plan_monthly_price=0,
                     extra_credits=0,plan_searches_left=200,searches_per_month=250)
        with patch.object(providers,"get_json",side_effect=[account,dict(search_metadata={"status":"Success"},
                search_parameters={"currency":"USD"})]), patch.object(radar,"api",return_value=True):
            with self.assertRaises(ValueError):
                providers.search("k",{"requests":0},{})
        with patch.object(providers,"get_json",return_value=dict(success=True,data=[],currency="rub")):
            with self.assertRaises(ValueError):
                providers.aviasales("k",("WAW","BKK","2027-01","2027-02"),{KEY})

    def test_cache_not_confirmation(self):
        row=dict(origin_airport="WAW",destination_airport="BKK",departure_at=KEY[2],return_at=KEY[3],
                 transfers=1,return_transfers=1,duration_to=1000,duration_back=1199,price=1500)
        with patch.object(providers,"get_json",return_value=dict(success=True,currency="pln",
                data=[row,dict(row,destination_airport="DMK"),dict(row,price=-10)])):
            self.assertEqual(providers.aviasales("k",("WAW","BKK","2027-01","2027-02"),{KEY}),[(KEY,1500,row)])
        self.assertTrue(providers.fits_cached(trip()["filters"],row,True))
        for name in (" lo ", "LOT"):
            self.assertFalse(providers.fits_cached({"excluded_airlines":[name]},dict(row,airline="LO"),True))
        for change in [dict(duration_back=1201),dict(return_transfers=2),dict(transfers=2),dict(duration_to=None)]:
            self.assertFalse(providers.fits_cached(trip()["filters"],{**row,**change},True))

    def test_confirm_return_for_each_owner(self):
        outbound=leg(KEY[0],KEY[1],KEY[2])
        inbound=leg(KEY[1],KEY[0],KEY[3],minutes=1150,price=1900)
        monitors=[trip(direct_only=True),trip("short",max_duration_h=18),trip("tight",budget_pln=1500)]
        stats=dict(verified=0)
        with patch.object(providers,"search",side_effect=[{"best_flights":[outbound]}, {"other_flights":[inbound]}]) as req, \
             patch.object(radar,"api",return_value=[{"id":"m"}]), patch.object(radar,"fetch_existing",return_value=[]), \
             patch.object(radar,"process_candidate",return_value=(1,0)) as process:
            free_scan.verify(KEY,monitors,"k",stats)
            self.assertEqual(req.call_args.args[-1]["departure_token"],"choice")
            process.assert_called_once()
            m,t,f=process.call_args.args[:3]
            self.assertEqual(m["id"],"m")
            self.assertEqual(f["price_pln"],1900)
            self.assertTrue(f["round_trip_verified"])
            self.assertNotIn("choice",str(f))
            self.assertEqual(radar.offer_payload(t,f)["verification_status"],"verified")

    def test_bad_legs_never_confirm(self):
        out=leg(KEY[0],KEY[1],KEY[2])
        bad_class=leg(KEY[1],KEY[0],KEY[3])
        bad_class["flights"][0]["travel_class"]="First"
        for back in [{},bad_class,leg(KEY[1],"GDN",KEY[3]),leg(KEY[1],"WAW",KEY[2])]:
            with patch.object(providers,"search",side_effect=[{"best_flights":[out]},{"best_flights":[back]}]):
                self.assertEqual(list(providers.details("k",{},KEY,[trip()])),[])

    def test_no_accounts_during_block(self):
        item=radar.monitor_combinations(monitor(),date(2027,1,1))[0]
        owners={providers.key(item):[monitor()]}
        stats={"signals":0}
        with patch.dict(free_scan.os.environ,{},clear=True),patch.object(providers,"get_json") as external, \
             patch.object(radar,"api") as db:
            free_scan.run_avia([monitor()],owners,{},stats,1,{})
            free_scan.run_serp([monitor()],owners,{},stats,1,{},True)
            self.assertEqual((stats["aviasales"],stats["serpapi"]),("missing","missing"))
            external.assert_not_called()
            db.assert_not_called()
        def news(retries,now,feeds):
            self.assertFalse(any("news.google.com" in f["url"] for f in feeds))
            rss.FEED_STATUS["A"]={"ok":True}
            return [dict(title="Flight Warsaw to Bangkok 1000 PLN",source="A",link="https://www.fly4free.pl/ok")]
        with patch.object(rss,"read_feeds",side_effect=news),patch.object(radar,"api") as db:
            free_scan.run_news([monitor()],[item],owners,stats,{},True)
            self.assertEqual(db.call_args.args[1],"radar_signals")
            self.assertEqual(stats["signals"],1)

    def test_report_not_before_end(self):
        with patch.object(radar_notices,"api",return_value=None),patch.object(radar_notices,"send") as send:
            radar_notices.pilot_report()
            send.assert_not_called()
