"""2026-12-28 (docs/72): the viewer role sees the overview, a small CO page and (2026-12-29) Tenants and Approvals; nothing else.

Hermetic: temporary folders, synthetic data, a loopback server; no Salesforce, process or network call.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import tempfile
import threading
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import tools.ingest_clone_push as push
import tools.publish_vm_snapshot as publisher
import tools.serve_attended_open_onboardings_dashboard as dashboard
from integration.onboarding import production_approval
from integration.onboarding import viewer_view as vv
from integration.onboarding import vm_snapshot as vs
from integration.tests import test_vm_snapshot_dashboard as base
from integration.tests.test_vm_local_accounts_2026_12_16 import (
    OPERATOR, TEMP, VIEWER as LOCAL_VIEWER, VmLocalAccountsCase, _session_cookie, secure_store)
from integration.tests.test_vm_proxy_mode import OWNER, PUBLIC, PUBLIC_HOST, SECRET, SECRET_HEADER, VIEWER
from integration.tests.test_records_push import record as create_record
from integration.onboarding import production_create_record as pcr

TODAY = date(2026, 12, 28)
NOW = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
RECORD_ID = "a0X000000000001AAA"
CE, NEW = "Credential Exposure", "New Product Onboarding"
SECRETS = {"Main_Domain__c": "planted-main.example", "Alternate_Domains__c": "planted-alt.example",
           "Email_Domains__c": "planted-mail.example", "Primary_User_Name__c": "Planted Person",
           "Surface_Account_ID__c": "PLANTEDSURFACEID0001", "Account_UUID__c": "abcdef0123456789abcdef0123456789",
           "Account__c": "001PLANTEDACCOUNT1"}


def facts(**changes):
    values = {"co": "CO-0001", "account": "Example One", "product": CE, "kind": NEW, "stage": "Request Approved",
              "approval": "Approved", "start": "2026-12-29", "route": True, "check": "clear"}
    return vv.CoFacts(**{**values, **changes})


def label(**changes):
    return vv.classify(facts(**changes), TODAY, 2).label


class StatusTests(unittest.TestCase):
    def test_ready_needs_approval_route_window_clear_check_and_readable_records(self):
        self.assertEqual(label(), "Ready to onboard")
        cases = {
            "Waiting for Salesforce approval": {"approval": "Pending"},
            "Rejected in Salesforce": {"approval": "Rejected"},
            "Approved; needs manual onboarding": {"route": False},
            "Approved; onboarding opens 30 Dec 2026": {"start": "2027-01-01"},
            "Approved; start date not available": {"start": ""},
            "Not verified: dashboard records unavailable": {"record": vv.RECORD_UNAVAILABLE},
            "Not verified: tenant check still running": {"check": vv.CHECKING},
            "Check the stage in Salesforce": {"stage": "On Hold"},
        }
        for expected, changes in cases.items():
            self.assertEqual(label(**changes), expected)
        self.assertEqual(label(approval=""), "Waiting for Salesforce approval")
        for code in ("", "unavailable", "clone_stale", "not_checked", "region_not_checked", "a_new_code"):
            self.assertEqual(label(check=code), "Not verified: tenant check unavailable", code)
        for code in vv.MATCH_CHECKS:
            self.assertEqual(label(check=code), "Needs attention: possible existing tenant", code)
            self.assertEqual(label(check=code, start="2027-03-01"), "Needs attention: possible existing tenant", code)

    def test_the_window_opens_exactly_two_days_before(self):
        self.assertEqual(label(start="2026-12-30"), "Ready to onboard")
        self.assertEqual(label(start="2026-12-31"), "Approved; onboarding opens 29 Dec 2026")

    def test_old_data_is_never_ready(self):
        for changes in ({}, {"renewal": True, "check": "tenant_found"}):
            status = vv.classify(facts(**changes), TODAY, 2, "27 Dec 09:00 UTC")
            self.assertEqual((status.label, status.tone), ("Was ready at 27 Dec 09:00 UTC", vv.NEUTRAL))

    def test_renewals(self):
        self.assertEqual(label(renewal=True, check="tenant_found"), "Ready to renew")
        self.assertEqual(label(renewal=True, check="tenant_missing"), "Needs attention: tenant to renew not confirmed")
        self.assertEqual(label(renewal=True, check="clone_stale"), "Not verified: tenant check unavailable")
        self.assertEqual(vv.classify(facts(renewal=True, check="tenant_found", renewed=True), TODAY, 2).bucket, vv.PROGRESS)

    def test_each_co_is_in_one_list(self):
        for stage in vv.TENANT_STAGES:
            self.assertEqual(vv.classify(facts(stage=stage), TODAY, 2).bucket, vv.PROGRESS)
        for changes in ({"record": vv.RECORD_VERIFIED}, {"record": vv.RECORD_UNCONFIRMED}, {"check": "onboarded"},
                        {"check": "uuid_not_in_clone"}):
            self.assertEqual(vv.classify(facts(**changes), TODAY, 2).bucket, vv.PROGRESS, changes)
        self.assertEqual(vv.classify(facts(stage="Onboarding Completed", record=vv.RECORD_UNCONFIRMED), TODAY, 2).bucket, vv.DONE)
        self.assertEqual(label(record=vv.RECORD_UNCONFIRMED), "Needs attention: creation not confirmed")

    def test_unknown_is_never_green(self):
        for code in ("", "unavailable", "clone_stale", "a_new_code", "clear"):
            self.assertNotEqual(vv.classify(facts(stage="Account Scanning", check=code), TODAY, 2).tone, vv.OK, code)
            self.assertNotEqual(vv.tenant_check(facts(check=code))[0], vv.OK, code)

    def test_the_tenant_and_approval_facts_have_no_field_for_uuids_or_people(self):
        self.assertEqual(set(vv.TenantFacts.__dataclass_fields__), {"name", "region", "domain", "licence", "start", "end", "scan_at",
                                                                    "scan_status", "primary_user", "state", "tenant_id", "has_uuid", "quota",
                                                                    "alternates", "interval", "spycloud", "scan_duration",
                                                                    "live_status", "live_at"})
        self.assertEqual(set(vv.ApprovalFacts.__dataclass_fields__), {"co", "customer", "route", "issued_by", "issued_at",
                                                                      "expires_at", "state", "listed"})

    def test_the_facts_have_no_field_for_sensitive_values(self):
        names = set(vv.CoFacts.__dataclass_fields__)
        self.assertEqual(names, {"co", "account", "product", "kind", "stage", "approval", "start", "completed_at", "route", "renewal",
                                 "renewed", "check", "record", "record_at", "uuid_written", "stage_read_back", "record_id"})


class PageTests(unittest.TestCase):
    def sources(self, **changes):
        values = {"now": NOW, "salesforce_at": NOW - timedelta(minutes=5), "tenants_at": NOW, "records_at": NOW,
                  "completed_at": NOW - timedelta(minutes=5), "queue_ok": True, "completed_ok": True}
        return vv.Sources(**{**values, **changes})

    def render(self, items, **options):
        return vv.render_overview(items, options.pop("sources", self.sources()), days_before=2, **options)

    def test_a_list_that_did_not_load_is_not_zero(self):
        html = self.render([], sources=self.sources(queue_ok=False, completed_ok=False))
        self.assertIn("Next to onboard (—)", html)
        self.assertIn("Done, last 30 days (—)", html)
        self.assertEqual(html.count("could not be loaded"), 3)
        self.assertIn("Next to onboard (0)", self.render([]))

    def test_order_and_the_done_window(self):
        done = [facts(co=f"CO-1{index:03d}", stage="Onboarding Completed", completed_at=stamp) for index, stamp in enumerate(
            ("2026-12-01T10:00:00Z", "2026-12-20T10:00:00Z", "2026-11-01T10:00:00Z", ""))]
        html = self.render([facts(co="CO-0009", start=""), facts(co="CO-0008", start="2027-01-05"), facts(co="CO-0007"), *done])
        order = re.findall(r"class='co' href='/co/(CO-[0-9]+)'", html)
        self.assertEqual(order, ["CO-0007", "CO-0008", "CO-0009", "CO-1001", "CO-1000", "CO-1003"])
        self.assertIn("CO-1002", self.render(done, done_days=90))

    def test_search_covers_the_shown_values_and_is_escaped(self):
        items = [facts(co="CO-0001", account="Alpha <b>"), facts(co="CO-0002", account="Beta")]
        html = self.render(items, query="alpha")
        self.assertIn("CO-0001", html)
        self.assertNotIn("CO-0002", html)
        self.assertIn("Alpha &lt;b&gt;", html)
        html = self.render(items, query="'><script>x&y")
        self.assertNotIn("<script", html)
        self.assertIn("Nothing matches the search.", html)
        self.assertIn("&amp;q=%27%3E%3Cscript%3Ex%26y", html)

    def test_the_salesforce_link_has_a_fixed_host_and_a_checked_id(self):
        link = vv.salesforce_link(facts(record_id=RECORD_ID))
        self.assertIn("href='https://pentera.my.salesforce.com/" + RECORD_ID + "'", link)
        self.assertIn("rel='noopener noreferrer'", link)
        for bad in ("", "../x", "a0X' onclick='x", "a0X00000000000", RECORD_ID + "/e"):
            self.assertEqual(vv.salesforce_link(facts(record_id=bad)), "")

    def test_done_never_says_by_hand(self):
        html = self.render([facts(stage="Onboarding Completed", completed_at="2026-12-20T10:00:00Z", check="")])
        self.assertIn("No dashboard record", html)
        self.assertIn("Not verified", html)
        self.assertNotIn("by hand", html)
        self.assertEqual(vv.record_text(facts(renewal=True))[1], "Not tracked for renewals")

    def test_old_data_shows_a_warning(self):
        html = self.render([facts()], sources=self.sources(salesforce_at=NOW - timedelta(hours=7)))
        self.assertIn("snapbanner stale", html)
        self.assertIn("Was ready at", html)
        self.assertIn("time is not available", self.render([facts()], sources=self.sources(salesforce_at=None)))


class TenantAndApprovalPageTests(unittest.TestCase):
    EU = vv.RegionFacts("EU", True, 5473, NOW)
    US = vv.RegionFacts("US", True, 210, NOW)

    def test_nothing_is_listed_before_a_search(self):
        tenant = vv.TenantFacts("Example One", "EU", "one.example")
        for query in ("", " ", "e", "  e "):
            html = vv.render_tenants([tenant], [self.EU, self.US], query=query)
            self.assertNotIn("one.example", html)
            self.assertIn("Type at least 2 characters", html)
        for query in ("example one", "ONE.EXA"):
            self.assertIn("Tenants found (1)", vv.render_tenants([tenant], [self.EU, self.US], query=query))

    def test_the_rows_are_capped_and_the_count_is_true(self):
        many = [vv.TenantFacts(f"Example {index:03d}", "EU") for index in range(vv.TENANT_ROWS_MAX + 7)]
        html = vv.render_tenants(many, [self.EU, self.US], query="example")
        self.assertIn(f"Tenants found ({vv.TENANT_ROWS_MAX + 7})", html)
        self.assertEqual(html.count("<td class='tm-tenant'>"), vv.TENANT_ROWS_MAX)
        self.assertIn("Only the first 50 are shown", html)

    def test_a_missing_region_is_never_no_tenant(self):
        down = vv.RegionFacts("US", False)
        html = vv.render_tenants([], [self.EU, down], query="example")
        self.assertIn("US tenants could not be loaded", html)
        self.assertIn("No tenant matches in the regions that were loaded.", html)
        html = vv.render_tenants([], [vv.RegionFacts("EU", False), down], query="example")
        self.assertIn("It is not empty: the data is missing.", html)
        self.assertNotIn("No tenant matches", html)
        self.assertIn("snapbanner stale", vv.render_tenants([], [vv.RegionFacts("EU", True, 1, NOW, True), self.US]))

    def test_unknown_primary_user_is_not_missing_and_values_are_escaped(self):
        html = vv.render_tenants([vv.TenantFacts("Example <b>", "EU")], [self.EU], query="<b>")
        self.assertIn("Example &lt;b&gt;", html)
        self.assertIn("Not available", html)
        self.assertNotIn("Missing", html)

    def test_the_details_are_the_operators_facts(self):
        tenant = vv.TenantFacts("Example One", "EU", "one.example", scan_at="2026-12-28T14:05:00Z", scan_status="COMPLETED",
                                start="2026-10-01", state="Enabled", tenant_id="68c9ab", has_uuid=False, quota="10000 / 10000 / —",
                                alternates=tuple(f"alt{index}.example" for index in range(22)), interval="no schedule", spycloud=True,
                                scan_duration="12 h 03 m", live_status="RUNNING", live_at="2026-12-29T09:00:00Z")
        html = vv.render_tenants([tenant], [self.EU, self.US], query="example")
        for label, value in (("Tenant ID", "<code>68c9ab</code> <span class='tm-warn'>no UUID</span>"), ("Scan interval", "no schedule"),
                             ("SpyCloud", "ON"), ("Account", "Enabled"), ("Licence start", "1 Oct 2026"),
                             ("Last scan", "28 Dec 2026 14:05 UTC"), ("Last scan duration", "12 h 03 m"),
                             ("BackOffice check", "Running, 29 Dec 2026 09:00 UTC")):
            self.assertIn("<dt>" + label + "</dt><dd>" + value + "</dd>", html)
        self.assertIn("10000 / 10000 / —</abbr>", html)
        self.assertIn("alt19.example and 2 more", html)
        self.assertNotIn("alt20.example", html)
        for query, found in (("68C9AB", 1), ("68c9", 0), ("alt21.example", 1)):  # a whole ID, or part of any domain
            self.assertIn(f"Tenants found ({found})", vv.render_tenants([tenant], [self.EU], query=query))
        blank = vv.render_tenants([vv.TenantFacts("Example Two", "EU", alternates=("<b>",))], [self.EU], query="example")
        self.assertIn("<dt>SpyCloud</dt><dd>—</dd>", blank)  # unknown is neither ON nor OFF
        self.assertIn("&lt;b&gt;", blank)
        self.assertIn("<dt>Last scan</dt><dd>Never</dd>", blank)
        self.assertNotIn("BackOffice", blank)

    def test_approvals(self):
        items = [vv.ApprovalFacts("CO-0001", "Example <One>", "CE-only", "owner@example.com", "2026-12-28T10:00:00Z",
                                  "2027-01-04T10:00:00Z", "valid", True),
                 vv.ApprovalFacts("CO-0002", "Beta", "Surface + CE", "owner@example.com", "2026-12-01T10:00:00Z",
                                  "2026-12-08T10:00:00Z", "consumed")]
        html = vv.render_approvals(items, state="ok")
        for text in ("Create approvals (2)", "href='/co/CO-0001'", "Example &lt;One&gt;", "28 Dec 10:00 UTC", "Valid", "Used"):
            self.assertIn(text, html)
        self.assertNotIn("href='/co/CO-0002'", html)  # no viewer page for it: no dead link
        self.assertIn("Create approvals (1)", vv.render_approvals(items, state="ok", query="beta"))
        for state in ("unavailable", "unreadable"):
            html = vv.render_approvals([], state=state)
            self.assertIn("Create approvals (\u2014)", html)
            self.assertIn("It is not empty", html)


class DataTests(unittest.TestCase):
    ROW = {"co": "CO-0100", "account": "Example Five", "product": CE, "type": NEW, "completed_at": "2026-12-20T10:00:00Z",
           "record_id": RECORD_ID}

    def test_malformed_data_is_unavailable_not_shorter(self):
        good = {"queue_read_at": "2026-12-28T11:00:00Z", "read_at": "2026-12-28T11:00:00Z", "rows": [self.ROW],
                "record_ids": {"CO-0001": RECORD_ID, "CO-0002": "bad id", "x": RECORD_ID}}
        parsed = vv.parse_data(good)
        self.assertEqual((parsed["rows"], parsed["record_ids"]), ([self.ROW], {"CO-0001": RECORD_ID}))
        for broken in ({"rows": [self.ROW, {**self.ROW, "domain": "x"}]}, {"rows": [{**self.ROW, "co": "CO-1' OR"}]},
                       {"rows": [self.ROW] * 501}, {"rows": None}, {"read_at": "yesterday"}):
            self.assertIsNone(vv.parse_data({**good, **broken})["rows"], broken)
        self.assertIsNone(vv.parse_data(["x"])["rows"])

    def test_a_failed_read_keeps_the_last_good_value_with_its_own_time(self):
        before = {"queue_read_at": "a", "read_at": "2026-12-27T11:00:00Z", "rows": [self.ROW], "record_ids": {"CO-0001": RECORD_ID}}
        merged = vv.merge_data({"queue_read_at": "2026-12-28T11:00:00Z", "read_at": None, "rows": None, "record_ids": None}, before)
        self.assertEqual(merged, {**before, "queue_read_at": "2026-12-28T11:00:00Z"})
        merged = vv.merge_data({"queue_read_at": "b", "read_at": "c", "rows": [], "record_ids": {}}, before)
        self.assertEqual((merged["rows"], merged["read_at"], merged["record_ids"]), ([], "c", {}))

    def test_the_query_is_one_bounded_select_of_six_fields(self):
        query = dashboard.COMPLETED_LIST_QUERY
        self.assertTrue(query.startswith("SELECT Id, Name, Account_Name__c, Onboarding_Product__c, Onboarding_Type__c, "
                                         "Completed_Time_Stamp__c FROM Customer_Onboarding__c WHERE "))
        self.assertTrue(query.endswith("Completed_Time_Stamp__c = LAST_N_DAYS:90 ORDER BY Completed_Time_Stamp__c DESC LIMIT 500"))
        self.assertNotIn(";", query)

    def test_the_salesforce_reads_are_checked(self):
        record = {"attributes": {}, "Id": RECORD_ID, "Name": "CO-0100", "Account_Name__c": "Example Five", "Onboarding_Product__c": CE,
                  "Onboarding_Type__c": NEW, "Completed_Time_Stamp__c": "2026-12-20T12:00:00.000+0200"}
        with patch.object(dashboard, "_aggregate_records", return_value=[record]) as read:
            self.assertEqual(dashboard.completed_onboardings(), [self.ROW])
            self.assertEqual(dashboard.salesforce_record_ids(("CO-0100",)), {"CO-0100": RECORD_ID})
            self.assertEqual(read.call_args[0][0], "SELECT Id, Name FROM Customer_Onboarding__c WHERE Name IN ('CO-0100')")
            self.assertEqual(dashboard.salesforce_record_ids(()), {})
            with self.assertRaises(dashboard.ReadUnavailable):
                dashboard.salesforce_record_ids(("CO-0100' OR Name != '",))
        for bad in ({"Name": None}, {"Completed_Time_Stamp__c": None}):
            with patch.object(dashboard, "_aggregate_records", return_value=[record, {**record, **bad}]):
                with self.assertRaises(dashboard.ReadUnavailable):
                    dashboard.completed_onboardings()

    def test_each_read_fails_alone_and_never_raises(self):
        with patch.object(dashboard, "completed_onboardings", side_effect=dashboard.ReadUnavailable()), \
                patch.object(dashboard, "salesforce_record_ids", return_value={"CO-0001": RECORD_ID}):
            fresh, counts = publisher.collect_viewer_reads(["CO-0001"], NOW)
        self.assertEqual((fresh["rows"], fresh["read_at"], fresh["record_ids"]), (None, None, {"CO-0001": RECORD_ID}))
        self.assertEqual((counts["completed_unavailable"], counts["record_ids_unavailable"]), (1, 0))

    def test_the_records_marker_is_the_ingest_tools_file(self):
        self.assertEqual(dashboard.VIEWER_RECORDS_MARKER, push.RECORDS_HIGH_WATER_NAME)


def viewer_files(**data):
    now = datetime.now(timezone.utc)
    files = {name: value for name, value in base.FILES.items()}
    details = json.loads(files[vs.CO_DETAILS_FILE])["details"]
    for reference in details:
        details[reference].update(SECRETS, Onboarding_Comments__c="planted comment text")
    files[vs.CO_DETAILS_FILE] = json.dumps({"details": details}).encode()
    files[vs.PRODUCTION_INPUTS_FILE] = json.dumps({"inputs": {"CO-0001": {
        "product": CE, "type": NEW, "region": "", "identity": {"names": ["Planted Tenant Name"], "domains": ["planted-main.example"]}}}}).encode()
    published = {"queue_read_at": vv.stamp(now), "read_at": vv.stamp(now), "record_ids": {"CO-0001": RECORD_ID},
                 "rows": [{**DataTests.ROW, "completed_at": vv.stamp(now - timedelta(days=3))},
                          {**DataTests.ROW, "co": "CO-0101", "completed_at": vv.stamp(now - timedelta(days=60))}], **data}
    files[vs.VIEWER_DATA_FILE] = json.dumps(published).encode()
    return files


class ViewerServerCase(base.SnapshotDashboardCase):
    data: dict = {}
    files = None

    def setUp(self):
        with patch.object(base, "FILES", self.files or viewer_files(**self.data)):
            super().setUp()

    server = None

    def request(self, method, path, headers=None, body=b""):
        """One server for the whole test (the shared helper starts one per request, half a second each)."""
        if self.server is None:
            self.server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
            threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
            self.addCleanup(self.server.server_close)
            self.addCleanup(self.server.shutdown)
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        try:
            connection.request(method, path, body, {"Host": PUBLIC_HOST, SECRET_HEADER: SECRET, **(headers or {})})
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read().decode("utf-8", "replace")
        finally:
            connection.close()

    def view(self, path, email=VIEWER, method="GET", body=b"", **headers):
        return self.request(method, path, {dashboard.PROXY_IDENTITY_HEADER: email, **headers}, body)


OPERATOR_PAGES = ("/onboard", "/onboard/CO-0001", "/history", "/dev/history", "/prod", "/prod/tenants/", "/prod/approvals/x",
                  "/prod/matches", "/tenants", "/inventory", "/inventory?env=prod-clone", "/dev", "/dev/onboarded", "/search?q=planted",
                  "/search?q=CO-0001", "/connection", "/admin/users", "/attended/ce-only-runner-status?ref=CO-0001",
                  "/attended/co0702-runner-status", "/co/CO-0001/", "/co/co-0001", "/CO/CO-0001", "/co/CO-0001%2F..",
                  "/favicon.ico", "/no/such/page", "/co/CO-9999", "/co/CO-0002x")


class GateTests(ViewerServerCase):
    def assert_nothing_sensitive(self, page, where):
        for value in (*SECRETS.values(), "planted", "Planted", "comment text"):
            self.assertNotIn(value, page, where)
        for text in ("/prod/matches", "/onboard", "/admin", "/history", "/dev", "/inventory", "/search", "127.0.0.1", "on my PC", "Create locked", "--collect",
                     dashboard.REMOTE_START_PATH):
            self.assertNotIn(text, page, where)

    def test_the_overview_shows_the_three_lists_and_nothing_else(self):
        status, _, page = self.view("/")
        self.assertEqual(status, 200)
        for text in ("Next to onboard (2)", "In progress (0)", "Done, last 30 days (1)", "CO-0001", "CO-0100", base.SENTINEL_ACCOUNT,
                     "https://pentera.my.salesforce.com/" + RECORD_ID, "VIEW ONLY"):
            self.assertIn(text, page)
        self.assertNotIn("CO-0101", page)
        self.assertIn("CO-0101", self.view("/?done=90")[2])
        self.assert_nothing_sensitive(page, "/")
        self.assertNotRegex(page, r"<form[^>]*method='post'")

    def test_the_co_page(self):
        for path, texts in (("/co/CO-0001", ("CO-0001", "Salesforce approval", "Who acts next")),
                            ("/co/CO-0001?env=prod&comment-update=verified", ("CO-0001",)),
                            ("/co/CO-0100", ("Onboarding completed", "Completed")), ("/co/CO-0101", ("CO-0101",))):
            status, _, page = self.view(path)
            self.assertEqual(status, 200, path)
            for text in texts:
                self.assertIn(text, page)
            self.assert_nothing_sensitive(page, path)

    def test_every_other_address_is_not_found(self):
        with patch.object(dashboard.Handler, "_display_get", side_effect=AssertionError("operator page for a viewer")):
            for path in OPERATOR_PAGES:
                status, headers, page = self.view(path)
                self.assertEqual((status, headers.get("Location")), (404, None), path)
                self.assertIn("Not found", page)
                self.assertNotIn(base.SENTINEL_ACCOUNT, page)
                self.assert_nothing_sensitive(page, path)

    def test_the_operator_keeps_the_operator_pages(self):
        page = self.view("/", email=OWNER)[2]
        self.assertIn("/history", page)
        self.assertNotIn("Onboarding overview", page)
        for path in ("/prod/tenants", "/prod/approvals"):  # the same address, the operator's own page
            status, _, page = self.view(path, email=OWNER)
            self.assertEqual(status, 200)
            self.assertNotIn("VIEW ONLY", page)

    def test_an_error_page_shows_no_detail(self):
        with patch.object(dashboard, "viewer_facts", side_effect=RuntimeError("planted-main.example")), patch("sys.stderr") as err:
            status, _, page = self.view("/")
        self.assertEqual(status, 503)
        self.assertIn("Not available right now", page)
        self.assert_nothing_sensitive(page, "error")
        self.assertNotIn("planted", "".join(str(call) for call in err.write.call_args_list))

    def test_a_viewer_can_neither_post_nor_clear_the_cache(self):
        with patch.object(dashboard, "clear_display_cache") as clear:
            self.view("/?refresh=1")
            for path in sorted(dashboard.POST_ROUTES) + ["/no/such/action"]:
                status, _, _ = self.view(path, method="POST", body=b"reference=CO-0001", Origin=PUBLIC, Referer=PUBLIC + "/")
                self.assertEqual(status, 403, path)
        clear.assert_not_called()


class MissingDataTests(ViewerServerCase):
    files = {key: value for key, value in viewer_files().items() if key != vs.VIEWER_DATA_FILE}

    def test_before_the_first_refresh_nothing_is_ready_or_zero(self):
        page = self.view("/")[2]
        self.assertIn("Done, last 30 days (—)", page)
        self.assertIn("time is not available", page)
        self.assertNotIn("Ready to onboard", page)
        self.assertEqual(self.view("/co/CO-0100")[0], 404)


def scenario_files(folder: Path):
    """A full synthetic picture: every list, with start dates, tenant matches and create records."""
    now = datetime.now(timezone.utc)
    day = lambda offset: (now.date() + timedelta(days=offset)).isoformat()  # noqa: E731
    #        CO        account            product                         stage                approval    start  tenant name / domain
    table = [("CO-9001", "Example One", CE, "Request Approved", "Approved", 1, "Example One - CE Only", "one.example", None),
             ("CO-9002", "Example Two", CE, "New", "Pending", 8, "Example Two - CE Only", "two.example", None),
             ("CO-9003", "Example Three", CE, "Request Approved", "Approved", 0, "Acme Existing", "existing.example", None),
             ("CO-9004", "Example Four", CE, "Account Scanning", "Approved", -4, "Example Four - CE Only", "four.example", None),
             ("CO-9005", "Example Five", CE, "Request Approved", "Approved", 20, "Example Five - CE Only", "five.example", None),
             ("CO-9006", "Example Six", CE, "Request Approved", "Approved", -1, "Example Six - CE Only", "six.example", None),
             ("CO-9007", "Example Seven", "Surface & Credential Exposure", "User Created", "Approved", -9, "Nobody", "seven.example", None)]
    queue, details, inputs = [], {}, {}
    for co, account, product, stage, approval, offset, name, domain, uuid in table:
        queue.append({**base.queue_row(co, product, NEW), "Account__r.Name": account, "Onboarding_Stage__c": stage,
                      "Onboarding_Approval_Status__c": approval})
        details[co] = {**base.detail(co, product, NEW), **SECRETS, "Account_UUID__c": uuid, "Account_Name__c": account,
                       "Onboarding_Comments__c": "planted comment " + day(offset) + " - " + day(offset + 365)}
        inputs[co] = {"product": product, "type": NEW, "region": "", "identity": {"names": [name], "domains": [domain]}}
    for number, (co, outcome) in enumerate((("CO-9004", "readback_verified"), ("CO-9006", "uncertain_submit"))):
        pcr.record(folder, create_record(co=co, outcome=outcome, tenant_name="Planted Tenant " + co, domains=["planted-main.example"],
                                         account_id=SECRETS["Account_UUID__c"][:24], account_uuid=SECRETS["Account_UUID__c"]),
                   now - timedelta(hours=3 + number))
    records = {path.name: json.loads(path.read_text(encoding="utf-8")) for path in pcr.list_records(folder)}
    data = {"queue_read_at": vv.stamp(now), "read_at": vv.stamp(now), "record_ids": {row["Name"]: RECORD_ID for row in queue}, "rows": [
        {"co": "CO-9010", "account": "Example Ten", "product": CE, "type": NEW, "completed_at": vv.stamp(now - timedelta(days=2)),
         "record_id": RECORD_ID},
        {"co": "CO-9011", "account": "Example Eleven", "product": "Surface", "type": "Renewal of Existing Product",
         "completed_at": vv.stamp(now - timedelta(days=9)), "record_id": RECORD_ID}]}
    logs = {"production-uuid-writes.jsonl": json.dumps({"co_reference": "CO-9004", "result": "written_verified"}) + "\n",
            "production-stage-writes.jsonl": json.dumps({"co_reference": "CO-9004", "to_stage": "Account Scanning",
                                                         "result": "written_verified"}) + "\n"}
    approvals = {f"PLANTEDREF-{co}": {
        "approval_ref": f"PLANTEDREF-{co}", "co_reference": co, "route": route, "scope": production_approval.scope_for(route),
        "source_revision": "2026-12-20T10:00:00.000+0000", "issued_by": "owner@example.com",
        "issued_at": vv.stamp(now - timedelta(hours=hours)), "expires_at": vv.stamp(now + timedelta(days=6)), **extra}
        for co, route, hours, extra in (
            ("CO-9001", production_approval.ALLOWED_ROUTE, 2, {}),
            ("CO-9010", production_approval.CASE3_ROUTE, 50, {"consumed_at": vv.stamp(now - timedelta(hours=49))}),
            ("CO-8000", production_approval.SURFACE_RENEWAL_ROUTE, 60, {"consumed_at": vv.stamp(now - timedelta(hours=59))}))}
    return {vs.PRODUCTION_APPROVALS_FILE: json.dumps(approvals).encode(),
            vs.QUEUE_FILE: json.dumps({"rows": queue}).encode(), vs.CO_DETAILS_FILE: json.dumps({"details": details}).encode(),
            vs.PRODUCTION_INPUTS_FILE: json.dumps({"inputs": inputs}).encode(), vs.VIEWER_DATA_FILE: json.dumps(data).encode(),
            vs.PRODUCTION_RECORDS_FILE: json.dumps({"records": records, "logs": logs}).encode()}


class ScenarioTests(ViewerServerCase):
    """The whole way: snapshot files, pushed clone, match, records, page."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.files = scenario_files(Path(folder.name))
        super().setUp()
        base.VmMatchFromPushedCloneTests.push_clone.__get__(self)("Acme Existing", "existing.example")
        (self.state / push.RECORDS_HIGH_WATER_NAME).write_text(json.dumps({"records": 2, "created_at": vv.stamp(
            datetime.now(timezone.utc))}), encoding="utf-8")
        dashboard.clear_display_cache()

    NAME = DOMAIN = ""

    def row(self, page, co):
        return re.sub(r"<[^>]+>", " ", page.split("href='/co/" + co + "'", 1)[1].split("</tr>", 1)[0])

    def test_every_status_from_published_data(self):
        started = time.monotonic()
        status, _, page = self.view("/")
        self.assertLess(time.monotonic() - started, dashboard.QUEUE_MATCH_WAIT_SECONDS)  # no CO keeps the page waiting
        self.assertEqual(status, 200)
        for co, text in {"CO-9001": "Ready to onboard", "CO-9002": "Waiting for Salesforce approval",
                         "CO-9003": "Needs attention: possible existing tenant", "CO-9004": "Tenant created and read back",
                         "CO-9005": "Approved; onboarding opens", "CO-9006": "Needs attention: creation not confirmed",
                         "CO-9007": "Not verified: no tenant in the production copy", "CO-9010": "No dashboard record",
                         "CO-9011": "Not tracked for renewals"}.items():
            self.assertIn(text, self.row(page, co), co)
        for heading in ("Next to onboard (4)", "In progress (3)", "Done, last 30 days (2)"):
            self.assertIn(heading, page)
        GateTests.assert_nothing_sensitive(self, page, "/")
        detail = self.view("/co/CO-9004")[2]
        for text in ("Written to Salesforce and re-read", "Moved to Account Scanning and re-read", "current stage"):
            self.assertIn(text, detail)
        GateTests.assert_nothing_sensitive(self, detail, "/co/CO-9004")
        for text in ("/prod/approvals?q=CO-9004'", "/prod/tenants?q=Example%20Four'"):
            self.assertIn(text, detail)
        self.assertEqual(self.view("/prod/tenants")[2].count("<td class='tm-tenant'>"), 0)
        for query in ("acme", "existing.example"):
            tenants = self.view("/prod/tenants?q=" + query)[2]
            for text in ("Tenants found (1)", "Acme Existing", "existing.example", "Prepaid annual subscription", " to 18 Oct 2027", "EU 2 tenants, data from ", "VIEW ONLY",
                         "US tenants could not be loaded"):
                self.assertIn(text, tenants)
            self.assertNotIn("data from not available", tenants)
            details = tenants.split("<details class='tm-more'>", 1)[1].split("</details>", 1)[0]
            for text in ("<code>68c9" + f"{2:020x}" + "</code>", "1 / 1 / 1", "weekly", ">ON<", "Enabled", "4 Oct 2026 14:00 UTC",
                         "1 h 00 m"):
                self.assertIn(text, details)
            for text in (f"{2:032x}", "saved query", "redash", "Redash", "Operator", "operatorCount"):  # the UUID stays out
                self.assertNotIn(text, tenants)
            GateTests.assert_nothing_sensitive(self, tenants, "/prod/tenants")
        approvals = self.view("/prod/approvals")[2]
        for text in ("Create approvals (3)", "href='/co/CO-9001'", "Example One", "owner@example.com", "Valid", "Used", "CO-8000",
                     "Surface renewal"):
            self.assertIn(text, approvals)
        self.assertNotIn("href='/co/CO-8000'", approvals)
        GateTests.assert_nothing_sensitive(self, approvals.replace("PLANTED", "planted"), "/prod/approvals")
        for path in ("/prod/tenants?q=acme", "/prod/approvals", "/prod/approvals?q=x"):
            self.assertNotRegex(self.view(path)[2], r"<form[^>]*method='post'")
        out = os.environ.get("VIEWER_PREVIEW_DIR")
        if out:
            for name, html in (("tenants", tenants), ("tenants-empty", self.view("/prod/tenants")[2]), ("approvals", approvals)):
                (Path(out) / (name + ".html")).write_text(html, encoding="utf-8")
        if out:
            for name, html in (("overview", page), ("co", detail), ("done", self.view("/co/CO-9010")[2])):
                (Path(out) / (name + ".html")).write_text(html, encoding="utf-8")


