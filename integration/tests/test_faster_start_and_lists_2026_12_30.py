"""r56 (owner reports 2026-12-30, CO-0920 and CO-0895): BackOffice opens sooner because independent Salesforce reads of one start overlap;
the VM pages of an onboarded CO say so; the lists use the Salesforce stage and never an outdated BackOffice reading."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import tools.attended_ce_only_playwright as runner
import tools.serve_attended_open_onboardings_dashboard as dashboard
from integration.onboarding import case3_followup, post_onboard_audit as audit, production_case3_edit as edit
from integration.onboarding import production_create_ui as ui, read_ahead, recent_onboardings as recent, redash_inventory as redash
from integration.onboarding import remote_run_status as rrs
from integration.tests import test_co_onboard_card as onboard_card
from integration.tests import test_production_co_page as co_page
from integration.tests import test_surface_only_create_2026_12_30 as surface
from integration.tests.test_recent_onboardings_2026_11_10 import EU_UUID, NOW, _loader, _payload, _tenant

CE, SURFACE, CASE3 = "case_2_new_ce_only", "case_1_new_surface_only", "case_3_combined_baseline"
ACCOUNT = "001000000000001AAA"
CO = "CO-0920"


class ReadAheadTests(unittest.TestCase):
    def setUp(self):
        self.calls = []

    def read(self, name="x", value=1):
        self.calls.append((name, threading.current_thread() is threading.main_thread()))
        return value

    def test_an_early_result_is_used_once_and_only_for_the_same_read(self):
        with read_ahead.scope():
            read_ahead.start("a", lambda: self.read("early", 7))
            self.assertEqual(read_ahead.get("b", lambda: self.read("other", 8)), 8)
            self.assertEqual(read_ahead.get("a", lambda: self.read("late", 9)), 7)
            self.assertEqual(read_ahead.get("a", lambda: self.read("again", 10)), 10)  # a second check reads again
        self.assertEqual(sorted(name for name, _ in self.calls), ["again", "early", "other"])

    def test_a_failed_or_old_early_read_is_thrown_away(self):
        def broken():
            raise RuntimeError("no answer")
        with read_ahead.scope():
            read_ahead.start("a", broken)
            self.assertEqual(read_ahead.get("a", lambda: self.read(value=3)), 3)
        clock = [100.0]
        ahead = read_ahead.ReadAhead(lambda: clock[0])
        ahead.start("a", self.read)
        clock[0] += read_ahead.MAX_AGE_SECONDS + 1
        self.assertIsNone(ahead.take("a"))
        self.assertIsNone(ahead.take("never started"))

    def test_the_check_reports_its_own_failure(self):
        with read_ahead.scope():
            read_ahead.start("a", lambda: 1 / 0)
            with self.assertRaises(ValueError):
                read_ahead.get("a", mock.Mock(side_effect=ValueError))

    def test_nothing_begins_or_is_shared_outside_the_start(self):
        read_ahead.start("a", self.read)  # no scope: ignored
        self.assertEqual(self.calls, [])
        seen = []
        with read_ahead.scope():
            read_ahead.start("a", lambda: self.read("early", 7))
            other = threading.Thread(target=lambda: seen.append(read_ahead.get("a", lambda: "own read")))
            other.start()
            other.join()
            self.assertEqual(read_ahead.get("a", self.read), 7)
        self.assertEqual(seen, ["own read"])
        self.assertEqual(read_ahead.get("a", lambda: "after"), "after")


class StartReadsTests(unittest.TestCase):
    """The early reads are exactly the reads the checks make: same texts, same number, only overlapped."""

    def test_each_routes_source_check_asks_for_the_text_that_was_begun(self):
        for route, build in ((CE, runner._ce_co_query), (SURFACE, runner._surface_co_query), (CASE3, runner._case3_co_query)):
            with self.subTest(route=route):
                asked = []
                with mock.patch.object(runner, "_sf_records", side_effect=lambda q: asked.append(q) or []):
                    with self.assertRaises(Exception):
                        runner.ROUTES[route].load_source(CO)
                self.assertEqual(asked[0], build(CO))
                begun = []
                with mock.patch.object(read_ahead, "start", side_effect=lambda key, _read: begun.append(key)):
                    runner.begin_source_reads(route, CO, ACCOUNT)
                self.assertEqual(begun, [("sf_records", build(CO)), ("sf_records", runner._dealhub_query(ACCOUNT))])

    def test_a_strange_route_reference_or_account_begins_nothing_for_it(self):
        begun = []
        with mock.patch.object(read_ahead, "start", side_effect=lambda key, _read: begun.append(key)):
            runner.begin_source_reads("case_9", CO, ACCOUNT)
            runner.begin_source_reads(SURFACE, "CO-1' OR", ACCOUNT)
            self.assertEqual(begun, [])
            for account in (None, "", "x' OR 'a'='a", "001"):
                runner.begin_source_reads(SURFACE, CO, account)
        self.assertEqual(set(begun), {("sf_records", runner._surface_co_query(CO))})

    def test_every_check_of_a_vm_start_still_reads_salesforce_once(self):
        row = {"Name": CO, "Account__c": ACCOUNT, "LastModifiedDate": "rev", "Onboarding_Product__c": "Surface",
               "Onboarding_Type__c": "New Product Onboarding"}
        for together in (False, True):
            with self.subTest(together=together):
                lock, asked = threading.Lock(), []

                def sf(args, label=None):
                    with lock:
                        asked.append(args[3])
                    return {"status": 0, "result": {"records": [row]}}

                def records(query):
                    with lock:
                        asked.append(query)
                    return []

                def gate(_values, _inputs, _launch, _issue):  # what the gate and the approval read, in their order
                    runner._sf_records(runner._surface_co_query(CO))
                    runner._sf_records(runner._dealhub_query(ACCOUNT))
                    runner._sf_records(runner._identity_query(CO))
                    dashboard.sf_json(dashboard.ORG_READ_ARGS)
                    return "launched"

                with mock.patch.object(dashboard, "vm_mode", return_value=False), \
                        mock.patch.object(dashboard, "approval_identity", side_effect=lambda o: o), \
                        mock.patch.object(dashboard, "_sf_json_now", side_effect=sf), \
                        mock.patch.object(runner, "_sf_records_now", side_effect=records), \
                        mock.patch.object(dashboard, "detail_row", side_effect=lambda r: dashboard.sf_json(dashboard._detail_args(r)) and row), \
                        mock.patch.object(dashboard, "_salesforce_ready_for_create", return_value=True), \
                        mock.patch.object(dashboard, "_create_ui_inputs", return_value="INPUTS"), \
                        mock.patch.object(ui, "remote_start_values", return_value=({"reference": CO}, "")), \
                        mock.patch.object(ui, "handle_create_post", side_effect=gate):
                    start = dashboard._start_remote_create_together if together else dashboard._start_remote_create
                    self.assertEqual(start(CO, "owner@example.test", "rev"), "launched")
                self.assertEqual(sorted(asked), sorted([dashboard._detail_args(CO)[3], runner._surface_co_query(CO), runner._dealhub_query(ACCOUNT),
                                                        runner._identity_query(CO), dashboard.SALESFORCE_ORG_QUERY]))

    def test_the_org_check_uses_the_early_probe_and_still_judges_it(self):
        done = mock.Mock(returncode=0, stdout=json.dumps({"result": {"records": [{"Id": "00D000000000002"}]}}))
        with mock.patch.dict("os.environ", {"SURFACE_SF_EXPECTED_ORG_ID": "00D000000000001AAA"}), \
                mock.patch.object(dashboard.subprocess, "run", return_value=done) as run, mock.patch.object(dashboard, "set_session_status"):
            with read_ahead.scope():
                read_ahead.start("org_probe", dashboard._org_probe_process)
                status = dashboard.probe_salesforce_readiness()
        self.assertEqual(run.call_count, 1)
        self.assertIsNot(status.state, dashboard.SessionState.READY)  # another org is refused, early or not

    def test_the_time_limit_fits_overlapping_reads(self):
        self.assertGreaterEqual(dashboard.SALESFORCE_PROBE_TIMEOUT_SECONDS, 35)

    def test_only_the_served_dashboard_and_the_runners_own_command_opt_in(self):
        self.assertFalse(dashboard.START_READS_TOGETHER)
        self.assertIsNone(read_ahead._CURRENT.get())


class WholeListTests(unittest.TestCase):
    """Salesforce sends 25 rows of a list view when no limit is given and still says done=true (measured 2026-12-30)."""

    def rows(self, reply):
        asked = []
        with mock.patch.object(dashboard, "vm_mode", return_value=False), \
                mock.patch.object(dashboard, "open_onboardings_view_id", return_value="00BAA000000abcd"), \
                mock.patch.object(dashboard, "sf_json", side_effect=lambda args, label=None: asked.append(args) or reply):
            return dashboard.queue_source_rows(), asked

    def record(self, number):
        return {"columns": [{"fieldNameOrPath": f, "value": "CO-%04d" % number if f == "Name" else "x"} for f in dashboard.QUEUE_FIELDS]}

    def test_the_whole_list_is_asked_for_and_a_cut_one_is_refused(self):
        rows, asked = self.rows({"done": True, "size": 40, "records": [self.record(n) for n in range(1, 41)]})
        self.assertEqual(len(rows), 40)
        self.assertTrue(asked[0][3].endswith("/results?limit=2000"))
        for reply in ({"done": False, "records": [self.record(1)]}, {"done": True, "records": [self.record(1)] * 2000}):
            with self.assertRaises(dashboard.ReadUnavailable):
                self.rows(reply)


class StageAndListTests(unittest.TestCase):
    """CO-0895: user created by hand, stage User Created, operator set; the list said "Primary user missing"."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.parent = Path(temp.name)

    def item(self, live=None, *, age=600, tenant=None, data_at=None):
        payload = _payload("EU", [tenant or _tenant(EU_UUID, campaigns_timeout_hours=None)], age=age,
                           **({"data_at": data_at} if data_at else {}))
        clones = recent.region_clones(_loader({"prod-clone": payload}), NOW)
        with mock.patch.object(audit, "_verified_uuid", return_value=EU_UUID):
            return {"co": "CO-0895", "route": "case3", "created_at": NOW - timedelta(days=16),
                    **recent.co_status(self.parent, "CO-0895", "case3", live, clones)}

    @staticmethod
    def states(item):
        return {c["key"]: c["state"] for c in item["checks"]}

    def test_the_salesforce_stage_answers_the_primary_user_check(self):
        item = self.item()
        self.assertEqual(self.states(item)["primary_user"], "open")
        for stage, state in (("User Created", "done"), ("Onboarding Completed", "done"), ("Scan Completed Successfully", "open"), (None, "open")):
            shown = audit.with_stage(item, stage)
            self.assertEqual(self.states(shown)["primary_user"], state, stage)
            self.assertEqual(shown["open"], 0 if state == "done" else 1)
            self.assertEqual(shown["finished"], item["finished"])  # the rule that moves the stage is not touched
        self.assertEqual(self.states(item)["primary_user"], "open")  # the stored item stays as it was
        self.assertIn("Salesforce stage", audit.card_html(audit.with_stage(item, "User Created"), "CO-0895"))

    def test_the_panel_counts_what_salesforce_knows(self):
        items = [self.item()]
        before = recent.panel_html(items, NOW)
        self.assertIn("1 need attention", before)
        shown = recent.panel_html(recent.with_salesforce(items, {"CO-0895": "User Created"}), NOW)
        self.assertNotIn("need attention", shown)
        self.assertNotIn("Primary user missing", shown)
        self.assertIn("Max scan not checked", shown)
        self.assertIn("the tenant database copy has no Maximum scan Duration", shown)
        closed = recent.panel_html(recent.with_salesforce(items, {"CO-0920": "Account Scanning"}), NOW)
        self.assertIn("Closed in Salesforce", closed)
        self.assertIn("1 all done", closed)
        for unread in (None, {}):  # the open list could not be read: nothing is called closed
            self.assertIn("1 need attention", recent.panel_html(recent.with_salesforce(items, unread), NOW))

    def test_a_stale_copy_still_beats_an_older_backoffice_reading(self):
        old = {"recorded_at": "2026-10-20T10:00:00Z", "recon": "running", "ce": "running",
               "facts": {"surface_status": "RUNNING", "operator_assigned": False, "created_ms": 1_000, "last_recon_ms": 1_500}}
        stale = self.item(old, age=10 * 24 * 3600, data_at=datetime(2026, 11, 1, tzinfo=timezone.utc))
        self.assertEqual([self.states(stale)[key] for key in ("surface_scan", "ce_scan", "operator")], ["done"] * 3)
        newer = {**old, "recorded_at": "2026-11-05T10:00:00Z"}
        fresh_read = self.item(newer, age=10 * 24 * 3600, data_at=datetime(2026, 11, 1, tzinfo=timezone.utc))
        self.assertEqual(self.states(fresh_read)["operator"], "open")
        nothing = self.item(None, age=10 * 24 * 3600, data_at=datetime(2026, 11, 1, tzinfo=timezone.utc))
        self.assertEqual(self.states(nothing)["operator"], "unknown")  # a stale copy alone is still not trusted

    def test_a_set_operator_leaves_only_the_hours_to_check(self):
        log = self.parent / audit.records.RECORDS_SUBDIR
        log.mkdir(parents=True)
        (log / case3_followup.WRITES_FILE).write_text("".join(json.dumps({"co_reference": "CO-0895", "step": step, "result": result}) + "\n"
            for step, result in (("bo_edit", "edit_scan_control_absent_form_left_open"), ("scan_now", "scan_now_no_signal"))), encoding="utf-8")
        tenant = _tenant(EU_UUID, campaigns_timeout_hours=None)
        self.assertEqual(case3_followup.action_items(self.parent, "CO-0895", tenant), [case3_followup.HOURS_ONLY_TEXT])
        self.assertEqual(case3_followup.action_items(self.parent, "CO-0895", {**tenant, "campaigns_timeout_hours": 90}), [])
        for other in ({**tenant, "campaigns_timeout_hours": 24}, {**tenant, "operator_assigned": None}):
            self.assertIn("Technical Advisor's", case3_followup.action_items(self.parent, "CO-0895", other)[0])


