import sys
import re
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scanner"))
import friends_scanner as scanner
import radar_notices as notices
import telegram_delivery as delivery


class RadarTests(unittest.TestCase):
    now = datetime(2026, 12, 12, tzinfo=timezone.utc)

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
