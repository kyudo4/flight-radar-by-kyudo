import sys
import re
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scanner"))
import friends_scanner as scanner
import google_browser
import radar_notices as notices
import rss
import telegram_delivery as delivery


class RadarTests(unittest.TestCase):
    now = datetime(2026, 12, 12, tzinfo=timezone.utc)

    def test_source_outage_preserves_queue_and_reports_incident_but_runtime_error_fails(self):
        monitor = {"id":"m","user_id":"u","filters":{}}
        due = [dict(id=str(i),monitor_id="m",origin="WAW",destination=d,
                    travel_date="2027-03-01",cabin="economy") for i,d in enumerate(["BKK","FDF","CMB","NRT"])]
        for error, expected, reads in [
                ([(None, [])] * 4, "ok", 4),
                (scanner.gflights.EmptyResultsPage("blank during recovery"), "partial", 1),
                (scanner.gflights.RenderedReadExhausted("missing cards"), "partial", 3),
                (google_browser.BrowserRuntimeError("broken browser install"), "error", 1)]:
            with self.subTest(error=error):
                db=Mock(side_effect=lambda method,path,**kw: {
                    "profiles":[{"id":"u"}],"monitors":[monitor.copy()],
                    "scan_runs":[{"id":"run"}],
                }[path])
                with patch.multiple(scanner, api=db, RESERVED_RUN_ID="", log=Mock(),
                        sync_monitor_scan_items=Mock(), reconcile_existing_monitor_matches=Mock(return_value=set()),
                        refresh_monitor_status=Mock(return_value={}), fetch_due_scan_items=Mock(return_value=due),
                        fetch_scan_queue_summary=Mock(return_value={}),
                        adaptive_query_limits=Mock(return_value={"standard":4,"first":1,"stage":0}),
                        previous_scan_state=Mock(return_value={"google_incident_at":"first-error"}),
                        fetch_preferences=Mock(return_value={}), fetch_task=Mock(side_effect=error),
                        record_task=Mock(return_value=None), scanner_warning=Mock(),
                        reconcile_active_monitor_offers=Mock(return_value=(0,[]))), \
                        patch.object(rss,"collect",return_value=[]), patch.object(delivery,"deliver_pending"), \
                        patch.object(scanner.time,"sleep"):
                    if expected == "error":
                        with self.assertRaises(google_browser.BrowserRuntimeError):
                            scanner.run_reserved_scan()
                    else:
                        self.assertIsNone(scanner.run_reserved_scan())
                        if expected == "ok":
                            scanner.scanner_warning.assert_not_called()
                        else:
                            scanner.scanner_warning.assert_called_once()
                        self.assertEqual(scanner.record_task.call_count,reads)
                        self.assertTrue(scanner.fetch_task.call_args_list[0].args[0]["probe"])
                    self.assertEqual(scanner.fetch_task.call_count,reads)
                result=db.call_args.kwargs["body"]
                self.assertEqual(result["status"],expected)
                self.assertEqual(result["deferred_count"],0 if expected=="ok" else 4)
                if expected=="ok":
                    self.assertEqual(result["sources"]["google_clean_scans"],1)
                    self.assertEqual(result["sources"]["google_incident_at"],"first-error")
                self.assertFalse(result["blocked"])
                if expected=="partial":
                    self.assertEqual(result["sources"]["google"],"unavailable")
                    self.assertEqual(result["sources"]["google_incident_at"],"first-error")

    def test_admin_notices_reuse_google_incident_across_runs(self):
        old="2026-12-11T21:00:00+00:00"
        def db(method,path,**kwargs):
            if path=="scan_runs":
                return [{"status":"partial","finished_at":self.now.isoformat(),"started_at":self.now.isoformat(),
                         "sources":{"google":"unavailable","google_incident_at":old}}]
            if path=="profiles":
                return [{"id":"admin"}]
            return []
        with patch.object(notices,"api",side_effect=db),patch.object(notices,"send") as send:
            notices.health(self.now)
        self.assertEqual(send.call_args.args[1],"health:source:"+old)
        self.assertIn("nie zwrócił czytelnych wyników",send.call_args.args[2])

    def test_one_notice_per_incident_until_two_consecutive_clean_batches(self):
        state = {}
        sent = []
        health_keys = set()
        runs = ("unavailable","partial","unavailable","clean","idle","unavailable",
                "clean","partial","clean","idle","clean","unavailable","unavailable")
        for i, result in enumerate(runs):
            now = self.now + timedelta(hours=i)
            at = now.isoformat()
            outage = result == "unavailable"
            incident, good = scanner.google_incident_state(
                state, unavailable=outage, clean_batch=result=="clean", idle=result=="idle", at=at,
            )
            state = {"google_incident_at":incident, "google_clean_scans":good}
            sources = {**state, "google":"unavailable" if outage else result}
            last = {"status":"partial","finished_at":at,"started_at":at,"sources":sources}

            def db(method,path,**kwargs):
                if path == "scan_runs":
                    return [last]
                if path == "profiles":
                    return [{"id":"admin"}]
                if method == "POST" and path == "rpc/claim_radar_notice":
                    key = kwargs["body"]["p_key"]
                    if key not in health_keys:
                        health_keys.add(key)
                        return {"token":"ticket","chat_id":"test"}
                    return None
                if method == "DELETE":
                    self.assertEqual(kwargs["params"]["notice_key"],"not.like.health:source:*")
                return [{"sent_at":at}]

            with patch.object(notices,"api",side_effect=db), patch.object(
                    notices,"telegram",side_effect=lambda *a: sent.append(i) or {"ok":True}):
                notices.health(now)
        self.assertEqual(sent,[0,11])

    def test_error_without_source_snapshot_breaks_recovery_not_incident(self):
        state = {"google_incident_at":"ongoing","google_clean_scans":1}
        row = {"sources":state,"status":"partial","finished_at":self.now.isoformat()}
        with patch.object(scanner,"api",side_effect=[[row],[{"id":"failed"}]]) as api:
            self.assertEqual(scanner.previous_scan_state(),
                             {"google_incident_at":"ongoing","google_clean_scans":0})
            self.assertEqual(api.call_args.kwargs["params"]["status"],"in.(error,blocked)")
            self.assertEqual(api.call_args.kwargs["params"]["finished_at"],"gt."+row["finished_at"])

    def test_explicit_block_and_unreadable_pages_share_one_incident(self):
        start = self.now.isoformat()
        later = (self.now + timedelta(hours=8)).isoformat()
        state = {"google_incident_at":start, "google_clean_scans":0, "google":"blocked"}
        last = {"status":"blocked","started_at":later,"finished_at":later,"sources":state}
        with patch.object(notices,"api",side_effect=[[last],[{"id":"admin"}],[]]), \
                patch.object(notices,"send") as send:
            notices.health(self.now + timedelta(hours=9))
            self.assertEqual(send.call_args.args[1],"health:source:"+start)
            self.assertIn("Przerwa do",send.call_args.args[2])
        # A separate check has no snapshot, but should also open an incident.
        prior = {"status":"ok","finished_at":start,"sources":{"rss_retry":{}}}
        with patch.object(scanner,"api",side_effect=[[prior],[{"finished_at":later}]]):
            recovered = scanner.previous_scan_state()
            self.assertEqual(recovered["google_incident_at"],later)
            self.assertEqual(recovered["google_clean_scans"],0)

    def test_delivery_receipt_retry_does_not_repeat_notification(self):
        claim={"token":"receipt","chat_id":"test"}
        with patch.object(notices,"api",side_effect=[claim,TimeoutError(),[claim]]) as api, \
                patch.object(notices,"telegram",return_value={"ok":True}) as send, \
                patch.object(notices.time,"sleep"):
            self.assertTrue(notices.send("admin","incident","test"))
            send.assert_called_once()
            self.assertEqual(api.call_args_list[1],api.call_args_list[2])

    def test_rerun_cannot_replace_the_completed_or_running_reservation(self):
        with patch.multiple(scanner, RESERVED_RUN_ID="used", api=Mock(return_value=[]),
                            fetch_task=Mock(), log=Mock()):
            self.assertIsNone(scanner.run_reserved_scan())
            scanner.fetch_task.assert_not_called()
            scanner.api.assert_called_once()
            claim = scanner.api.call_args.kwargs["params"]
            self.assertEqual(claim["status"],"eq.queued")
            self.assertEqual(claim["finished_at"],"is.null")
            self.assertIn("started_at",claim)

    def test_price_hint_and_waiting_monitor_share_without_displacing_retries(self):
        base = dict(origin="WAW",destination="BKK",cabin="economy",monitor_id="regular",user_id="a")
        rows = [dict(base,id=str(i),travel_date=f"2027-01-{i:02}") for i in range(1,12)]
        rows += [dict(base,id="old",travel_date="2027-01-20",monitor_id="old",_wait_hours=48,last_scanned_at="x"),
                 dict(base,id="shared",travel_date="2027-01-11",monitor_id="second",user_id="b",_dated=True,cabin="ECONOMY"),
                 dict(base,id="retry",travel_date="2027-01-25",last_report={"failed":1},_dated=True)]
        tasks = scanner.tasks_from_items(scanner.select_scan_items(rows,10,0))
        self.assertEqual(len(tasks),10)
        self.assertCountEqual(tasks[0]["monitor_ids"],["regular","second"])
        self.assertEqual(tasks[4]["item_ids"],["old"])
        self.assertEqual(tasks[5]["item_ids"],["retry"])
        self.assertEqual(len(set(t["date"] for t in tasks)),10)

    def test_single_slot_batches_resume_rotation_across_runs(self):
        base = dict(origin="WAW", destination="BKK", cabin="first", monitor_id="m")
        rows = [dict(base, id="new", travel_date="2027-01-01"),
                dict(base, id="deal", travel_date="2027-01-02", last_scanned_at="y", last_report={"deal":1}),
                dict(base, id="refresh", travel_date="2027-01-03", last_scanned_at="y"),
                dict(base, id="retry", travel_date="2027-01-04", last_report={"failed":1})]
        offsets = {"standard":5}
        seen = []
        for _ in range(10):
            batch = scanner.select_scan_items(rows, 0, 1, offsets)
            seen.append(batch[0]["id"])
            offsets = scanner.advance_rotation(offsets, batch)
        self.assertCountEqual(seen, ["new"] * 7 + ["deal","retry","refresh"])
        self.assertEqual(offsets, {"standard":5, "first":0})

    def test_recent_block_caps_even_manual_full_pass(self):
        good = dict(status="partial",sources={"google":"ok","recovery_stage":1},
                    failed_count=0,query_count=10,selected_count=10)
        with patch.object(scanner,"FULL_QUEUE_SCAN",True), patch.object(
                scanner,"api",side_effect=[[good,good],[{"id":"block"}],[good,good],[]]):
            self.assertEqual(scanner.adaptive_query_limits(), {"stage":1,"standard":8,"first":2})
            self.assertEqual(scanner.adaptive_query_limits(), {"stage":2,"standard":16,"first":3})

    def test_pending_alert_id_is_recovered_but_duplicate_outbox_is_not_a_new_send(self):
        monitor = {"user_id":"u","id":"m","filters":{"budget_pln":1400}}
        with patch.object(scanner,"api",side_effect=[{"pending_offer_ids":["o"]},[]]):
            self.assertEqual(scanner.reconcile_existing_monitor_matches(monitor), {"o"})
            self.assertFalse(scanner.send_due_alert(
                {"id":"match","stars":3,"telegram_eligible":True},
                {"price_pln":1300,"tags":[]}, monitor, {"chat_id":"test"}))

    def test_single_route_error_streak_is_bounded_and_exclusions_match_airline_code(self):
        self.assertTrue(scanner.source_circuit_open(6,{("WAW","BKK")}))
        flight = {"airline":"LO","airline_name":"Polish Airlines","duration_h":3,"stops":0}
        self.assertFalse(scanner.quality(flight,{"excluded_airlines":[" lo "]}))
        self.assertTrue(scanner.quality(flight,{"excluded_airlines":["  "]}))

    def test_browser_pacing_waits_only_for_remaining_time(self):
        with patch.dict(scanner.os.environ, {"GOOGLE_NAVIGATION_INTERVAL_SECONDS":"5"}), \
                patch.object(google_browser, "_LAST_NAVIGATION", 10), \
                patch.object(google_browser.time, "monotonic", side_effect=[13,15,21,21]), \
                patch.object(google_browser.time, "sleep") as sleep:
            google_browser._pace_navigation()
            google_browser._pace_navigation()
            sleep.assert_called_once_with(2)

    def test_rss_hints_stay_in_scope_and_do_not_create_prices(self):
        base = dict(origin="WAW", cabin="economy", monitor_id="m")
        rows = [dict(base,id="a",destination="SIN",travel_date="2027-01-01"),
                dict(base,id="b",destination="BKK",travel_date="2027-01-02")]
        record = dict(title="Loty Warszawa – Bangkok 1599 PLN", source="Fly4Free PL",
                      link="https://example.com", description="Business 900 EUR 2027-01-02")
        self.assertEqual(rss.route_hints([record],rows),{("WAW","BKK","economy")})
        for title in ("Loty Bangkok – Warszawa", "Loty Warszawa – Bangkok z hotelem",
                      "Loty Warszawa – Kraków"):
            self.assertFalse(rss.route_hints([dict(record,title=title)],rows))
        rows[1]["_hint"] = True
        self.assertEqual(scanner.select_scan_items(rows,1,0),[rows[1]])
        rows[0]["recheck_at"] = "2026-12-01"
        self.assertEqual(scanner.select_scan_items(rows,1,0),[rows[0]])
        monitor = {"filters":{"origins":["WAW"],"destinations":["BKK"],"cabins":["BUSINESS"],
                              "from":"2027-01-02","to":"2027-01-02"}}
        self.assertFalse(rss.candidates([monitor],records=[record]))

    def test_rss_honours_provider_retry_after(self):
        feed = {"name":"demo","url":"https://example.com"}
        retries = {}
        err = rss.urllib.error.HTTPError(feed["url"],429,"limited",
                    {"Retry-After":"Sun, 13 Dec 2026 00:00:00 GMT"},None)
        with patch.object(rss,"FEEDS",[feed]), patch.dict(rss.FEED_STATUS,clear=True), \
                patch.object(rss.urllib.request,"urlopen",side_effect=err) as call:
            self.assertFalse(list(rss.read_feeds(retries,self.now)))
            self.assertEqual(retries["demo"]["until"],self.now.timestamp()+86400)
            self.assertFalse(list(rss.read_feeds(retries,self.now+timedelta(hours=12))))
            self.assertEqual(call.call_count,1)

    def test_shared_rss_hint_never_replaces_google_or_duplicates_search(self):
        row = dict(origin="WAW",destination="BKK",travel_date="2027-01-30",cabin="economy",
                   id="a",monitor_id="ma",user_id="u1",_hint=True)
        other = dict(row,id="b",monitor_id="mb",user_id="u2",_hint=False)
        tasks = scanner.tasks_from_items(scanner.select_scan_items([row,other],1,0))
        self.assertEqual(len(tasks),1)
        self.assertCountEqual(tasks[0]["monitor_ids"],["ma","mb"])
        flight = {"price_pln":1900,"airline":"LO","stops":0,"duration_h":12}
        google = scanner.offer_payload(tasks[0],flight)
        lead = scanner.offer_payload(tasks[0],dict(flight,source="Fly4Free"))
        self.assertNotEqual(google["fingerprint"],lead["fingerprint"])
        self.assertEqual(lead["verification_status"],"pending_verification")

    def test_priority_and_mixed_queue_preserve_shared_queries(self):
        base = dict(origin="WAW",destination="BKK",cabin="economy",monitor_id="old",
                    last_scanned_at=None)
        new = [dict(base,id=str(i),travel_date=f"2027-01-{i:02d}") for i in range(1,21)]
        priority = dict(base,monitor_id="edited",id="p",travel_date="2027-02-01",_first_read=True)
        shared = dict(priority,id="s",monitor_id="shared",_first_read=False,last_scanned_at="2026-12-01")
        failed = dict(base,id="f",travel_date="2027-02-02",last_report={"failed":1})
        refresh = dict(base,id="r",travel_date="2027-02-03",last_scanned_at="2026-12-02")
        deal = dict(refresh,id="d",travel_date="2027-02-04",last_report={"deal":1})
        rows = [failed,refresh,deal,shared,*new,priority]
        self.assertEqual({x["id"] for x in scanner.select_scan_items(rows,1,0)},{"p","s"})
        selected = scanner.select_scan_items(rows,10,0)
        self.assertEqual(len(selected),11)
        self.assertTrue({"p","s","d","f","r"}.issubset({r["id"] for r in selected}))
        self.assertEqual(len({x["travel_date"] for x in selected}),10)
        self.assertEqual(scanner.select_scan_items([failed,*new],1,0),[new[0]])

    def test_one_isolated_read_failure_is_not_a_block_or_database_failure(self):
        clean = dict(status="partial",sources={"google":"ok","recovery_stage":1},
                     failed_count=0,query_count=10,selected_count=10)
        failed = dict(clean,failed_count=1,sources={"google":"partial","recovery_stage":1,"google_errors":1})
        self.assertEqual(scanner.recovery_stage([clean,failed]),2)
        self.assertEqual(scanner.recovery_stage([failed,failed]),1)
        self.assertEqual(scanner.recovery_stage([dict(clean,failed_count=1),clean]),1)
        self.assertEqual(scanner.recovery_stage([dict(failed,blocked=True),clean]),0)
        self.assertEqual(scanner.recovery_stage([dict(failed,query_count=8),clean]),1)

    def test_rss_failed_feed_waits_without_hiding_healthy_feed(self):
        retries = {}
        def fake(feed):
            name=feed["name"]
            ok=name=="healthy"
            rss.FEED_STATUS[name]={"ok":ok}
            return [name] if ok else []
        with patch.object(rss,"FEEDS",[{"name":"broken"},{"name":"healthy"}]), \
                patch.object(rss,"items",side_effect=fake) as read, patch.dict(rss.FEED_STATUS,clear=True):
            self.assertEqual(list(rss.read_feeds(retries,self.now)),["healthy"])
            self.assertEqual(retries["broken"]["streak"],1)
            self.assertEqual(list(rss.read_feeds(retries,self.now+timedelta(minutes=55))),["healthy"])
            self.assertTrue(rss.FEED_STATUS["broken"]["waiting"])
            self.assertEqual(read.call_count,3)
            self.assertEqual(list(rss.read_feeds(retries,self.now+timedelta(hours=1))),["healthy"])
            self.assertEqual(retries["broken"]["until"],int(self.now.timestamp())+10800)

    def test_pause_is_annotated_and_admin_gets_local_deadline(self):
        from unittest.mock import mock_open
        out=mock_open()
        with patch.dict(scanner.os.environ,{"GITHUB_OUTPUT":"mock"}),patch("builtins.open",out),patch("builtins.print") as emit:
            scanner.report_controlled_pause()
        self.assertIn("::warning",emit.call_args_list[0].args[0])
        self.assertEqual(emit.call_args_list[1].args[0],"google_paused=true")
        status,detail,recover=notices.check_health({"status":"blocked","finished_at":self.now.isoformat()},self.now)
        self.assertEqual(status,"blocked")
        self.assertIn("07:00:00",detail)
        self.assertFalse(recover)

    def test_timer_updates_satisfy_supabase_safe_updates(self):
        root = Path(__file__).resolve().parents[1] / "supabase"
        for path in (root / "schema.sql", root / "radar_timer.sql",
                     root / "migrations/20261212000500_scope_radar_timer.sql"):
            updates = re.findall(r"update\s+radar_private\.timer\b[^;]*", path.read_text(), re.I)
            self.assertTrue(updates, path)
            for statement in updates:
                self.assertRegex(statement.lower(), r"\bwhere\b", path.name)

    def test_failed_only_is_not_a_full_pass(self):
        with patch.dict(scanner.os.environ,{"FAILED_ONLY":"true"}), patch.object(scanner,"api",return_value=[]) as api:
            scanner.fetch_due_scan_items(["m"], self.now)
            params=api.call_args.kwargs["params"]
            self.assertEqual(params["last_report->>failed"],"eq.1")
            self.assertNotIn("or",params)

    def test_progress_counts_only_finished_unique_queries(self):
        self.assertEqual(scanner.scan_progress(80, 40, 0)["coverage_percent"], 0)
        self.assertEqual(scanner.scan_progress(80, 40, 20), {
            "due_count":80, "selected_count":40, "deferred_count":60, "coverage_percent":25})

    def test_recheck_precedes_refresh(self):
        base = dict(origin="WAW",destination="BKK",travel_date="2027-01-30",cabin="economy",
                    monitor_id="m",last_scanned_at="2026-12-10")
        requested = dict(base, recheck_at="2026-12-11",travel_date="2027-01-31")
        self.assertEqual(scanner.select_scan_items([base, requested], 1, 0), [requested])

    def test_confirmed_telegram_never_reenters_send_retry_on_database_timeout(self):
        row = dict(id="r", chat_id="test", message_text="test")
        with patch.object(delivery, "api", side_effect=[[row], TimeoutError(), False, False, [row]]) as api, \
                patch.object(delivery, "telegram", return_value={"ok":True}) as send, \
                patch.object(delivery.time, "sleep"):
            result = delivery.deliver_pending()
        send.assert_called_once()
        self.assertEqual(result["sent"], 1)
        self.assertEqual(result["retried"], 0)
        self.assertEqual(set(api.call_args.kwargs["body"]), {"sent_at"})

    def test_slow_query_spends_more_time_and_shared_work_runs_once(self):
        tasks = [dict(user_ids=list(u), monitor_ids=list(u)) for u in ("A","A","B","B","AB")]
        times = iter([0,18,18,19,19,20,20,21,21,22])
        order = list(scanner.fair_runtime(tasks, lambda: next(times)))
        self.assertEqual(["".join(t["user_ids"]) for t in order], ["A","B","B","AB","A"])

    def test_resume_only_healthy_work_within_original_limits(self):
        tasks = [{"cabin":"economy"}]*8 + [{"cabin":"first"}]*2
        limits = {"standard":10,"first":2}
        self.assertEqual(scanner.continuation_budget(tasks,10,9,True,False,limits),
                         {"standard":2,"first":0})
        for done,timeout,blocked in [(8,True,False),(10,True,True),(10,False,False)]:
            self.assertIsNone(scanner.continuation_budget(tasks,10,done,timeout,blocked,limits))

    def test_health_never_pushes_through_a_block_or_running_scan(self):
        for status in ("blocked","error","running","queued","partial"):
            result = notices.check_health(dict(started_at=(self.now-timedelta(hours=2)).isoformat(),
                                                status=status,deferred_count=12), self.now)
            self.assertEqual(result[-1],status=="partial")
        self.assertFalse(notices.check_health(dict(started_at=self.now.isoformat(),
                                                  status="partial",deferred_count=1), self.now)[-1])

    def test_charter_total_time_links_and_identity(self):
        leg = dict(origin="WAW",destination="BKK",depart_at="2027-01-01T10:00:00+01:00",
                   airline="A & B", price=600, link="https://r.pl/bilety-czarterowe")
        inbound = dict(leg,origin="BKK",destination="WAW",depart_at="2027-01-10T12:00:00+07:00")
        item = dict(kind="round_trip",leg=leg,return_leg=inbound,price=1200)
        key,msg = notices.charter_notice(item,self.now)
        self.assertIn("A &amp; B",msg)
        self.assertIn("Powrót: Bangkok (BKK)",msg)
        self.assertEqual(key,notices.charter_notice(dict(item,leg=dict(leg,price=400),price=1000),self.now)[0])
        for bad in [dict(item,price=900),dict(item,kind="lead"),dict(item,leg=dict(leg,link="https://example.org"))]:
            self.assertIsNone(notices.charter_notice(bad,self.now))
        self.assertIsNone(notices.charter_notice(item,self.now+timedelta(days=40)))

    def test_no_message_without_database_claim(self):
        with patch.object(notices,"api",return_value=None), patch.object(notices,"telegram") as tg:
            self.assertFalse(notices.send("user","key","message"))
            tg.assert_not_called()

    def test_another_day_with_a_higher_price_is_saved_and_queued(self):
        task = dict(origin="WAW",dest="BKK",date="2027-01-02",cabin="economy")
        monitor = dict(id="m",user_id="u",filters=dict(budget_pln=2000,max_stops=1,max_duration_h=20))
        flight = dict(airline="G9",airline_name="Air Arabia",price_pln=1400,duration_h=14,stops=1)
        previous = [dict(offer_id="old",min_price_for_user=1300,flight_offers=dict(flight,
            route="WAW → BKK",travel_date="2027-01-01",cabin="ECONOMY",price_pln=1300))]

        def fake_api(method,path,body=None,params=None):
            if path=="telegram_connections":
                return [{"chat_id":"123"}]
            return [dict(body,id=path)] if body else []

        with patch.object(scanner,"api",side_effect=fake_api) as api:
            self.assertEqual(scanner.process_candidate(monitor,task,flight,previous,preferences={}), (1,1))
            self.assertIn("telegram_outbox",[call.args[1] for call in api.call_args_list])

    def test_return_can_be_only_reason_for_rejection(self):
        flight = dict(price_pln=1500,stops=1,duration_h=10,return_stops=2,return_duration_h=10,round_trip_verified=True)
        f = dict(trip_type="round_trip",budget_pln=2000,max_stops=1,max_duration_h=20)
        self.assertEqual(scanner.rejection(flight,f),"stops")
        self.assertEqual(scanner.rejection(dict(flight,return_stops=1),f),"matched")
        self.assertEqual(scanner.rejection(dict(flight,return_duration_h=30),f),"duration")