class MaxScanColumnTests(unittest.TestCase):
    BASE = {"_id": "a" * 24, "accountName": "Example", "accountUuid": EU_UUID, "accountDomain": "example.test", "alternateDomains": "[]",
            "lastScanStatusEnum": "COMPLETED"}

    def cells(self, query, **over):
        return redash._build_row({**self.BASE, **over}, redash.profile_for(query), [])[0]

    def test_the_value_reaches_the_field_the_list_reads(self):
        from integration.onboarding.leonardo_inventory import minimize_row
        for value, kept in ((90, 90), (24, 24), (1.5, 1.5), (None, None), ("90", None), (True, None), (-1, None), (10 ** 6, None), ({"hours": 90}, None)):
            self.assertEqual(minimize_row(self.cells(253, campaignsTimeoutInHours=value))["campaigns_timeout_hours"], kept, value)
        self.assertNotIn("campaignsTimeoutInHours", self.cells(251, campaignsTimeoutInHours=90))

    def test_the_column_is_known_to_the_wide_queries_only_and_never_missed(self):
        self.assertIn(redash.MAX_SCAN_COLUMN, redash.profile_for(253).known)
        self.assertIn(redash.MAX_SCAN_COLUMN, redash.profile_for(257).known)
        self.assertNotIn(redash.MAX_SCAN_COLUMN, redash.profile_for(251).known)
        self.assertIn(redash.MAX_SCAN_COLUMN, redash.UNREPORTED_COLUMNS)

    def test_the_drift_check_expects_it_only_when_it_is_there(self):
        self.assertNotIn(redash.MAX_SCAN_COLUMN, redash.expected_paths(253))
        self.assertNotIn(redash.MAX_SCAN_COLUMN, redash.expected_paths(253, [{"accountName": "x"}]))
        self.assertIn(redash.MAX_SCAN_COLUMN, redash.expected_paths(253, [{redash.MAX_SCAN_COLUMN: 90}]))