class CompletedWinsTests(ViewerServerCase):
    data = {"rows": [{**DataTests.ROW, "co": "CO-0001", "completed_at": vv.stamp(datetime.now(timezone.utc))}]}

    def test_a_co_in_both_reads_is_shown_once_as_done(self):
        page = self.view("/")[2]
        self.assertIn("Next to onboard (1)", page)
        self.assertEqual(page.count("href='/co/CO-0001'"), 1)


@unittest.skipIf(secure_store is None, "cryptography is not installed")
class LocalViewerTests(VmLocalAccountsCase):
    def cookie(self, name):
        document = self.store.load_accounts()
        document["accounts"][name]["must_change"] = False
        self.store.save_accounts(document)
        return _session_cookie(self.sign_in(name, TEMP)[1])

    def test_viewer_and_operator_get_different_pages_and_views_are_logged(self):
        viewer, operator = self.cookie(LOCAL_VIEWER), self.cookie(OPERATOR)
        self.assertIn("QUEUE-OK", self.get("/", operator)[2])
        page = self.get("/", viewer)[2]
        self.assertNotIn("QUEUE-OK", page)
        self.assertIn("Onboarding overview", page)
        entry = self.store.read_audit(1)[0]
        self.assertEqual((entry["kind"], entry["user"], entry["role"], entry["action"], entry["result"]),
                         ("page_view", LOCAL_VIEWER, "viewer", "/", "ok"))
        for path, status, logged in (("/history?q=typed-text", 404, ("(other page)", "not_found")),
                                     ("/prod/tenants?q=typed-text", 200, ("/prod/tenants", "ok")),
                                     ("/prod/approvals?q=typed-text", 200, ("/prod/approvals", "ok"))):
            self.assertEqual(self.get(path, viewer)[0], status)
            entry = self.store.read_audit(1)[0]
            self.assertEqual((entry["action"], entry["result"]), logged)
            self.assertNotIn("typed-text", json.dumps(entry))

    def test_the_password_page_has_the_viewer_frame_and_a_working_form(self):
        page = self.get(dashboard.ACCOUNT_PASSWORD_PATH, self.cookie(LOCAL_VIEWER))[2]
        self.assertIn("name='current'", page)
        self.assertIn("action='/logout'", page)
        for text in ("/history", "/search"):
            self.assertNotIn(text, page)
        self.assertIn("/history", self.get(dashboard.ACCOUNT_PASSWORD_PATH, self.cookie(OPERATOR))[2])

    def test_a_refused_action_is_logged_and_a_role_change_applies_at_once(self):
        from integration.onboarding import accounts
        viewer = self.cookie(LOCAL_VIEWER)
        self.assertEqual(self.form_post(dashboard.REMOTE_START_PATH, b"reference=CO-0001", viewer)[0], 403)
        self.assertEqual(self.store.read_audit(1)[0]["kind"], "action_refused")
        document = self.store.load_accounts()
        accounts.set_role(document, OPERATOR, "viewer")
        operator = _session_cookie(self.sign_in(OPERATOR, TEMP)[1])
        self.assertIn("QUEUE-OK", self.get("/", operator)[2])
        self.store.save_accounts(document)
        self.assertNotIn("QUEUE-OK", self.get("/", operator)[2])


if __name__ == "__main__":
    unittest.main()