class AfterCreateTests(unittest.TestCase):
    def test_the_two_result_words_become_what_is_left_to_do(self):
        items = case3_followup.after_create_items("edit_values_not_kept", "scan_now_no_signal", SURFACE)
        self.assertEqual(len(items), 2)
        self.assertIn("saved, but the values read back differ", items[0])
        self.assertIn("(hours) is 90", items[0])
        self.assertIn("Scan now", items[1])
        self.assertEqual(case3_followup.after_create_items("edit_verified", "scan_now_verified", SURFACE)[1:], [])
        ce = case3_followup.after_create_items("edit_values_not_kept", None, CE)
        self.assertEqual(len(ce), 1)  # CE-only has no Scan now step
        self.assertIn("(hours) is 24", ce[0])
        self.assertEqual(case3_followup.after_create_items(None, None, SURFACE), [])
        for tenant, count in (({"campaigns_timeout_hours": 24, "operator_assigned": True}, 0), (None, 1),
                              ({"campaigns_timeout_hours": 24, "operator_assigned": None}, 1),
                              ({"campaigns_timeout_hours": 90, "operator_assigned": True}, 1)):
            self.assertEqual(len(case3_followup.after_create_items("edit_values_not_kept", None, CE, tenant)), count, tenant)
        self.assertEqual(len(case3_followup.after_create_items("edit_values_not_kept", "scan_now_verified", SURFACE,
                                                               {"campaigns_timeout_hours": 24, "operator_assigned": True})), 1)

    def test_the_words_cross_with_the_status(self):
        progress = {"steps": [("label", "done")] * 5, "percent": 100, "done": True, "failed": None}
        run = rrs.from_progress(CO, "2026-12-30T21:14:03Z", SURFACE, progress, [],
                                {"bo_edit": "edit_values_not_kept", "scan_now": None})
        self.assertEqual(run["after"], [["bo_edit", "edit_values_not_kept"]])
        self.assertEqual(rrs.clean({k: v for k, v in run.items() if k != "after"})["after"], [])  # an r55 PC sends none

    def test_a_save_that_did_not_read_back_says_which_value(self):
        for row, words in (({"campaignsTimeoutInHours": None, "operatorAccounts": None}, {"row_hours": "none", "row_operators": "0"}),
                           ({"campaignsTimeoutInHours": 90, "operatorAccounts": [{"operatorName": "Example Operator"}]},
                            {"row_hours": "90", "row_operators": "1"})):
            with mock.patch.object(edit, "_row", return_value=("ok", row)):
                self.assertEqual(edit.kept_words({}, {}, "a"), words)
        with mock.patch.object(edit, "_row", return_value=("edit_row_not_found", None)):
            self.assertEqual(edit.kept_words({}, {}, "a"), {"row_hours": "no_row"})


class VmPagesTests(co_page.PageBase):
    """The CO page on the VM after its onboarding (owner screenshots 2026-12-30, CO-0920)."""

    row, vm_page = surface.RouteCoverageTests.row, surface.RouteCoverageTests.vm_page
    RUN = {"co": co_page.ROW["Name"], "state": "done", "since": "2026-12-30T21:13:00Z", "code": "", "route": SURFACE, "percent": 100,
           "steps": ["done"] * 5, "checks": [], "answers": "", "at": "2026-12-30T21:17:00Z", "silent": False,
           "after": [["bo_edit", "edit_values_not_kept"], ["scan_now", "scan_now_no_signal"]]}
    WRONG = ("read-only guidance", "Windows desktop", "Create locked", "Create blocked", "on the review page", "Runs on your PC", "Locked</span>",
             "Production readiness", "Onboard in production</button>")

    def with_run(self, run, problem):
        return mock.patch.multiple(dashboard, _remote_run=lambda _co: run, _remote_run_problem=lambda _co: problem)

    def test_a_finished_run_shows_the_result_and_what_is_left(self):
        with self.with_run(self.RUN, "already_created"):
            main = self.vm_page(self.row())
        for wrong in self.WRONG:
            self.assertNotIn(wrong, main)
        self.assertIn("Still to do by hand in BackOffice", main)
        self.assertIn("saved, but the values read back differ", main)
        self.assertIn("No scan was confirmed by the run", main)

    def test_a_finished_run_with_nothing_left_is_simply_onboarded(self):
        with self.with_run({**self.RUN, "after": [["bo_edit", "edit_verified"], ["scan_now", "scan_now_verified"]]}, "already_created"):
            main = self.vm_page(self.row())
        self.assertIn("Onboarded</span>", main)
        self.assertNotIn("Still to do by hand", main)

    def test_a_create_that_was_not_confirmed_is_never_called_onboarded(self):
        co = co_page.ROW["Name"]
        for outcome in ("uncertain_submit", "created_unverified"):
            listing = {"state": "ok", "by_co": {co: {"outcome": outcome}}}
            with self.subTest(outcome=outcome), mock.patch.object(dashboard.production_views, "create_records_by_co", return_value=listing):
                self.assertEqual(dashboard.remote_start_problem(co, self.row()), "prior_attempt_needs_review")
                main = self.vm_page(self.row())
                self.assertIn("result was not confirmed", main)
                for wrong in ("Onboarded</span>", "Onboarded</h2>", "Onboarded in production", "Nothing is left to start", "<form"):
                    self.assertNotIn(wrong, main)

    def test_a_create_whose_id_is_not_in_salesforce_yet_is_not_onboarded_either(self):
        open_id = {"label": ui.SURFACE_ID_NOT_WRITTEN, "css": "chip-warn", "stage": None, "scan": None, "text": "Not written yet."}
        with mock.patch.object(ui, "onboarded_summary", return_value=open_id), self.with_run(self.RUN, "already_created"):
            main = self.vm_page(self.row())  # the records win over the live status
        for wrong in ("Onboarded</h2>", "Onboarded in production", "Nothing is left to start"):
            self.assertNotIn(wrong, main)
        done = {**open_id, "label": "Onboarded", "css": "chip-ok", "text": "Surface Account ID written and read back"}
        with mock.patch.object(ui, "onboarded_summary", return_value=done), self.with_run(None, "already_created"):
            self.assertIn("Onboarded</h2>", self.vm_page(self.row()))

    def test_a_co_that_can_start_keeps_its_button_and_no_lock(self):
        main = self.vm_page(self.row())
        self.assertIn(">Onboard in production</button>", main)
        for wrong in ("read-only guidance", "Windows desktop", "Create locked"):
            self.assertNotIn(wrong, main)


class VmReviewPageTests(onboard_card.CardBase):
    def test_the_review_page_of_an_onboarded_co(self):
        run = {**VmPagesTests.RUN, "co": "CO-0780", "route": CE, "after": [["bo_edit", "edit_verified"]]}
        with mock.patch.object(dashboard, "_remote_run", return_value=run), mock.patch.object(dashboard, "_remote_run_problem", return_value="already_created"), \
                mock.patch.object(dashboard, "vm_remote_start_enabled", return_value=True):
            page = self.review(vm=True)
        main = page[page.index("<main"):]
        for wrong in VmPagesTests.WRONG:
            self.assertNotIn(wrong, main)
        self.assertNotIn(">Blocked<", main[:main.index("<details")])
        self.assertIn("Onboarded</span>", main)


if __name__ == "__main__":
    unittest.main()
