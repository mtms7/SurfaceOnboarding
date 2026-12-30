"""Owner request 2026-12-30 (CO-0920): the guarded LIVE production create of a Surface-only New CO, from the PC and from the VM button.

A Surface-only create is the Case 3 create with Leaked Credentials OFF: its own contract (``production_surface_contract``), an approval
bound to the tenant name, no email domain, only the Surface Account ID written to Salesforce, and a duplicate check that also works for
a CO with many domains. ``RouteCoverageTests`` pins the rule behind the report: a VM page of a CO always offers the button or says the
real reason there is none. Hermetic: fakes only; both lock constants are patched inside the tests, never changed.
"""

from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import re
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from integration.onboarding import case3_followup as fu
from integration.onboarding import post_onboard_audit as audit
from integration.onboarding import production_approval as approval
from integration.onboarding import production_case3_contract as c3
from integration.onboarding import production_case3_edit as edit
from integration.onboarding import production_case3_primary_user as primary
from integration.onboarding import production_case3_sheet as sheet
from integration.onboarding import production_case3_summary as summary
from integration.onboarding import production_contract as contract
from integration.onboarding import production_create_record as pcr
from integration.onboarding import production_create_ui as ui
from integration.onboarding import production_dry_run as pdr
from integration.onboarding import production_surface_contract as sc
from integration.onboarding import remote_start
from integration.onboarding import salesforce_case3_ids_writeback as ids_wb
from integration.onboarding import session_readiness as readiness
from integration.tests import test_case3_followup as c3_followup
from integration.tests import test_case3_live_create_ui as c3_ui
from integration.tests import test_production_co_page as co_page
from integration.tests import test_production_create_runner as live_tests
from integration.tests import test_production_dry_run as dry
from integration.tests.test_case3_dry_run_runner import EMAIL, MAIN, NAME, MAX_SCAN_LABEL, Recorder, make_case3_source
from integration.tests.test_case3_live_runner import SAMPLES
from integration.tests.test_production_create_live import contract_row
from tools import issue_production_approval as issuer
import tools.attended_ce_only_playwright as runner
import tools.serve_attended_open_onboardings_dashboard as dashboard

SURFACE = "case_1_new_surface_only"
CASE3 = "case_3_combined_baseline"
CO, REF, REV, NOW = dry.CO, dry.REF, dry.REV, dry.NOW
DAY = date(2026, 10, 16)
NEW = "New Product Onboarding"
LC_INTERVAL = "Leaked Credentials scanning interval"


def make_source(*, alternates=(), subdomains=(), **over):
    """A Surface-only source: the Case 3 test source's Surface part, without a Core Plus subscription."""
    base = make_case3_source(alternates=alternates, subdomains=subdomains).surface
    entitlement = dataclasses.replace(base.entitlement, core_plus_present=False)
    return dataclasses.replace(base, entitlement=entitlement, technical_advisor="Example Advisor", **over)


def many(count):
    return tuple(f"alt-{index:03d}.example" for index in range(count))


def plan_for(source):
    return runner._pdr_plan(runner.SURFACE_ENGINE, source, DAY)


def intended_for(source):
    return runner.surface_live_intended(source, plan_for(source), DAY)


def nested(flat):
    body = {}
    for key, value in flat.items():
        node = body
        parts = key.split(".")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
    return body


def surface_body(source, **changes):
    """The create body the page would send: Leaked Credentials off, nothing scheduled, no domain, no SpyCloud settings."""
    expected = sc.expected_surface_create_payload({**intended_for(source), "country_code": "CL"})
    flat = {}
    for key, want in expected.items():
        if isinstance(want, contract._Shape):
            if want.optional:
                continue
            want = (f"{want.name[len('iso_utc_on_'):]}T07:00:00.000Z" if want.name.startswith("iso_utc_on_") else SAMPLES[want.name])
        flat[key] = want
    flat.update({"leakedCredentialsScanningInterval": "NO_SCHEDULE", "leakedCredentialsScannedDomains": []})
    for key, value in changes.items():
        flat[key.replace("__", ".")] = value
    return json.dumps(nested(flat))


def surface_row(source, **over):
    """The stored row of the created tenant as the Surface-only contract expects it."""
    intended = intended_for(source)
    flat = {"accountName": intended["tenant_name"], "accountDomain": intended["primary_domain"],
            "scanningInterval": intended["scanning_interval"], "accountLicense.scanningFrequency": intended["scanning_interval"],
            "accountLicense.assetsNumber": 10000, "accountLicense.domainsNumber": 10000,
            "accountLicense.subDomainsNumber": intended["subdomains_number"], "accountLicense.notificationsAllowed": True,
            "accountLicense.multipleUsersAllowed": True, "userEmailDomains": [intended["email_domain"]]}
    for key, want in sc.expected_surface_readback_row(intended).items():
        if key.startswith(("accountLicense.", "leakedCredentials")) and not isinstance(want, contract._Shape):
            flat[key] = want
    flat["alternateDomains"] = list(intended["alternate_domains"])
    flat.update(over)
    row = contract_row(**flat)
    for logical in ("subDomainsReconEnabled", "webDictionaryBruteForceEnabled"):
        row[contract.ROW_FLAG_PATHS[logical][0]] = True
    return row


class SurfaceLivePage(live_tests.LivePage):
    def __init__(self, source, *, body=None, rows=None, **kw):
        super().__init__(body=body if body is not None else surface_body(source),
                         readbacks=rows if rows is not None else [live_tests.reply([surface_row(source)])], **kw)
        self.texts[MAX_SCAN_LABEL] = dry.Ctl(self, "text", MAX_SCAN_LABEL, value="24", enabled=True)
        self.selects[pdr.LC_INTERVAL_SELECT].value = "None"


class SurfaceHarness(live_tests.Harness):
    def __init__(self, test, *, source=None, bound_name=NAME, approval_route=SURFACE, **page_kw):
        self.source = source or make_source()
        search = Recorder(page_kw.pop("search", {}))
        for key, value in live_tests.CONTROL_SEARCH.items():
            search.setdefault(key, value)
        dry.Harness.__init__(self, test, search=search)
        self.page = SurfaceLivePage(self.source, search=search, **page_kw)
        self.approval_path.unlink()
        approval.issue(self.approval_path, REF, CO, approval_route, REV, "milton", frozenset({"milton"}), NOW - timedelta(hours=1),
                       tenant_name=bound_name if approval_route in approval.NAME_BOUND_ROUTES else None)
        self.edits, self.scans = [], []

    def load_source(self, _ref):
        self.loaded += 1
        return self.source

    def go(self, *, runner_flag=True, dry_flag=True, clone=live_tests.good_clone, source=None, clock=None, owner_go=True):
        self.mint()
        out = io.StringIO()

        def edit_step(*args, **kw):
            self.edits.append(kw)
            return "edit_verified"

        with mock.patch.object(readiness, "PRODUCTION_RUNNER_SUPPORTED", runner_flag), \
                mock.patch.object(readiness, "PRODUCTION_DRY_RUN_SUPPORTED", dry_flag), contextlib.redirect_stdout(out), \
                mock.patch.object(runner, "_pcr_case3_edit_step", edit_step):
            line = runner.run_production_create(
                CO, REV, owner_go=owner_go, route=SURFACE, environ=dict(dry.UNLOCK), now=NOW, records_parent=self.records,
                approval_path=self.approval_path, load_source=(lambda _r: source) if source else self.load_source,
                clone_facts=clone, open_page=self.open_page, fill_date=lambda *_a: True, date_kept=lambda *_a: True,
                run_day=DAY, ticket_parent=self.records, org_probe=dry.ORG_PROBE, clock=clock)
        self.stdout, self.line = out.getvalue(), line
        return json.loads(line)

    def consumed(self):
        return approval.record_for(self.approval_path, REF).get("consumed_at") is not None


class ContractTests(unittest.TestCase):
    def test_leaked_credentials_is_off_and_the_rest_is_the_case_3_contract(self):
        intended = intended_for(make_source())
        surface = sc.expected_surface_create_payload({**intended, "country_code": "CL"})
        case3 = c3.expected_case3_create_payload({**intended, "country_code": "CL", "leaked_domain": EMAIL})
        self.assertIs(surface["license.leakedCredentialsAllowed"], False)
        changed = {key for key in {*surface, *case3} if key not in surface or key not in case3
                   or (not isinstance(surface[key], contract._Shape) and surface[key] != case3[key])}
        self.assertTrue(all("eakedCredentials" in key for key in changed), changed)

    def test_every_inert_form_of_the_leaked_credentials_fields_is_accepted_and_no_active_one(self):
        source = make_source()
        expected = sc.expected_surface_create_payload({**intended_for(source), "country_code": "CL"})

        def problems(**changes):
            return contract.compare_payload(expected, json.loads(surface_body(source, **changes)))

        self.assertEqual(problems(), [])
        self.assertEqual(problems(leakedCredentialsScanningInterval=None, leakedCredentialsScannedDomains=None), [])
        self.assertEqual(problems(leakedCredentialsSettings__spyCloudSettings__enabled=False), [])
        self.assertEqual(problems(leakedCredentialsScanningInterval="WEEKLY"), ["leakedCredentialsScanningInterval"])
        self.assertEqual(problems(leakedCredentialsScannedDomains=[EMAIL]), ["leakedCredentialsScannedDomains"])
        self.assertEqual(problems(license__leakedCredentialsAllowed=True), ["license.leakedCredentialsAllowed"])

    def test_an_email_domain_is_refused_on_this_route(self):
        with self.assertRaises(ValueError):
            sc.surface_intended(ce_email_domains=EMAIL)
        with self.assertRaises(ValueError):
            sc.expected_surface_readback_row({**intended_for(make_source()), "leaked_domain": EMAIL})

    def test_a_plan_that_turns_leaked_credentials_on_is_refused(self):
        source = make_source()
        for change in (lambda p: p["checkboxes"].update(leakedCredentialsAllowed=True),
                       lambda p: p["selects"].update({LC_INTERVAL: "Weekly"}),
                       lambda p: p["texts"].update({"Leaked Credentials scanned domains (Comma Separated Values)": EMAIL})):
            plan = plan_for(source)
            change(plan)
            with self.assertRaises(ValueError):
                runner.surface_live_intended(source, plan, DAY)


class FormTests(unittest.TestCase):
    def mapped(self, source=None):
        return pdr.map_plan(plan_for(source or make_source()), runner.SELECT_NAMES, runner.EARLY_SELECTS)

    def test_the_off_controls_are_verified_and_never_typed(self):
        intended = self.mapped()
        self.assertEqual(intended.unset_selects, (pdr.LC_INTERVAL_SELECT,))
        self.assertIn("Leaked Credentials scanned domains (Comma Separated Values)", intended.blanks)
        self.assertNotIn(pdr.LC_INTERVAL_SELECT, [name for name, _option, _early in intended.selects])

    def test_a_half_filled_leaked_credentials_plan_is_refused(self):
        plan = plan_for(make_source())
        plan["selects"][LC_INTERVAL] = "Weekly"
        with self.assertRaises(pdr.MappingError):
            pdr.map_plan(plan, runner.SELECT_NAMES, runner.EARLY_SELECTS)

    def test_fifty_domains_are_typed_in_full(self):
        intended = self.mapped(make_source(alternates=many(49)))
        self.assertEqual(len(pdr.alternate_domains(dict(intended.texts)[pdr.ALTERNATE_DOMAINS_LABEL])), 49)

    def test_subdomains_are_still_refused(self):
        with self.assertRaises(pdr.MappingError) as raised:
            plan_for(make_source(subdomains=("app." + MAIN,)))
        self.assertEqual(str(raised.exception), "case3_subdomains_not_supported")


class RunnerTests(unittest.TestCase):
    def refused(self, h, reason, *, opened=0, **kw):
        out = h.go(**kw)
        self.assertEqual((out["outcome"], out["result"]), ("refused", reason), out)
        self.assertEqual((h.page.confirm_clicks, h.opened), (0, opened))
        self.assertFalse(h.consumed())

    def test_the_create_clicks_confirm_once_verifies_and_runs_the_operator_edit(self):
        h = SurfaceHarness(self)
        out = h.go()
        self.assertEqual((out["result"], out["outcome"]), ("created_verified", "readback_verified"), out)
        self.assertEqual(h.page.confirm_clicks, 1)
        self.assertTrue(h.consumed())
        record = [r for r in h.loaded_records() if r["outcome"] == "readback_verified"][0]
        self.assertEqual((record["route"], record["tenant_name"], record["domains"]), (SURFACE, NAME, [MAIN]))
        self.assertTrue(record["account_id"])
        self.assertEqual(len(h.edits), 1)
        for secret in (NAME, MAIN, live_tests.UUID):
            self.assertNotIn(secret, h.line + h.stdout)

    def test_a_leaked_credentials_control_that_is_already_set_refuses_before_confirm(self):
        def scheduled(page):
            page.selects[pdr.LC_INTERVAL_SELECT].value = "Weekly"

        def switched_on(page):
            page.boxes["leakedCredentialsAllowed"] = dry.Ctl(page, "checkbox", "leakedCredentialsAllowed", checked=True)
            page.sticky.add("leakedCredentialsAllowed")

        def with_domain(page):
            page.texts[pdr.LC_DOMAINS_LABEL].value = MAIN

        for change in (scheduled, switched_on, with_domain):
            with self.subTest(change=change.__name__):
                h = SurfaceHarness(self)
                change(h.page)
                out = h.go()
                self.assertEqual((out["outcome"], h.page.confirm_clicks, h.consumed()), ("refused", 0, False), out)

    def test_the_locks_and_the_owner_go_still_hold(self):
        for flags in ({"runner_flag": False}, {"dry_flag": False}):
            out = SurfaceHarness(self).go(**flags)
            self.assertTrue(out["result"].startswith("production_locked"), out)
        self.refused(SurfaceHarness(self), "owner_go_missing", opened=1, owner_go=False)  # as on Case 3: refused at the gate, never clicked

    def test_an_approval_of_another_route_or_name_refuses_before_any_browser(self):
        self.refused(SurfaceHarness(self, approval_route=CASE3), "approval_route_mismatch")
        self.refused(SurfaceHarness(self, bound_name="Another Tenant Name"), "approval_tenant_name_drift")

    def test_an_id_already_on_the_co_or_an_unconfirmed_long_name_refuses(self):
        self.refused(SurfaceHarness(self), "salesforce_prior_uuid_present", source=make_source(salesforce_id_present=True))
        self.refused(SurfaceHarness(self), "tenant_name_not_confirmed", source=make_source(tenant_name_unconfirmed=True))

    def test_a_body_with_leaked_credentials_on_is_never_verified(self):
        h = SurfaceHarness(self, body=surface_body(make_source(), license__leakedCredentialsAllowed=True))
        out = h.go()
        self.assertEqual((out["outcome"], h.page.confirm_clicks), ("created_unverified", 1), out)
        record = [r for r in h.loaded_records() if r["outcome"] == "created_unverified"][0]
        self.assertIn("license.leakedCredentialsAllowed", record["payload_mismatches"])

    def test_a_duplicate_on_the_name_the_main_or_an_alternate_domain_refuses(self):
        source = make_source(alternates=many(2))
        for value in (NAME, MAIN, many(2)[1]):
            with self.subTest(value=value):
                match = live_tests.reply([{"name": NAME, "domain": value, "alternates": [value], "emails": [], "deleted": False}])
                h = SurfaceHarness(self, source=source, search={value: match})
                self.assertEqual(h.go()["outcome"], "refused")
                self.assertEqual(h.page.confirm_clicks, 0)
                self.assertFalse(h.consumed())


class ReviewFindingTests(unittest.TestCase):
    """The independent review of 2026-12-30: what the duplicate check, the readback and the stage move had missed."""

    NAME_CE = NAME + " - CE Only"

    def clone(self, *tenants):
        rows = [{"id": "c", "account_name": "Control Tenant", "account_domain": "control.example", "alternate_domains": [],
                 "enabled": True, "is_deleted": False, "license": {"type": "Prepaid Annual Subscription"}}]
        rows += [{**rows[0], "id": str(index), **tenant} for index, tenant in enumerate(tenants)]
        return {"captured_at": NOW.strftime(runner.PDR_STAMP), "tenants": rows}

    def facts(self, payload, source, route=SURFACE):
        from integration.onboarding import leonardo_inventory as inventory

        with mock.patch.object(inventory, "load_latest", return_value=payload):
            return runner._pdr_clone_facts(source, NOW, route)

    def test_the_runner_checks_every_alternate_domain_against_the_clone(self):
        source = make_source(alternates=many(49))
        self.assertFalse(self.facts(self.clone(), source)["duplicate_found"])
        for tenant in ({"account_name": "Other", "account_domain": many(49)[30]},
                       {"account_name": "Other", "account_domain": "other.example", "alternate_domains": [many(49)[48]]}):
            self.assertTrue(self.facts(self.clone(tenant), source)["duplicate_found"], tenant)

    def test_a_live_ce_only_tenant_of_the_customer_stops_the_create_in_the_clone_and_live(self):
        tenant = {"account_name": self.NAME_CE.upper(), "account_domain": "mail.example"}
        self.assertTrue(self.facts(self.clone(tenant), make_source())["duplicate_found"])
        self.assertFalse(self.facts(self.clone({**tenant, "enabled": False}), make_source())["duplicate_found"])
        row = {"name": self.NAME_CE, "domain": "mail.example", "alternates": [], "emails": [], "deleted": False, "enabled": True,
               "license_type": "Prepaid Annual Subscription"}
        for alternates in (0, 20):  # one pass, and the two passes of a CO with many domains
            h = SurfaceHarness(self, source=make_source(alternates=many(alternates)), search={NAME: live_tests.reply([row])})
            out = h.go()
            self.assertEqual((out["outcome"], out["result"], h.page.confirm_clicks, h.consumed()),
                             ("refused", "duplicate_in_production", 0, False), out)

    def test_a_retired_ce_only_tenant_does_not_stop_it(self):
        row = {"name": self.NAME_CE, "domain": "mail.example", "alternates": [], "emails": [], "deleted": True}
        self.assertEqual(SurfaceHarness(self, search={NAME: live_tests.reply([row])}).go()["outcome"], "readback_verified")

    def test_the_page_says_so_before_any_click(self):
        from integration.onboarding import production_match as match

        plan = {"primary_domain": MAIN, "alternate_domains": (), "license_type": "x", "license_end": DAY}
        source = {"tenant_names": (NAME,), "domains": (MAIN,), "ce_only_names": runner.ce_only_sibling_names(make_source())}
        tenant = {"account_name": self.NAME_CE, "account_domain": "mail.example"}
        self.assertEqual(match.production_match(source, plan, self.clone(tenant))["status"], "exists_other")
        self.assertEqual(match.production_match(source, plan, self.clone({**tenant, "enabled": False}))["status"], "not_in_production")
        source.pop("ce_only_names")  # every other route
        self.assertEqual(match.production_match(source, plan, self.clone(tenant))["status"], "not_in_production")

    def test_a_tenant_stored_without_an_alternate_domain_is_not_verified(self):
        source = make_source(alternates=many(49))
        wanted = list(many(49))
        for stored, outcome in ((wanted, "readback_verified"), (wanted[::-1], "readback_verified"), (wanted[:-1], "created_unverified"),
                                ([], "created_unverified"), (None, "created_unverified"),
                                (wanted[:-1] + ["wrong.example"], "created_unverified")):
            with self.subTest(stored=len(stored or [])):
                h = SurfaceHarness(self, source=source, rows=[live_tests.reply([surface_row(source, alternateDomains=stored)])])
                out = h.go()
                self.assertEqual((out["outcome"], h.page.confirm_clicks), (outcome, 1), out)


class ManyDomainsTests(unittest.TestCase):
    """CO-0920 lists 50 domains: about 5 minutes of live searches against the 3-minute bound before the form."""

    class Clock:
        """Every live search takes six seconds."""

        def __init__(self, search):
            self.search = search

        def __call__(self):
            return NOW + timedelta(seconds=6 * len(self.search.asked))

    def run_with(self, alternates, **page_kw):
        h = SurfaceHarness(self, source=make_source(alternates=many(alternates)), **page_kw)
        out = h.go(clock=self.Clock(h.page.search))
        return h, out

    def test_a_co_with_fifty_domains_is_created_and_every_domain_was_searched(self):
        h, out = self.run_with(49)
        self.assertEqual(out["outcome"], "readback_verified", out)
        self.assertEqual(h.page.confirm_clicks, 1)
        for value in (NAME, MAIN, *many(49)):
            self.assertIn(value, h.page.search.asked)
        self.assertIn("Checking 50 domains", h.stdout)

    def test_the_name_and_the_main_domain_are_searched_last(self):
        h, _out = self.run_with(49)
        last_alternate = max(i for i, value in enumerate(h.page.search.asked) if value in many(49))
        for value in (NAME, MAIN):
            self.assertGreater(max(i for i, asked in enumerate(h.page.search.asked) if asked == value), last_alternate)

    def test_a_duplicate_among_the_first_searched_domains_still_refuses(self):
        value = many(49)[30]
        match = live_tests.reply([{"name": "Other", "domain": value, "alternates": [], "emails": [], "deleted": False}])
        h, out = self.run_with(49, search={value: match})
        self.assertEqual((out["outcome"], h.page.confirm_clicks, h.consumed()), ("refused", 0, False), out)

    def test_a_first_pass_that_is_too_old_at_confirm_refuses(self):
        with mock.patch.object(runner, "PCR_WIDE_MAX_AGE", timedelta(minutes=4)):
            h, out = self.run_with(49)
        self.assertEqual((out["outcome"], out["result"], h.page.confirm_clicks), ("refused", "duplicate_check_stale", 0), out)

    def test_more_domains_than_one_check_can_search_refuse_before_any_browser(self):
        with mock.patch.object(runner, "PCR_MAX_LIVE_DOMAINS", 20):
            h, out = self.run_with(49)
        self.assertEqual((out["result"], h.opened), ("duplicate_check_too_many_domains", 0), out)
        self.assertIn("duplicate_check_too_many_domains", ui.GATE_TEXT)

    def test_a_co_with_few_domains_keeps_the_one_pass(self):
        h, out = self.run_with(3)
        self.assertEqual(out["outcome"], "readback_verified", out)
        self.assertEqual(h.page.search.asked.count(MAIN), 1)
        self.assertNotIn("Checking", h.stdout)


class PageGateTests(c3_ui.Base):
    """The create gate of the PC page, on the Case 3 test bench with a Surface-only CO."""

    def setUp(self):
        super().setUp()
        self.unlocked()
        self.approvals.unlink()
        approval.issue(self.approvals, c3_ui.REF, c3_ui.CO, SURFACE, c3_ui.REV, c3_ui.OWNER, frozenset({c3_ui.OWNER}),
                       c3_ui.NOW - timedelta(hours=1), tenant_name=c3_ui.NAME)

    def inputs(self, **over):
        over.setdefault("row", c3_ui.row(Onboarding_Product__c="Surface", Onboarding_Approval_Status__c="Approved"))
        return super().inputs(**over)

    def test_a_co_the_gates_refuse_anyway_leaves_no_approval_behind(self):
        # Review 2026-12-30: the one-click flow recorded the approval first, so a refused duplicate blocked every other CO for 7 days.
        self.approvals.unlink()
        issued = []

        def click(**over):
            inputs = self.inputs(**over)
            values, code = ui.remote_start_values(inputs)
            self.assertEqual((code, values["issue_approval"]), ("", "1"))
            return ui.handle_create_post(values, inputs, lambda *_a, **_k: self.fail("launched"),
                                         lambda ref, *_a, **_k: issued.append(ref))
        self.assertEqual(click(match=co_page.DUPLICATE), "duplicate_in_production")
        self.assertEqual(click(sf_ready=False), "salesforce_session_not_ready")
        with mock.patch.object(ui, "load_co_records", side_effect=ValueError()):
            self.assertEqual(click(), "records_unreadable")
        self.assertEqual(issued, [])
        self.assertEqual(click(), "approval_not_issued")  # a clean CO does ask for its approval (this fake one records nothing)
        self.assertEqual(issued, [c3_ui.CO])

    def test_the_gate_opens_and_the_button_launches_the_surface_only_route(self):
        reason, ctx = ui.gate(self.inputs())
        self.assertEqual((reason, ctx["route"], ctx["tenant_name"]), (None, SURFACE, c3_ui.NAME))
        html = ui.create_card_html(self.inputs())
        self.assertIn("Onboard in production", html)
        self.assertIn("Surface-only New", html)
        self.assertNotIn("early_activation", html)  # that exception is an owner decision per route
        nonce = re.search(r"name='nonce' value='([^']+)'", html).group(1)
        launched = []
        launch = lambda ref, rev, env, route=None: launched.append((ref, rev, route)) or mock.Mock(poll=lambda: None)  # noqa: E731
        self.assertEqual(ui.handle_create_post({"reference": c3_ui.CO, "nonce": nonce}, self.inputs(), launch), "launched")
        self.assertEqual(launched, [(c3_ui.CO, c3_ui.REV, SURFACE)])

    def test_a_surface_id_a_missing_name_or_another_name_closes_it(self):
        with_id = c3_ui.row(Onboarding_Product__c="Surface", Surface_Account_ID__c=c3_ui.ACCOUNT_ID)
        self.assertEqual(ui.gate(self.inputs(row=with_id))[0], "surface_account_id_present")
        self.assertEqual(ui.gate(self.inputs(case3_tenant_name=None))[0], "tenant_name_not_confirmed")
        self.assertEqual(ui.gate(self.inputs(case3_tenant_name="Other Name"))[0], "approval_tenant_name_drift")

    def test_the_vm_click_starts_the_same_create_on_the_pc_and_records_the_approval(self):
        self.approvals.unlink()  # first click on this CO: Approved in Salesforce, no local approval yet
        inputs = self.inputs()
        values, code = ui.remote_start_values(inputs)
        self.assertEqual(code, "")

        def issue(*_args, **_kw):
            approval.issue(self.approvals, c3_ui.REF, c3_ui.CO, SURFACE, c3_ui.REV, c3_ui.OWNER, frozenset({c3_ui.OWNER}),
                           c3_ui.NOW - timedelta(minutes=1), tenant_name=c3_ui.NAME)
            return True

        launched = []
        launch = lambda ref, rev, env, route=None: launched.append((ref, route)) or mock.Mock(poll=lambda: None)  # noqa: E731
        self.assertEqual(ui.handle_create_post(values, inputs, launch, issue), "launched")
        self.assertEqual(launched, [(c3_ui.CO, SURFACE)])

    def test_a_tick_of_the_early_box_is_refused(self):
        values = {"reference": c3_ui.CO, "nonce": "x", "early_activation": "1"}
        self.assertEqual(ui.handle_create_post(values, self.inputs(), mock.Mock()), "early_activation_not_allowed")

    def test_after_the_create_the_page_speaks_of_the_surface_account_id_only(self):
        self.record(outcome="readback_verified", route=SURFACE, account_id=c3_ui.ACCOUNT_ID, account_uuid=c3_ui.UUID,
                    tenant_name=c3_ui.NAME)
        html = ui.create_card_html(self.inputs())
        self.assertIn("Surface Account ID", html)
        self.assertNotIn("UUID", html)
        self.assertEqual(ui.onboarded_summary(self.dir, c3_ui.CO)["label"], ui.SURFACE_ID_NOT_WRITTEN)
        self.assertEqual(ui.scan_check_problem(self.dir, c3_ui.CO), "case3_scan_manual")


class FollowupTests(c3_followup.Base):
    """After a verified create: the Surface Account ID only, then the stage. The Account UUID stays empty (owner 2026-10-01)."""

    ROW = {**c3_followup.ROW, "Onboarding_Product__c": "Surface"}
    VERIFIED = {**c3_followup.VERIFIED, "route": SURFACE}

    def setUp(self):
        super().setUp()
        self.org = c3_followup.FakeOrg(self.ROW)

    def test_the_automatic_followup_writes_one_id_and_moves_the_stage(self):
        result = fu.after_verified_create(self.inputs(), [self.VERIFIED], self.org.read, self.org.run, "surface-onboarding")
        self.assertEqual(self.org.row["Surface_Account_ID__c"], c3_followup.ACCOUNT_ID)
        self.assertIsNone(self.org.row["Account_UUID__c"])
        self.assertEqual(self.org.row["Onboarding_Stage__c"], "Account Scanning")
        self.assertEqual(len(self.org.calls), 2, result)
        self.assertNotIn("Account_UUID__c", " ".join(self.org.values()))

    def test_the_review_names_one_field(self):
        code, view = self.review(verified=(self.VERIFIED,))
        self.assertEqual((code, view["fields"]), ("ready", ["Surface_Account_ID__c"]))

    def test_a_co_that_left_its_route_is_never_written(self):
        moved = {**self.ROW, "Onboarding_Product__c": "Surface & Credential Exposure"}
        self.assertEqual(self.review(row=moved, verified=(self.VERIFIED,))[0], "route_not_surface_new")
        self.assertIn("route_not_surface_new", ui.GATE_TEXT)
        self.assertEqual(self.org.calls, [])

    def test_the_stage_moves_only_on_the_route_the_tenant_was_created_on(self):
        moved = {**self.ROW, "Onboarding_Product__c": "Surface & Credential Exposure"}
        self.assertEqual(fu.stage_plan(moved, SURFACE).reason, "route_not_surface_new")
        self.assertEqual(fu.stage_plan(self.ROW, CASE3).reason, "route_not_case3_new")
        real = self.org.read

        def read():  # the product changes right after the Surface Account ID was written
            row = real()
            return {**row, "Onboarding_Product__c": "Surface & Credential Exposure"} if self.org.calls and self.wrote.append(1) is None \
                and len(self.wrote) > 1 else row
        self.wrote = []
        result = fu.after_verified_create(self.inputs(), [self.VERIFIED], read, self.org.run, "surface-onboarding")
        self.assertEqual(result, {"ids": "written_verified", "stage": "route_not_surface_new"})
        self.assertEqual((len(self.org.calls), self.org.row["Onboarding_Stage__c"]), (1, "Request Approved"))

    def test_the_later_steps_accept_the_route(self):
        self.assertEqual(edit.ROUTE_SCAN_HOURS[SURFACE], 90)
        self.assertEqual(audit.CHECKS[audit.ROUTES[SURFACE]], ("surface_scan", "operator", "max_scan", "primary_user"))
        row = {"Id": "x", "Onboarding_Product__c": "Surface", "Onboarding_Type__c": NEW, "Main_Domain__c": "customer.example",
               "Primary_User__c": "003", "Primary_User__r": {"FirstName": "Ana", "LastName": "Perez", "Email": "ana@customer.example"}}
        self.assertEqual(primary.plan(row)[1], "")
        self.assertEqual(primary.plan({**row, "Onboarding_Type__c": "Renewal of Existing Product"})[1], "route_not_case3_new")
        self.assertEqual(ids_wb.ROUTE_FIELDS[SURFACE], (ids_wb.ID_FIELD,))


class ApprovalToolTests(unittest.TestCase):
    ROW = {"Name": "CO-0920", "Onboarding_Product__c": "Surface", "Onboarding_Type__c": NEW, "Onboarding_Approval_Status__c": "Approved",
           "Main_Domain__c": "customer.example", "Email_Domains__c": None, "Account_UUID__c": None, "Surface_Account_ID__c": None,
           "LastModifiedDate": REV}

    def test_a_surface_only_co_is_eligible_without_an_email_domain(self):
        self.assertIsNone(issuer.eligibility_problem(self.ROW, "CO-0920"))
        self.assertEqual(issuer.route_for_row(self.ROW), SURFACE)
        self.assertTrue(issuer.default_approval_ref("CO-0920", NOW, SURFACE).startswith("PROD-SN-0920-"))

    def test_a_missing_main_domain_or_a_present_id_is_refused(self):
        for change, reason in (({"Main_Domain__c": None}, "main_domain_missing"), ({"Account_UUID__c": "a" * 32}, "account_uuid_present"),
                               ({"Surface_Account_ID__c": "a" * 24}, "surface_account_id_present")):
            self.assertEqual(issuer.eligibility_problem({**self.ROW, **change}, "CO-0920"), reason)


class ValuesCardTests(unittest.TestCase):
    def plan(self):
        return {**plan_for(make_source(alternates=many(2))), "technical_advisor": "Example Advisor", "tenant_full_name": NAME}

    def test_the_values_say_leaked_credentials_off_and_name_no_ce_domain(self):
        rows = {item["label"]: item["value"] for item in sheet.rows(self.plan())}
        self.assertEqual(rows["Leaked Credentials"], "Off")
        self.assertNotIn(LC_INTERVAL, rows)
        self.assertNotIn("SpyCloud", rows)
        built = summary.build(self.plan())
        self.assertNotIn("Credential Exposure email domain", dict(built["salesforce"]))
        self.assertTrue(dict(built["tenant"])["Leaked Credentials"].startswith("Off"))
        steps = " ".join(sheet.after_steps(NAME, "CO-0920", exposure=False))
        self.assertIn("Leave Account_UUID__c empty", steps)

    def test_a_half_filled_plan_shows_no_values(self):
        plan = self.plan()
        plan["selects"][LC_INTERVAL] = "Weekly"
        with self.assertRaises(ValueError):
            sheet.rows(plan)


OWNER = "owner@example.test"
APPROVED = "Approved"
# Every Product and Type pair seen on the open onboardings (docs/38, docs/64) and whether the dashboard can start it in production.
PAIRS = {
    ("Credential Exposure", NEW): True,
    ("Surface", NEW): True,
    ("Surface & Credential Exposure", NEW): True,
    ("Surface", "Renewal of Existing Product"): True,
    ("Credential Exposure", "Renewal of Existing Product"): False,
    ("Surface & Credential Exposure", "Renewal of Existing Product"): False,
    ("Surface & Credential Exposure", "Renewal of Surface + New Credential Exposure Module"): False,
    ("Surface & Credential Exposure", "Renewal of Credential Exposure Module + New Surface Product"): False,
    (None, None): False,
}


class RouteCoverageTests(co_page.PageBase):
    """Owner report 2026-12-30 (CO-0920): the VM page of an approved CO showed only "Runs on your PC", and the PC refused it too.

    The rule: with the VM button switched on, the owner sees the button or the exact reason, for every Product and Type."""

    def row(self, product="Surface", kind=NEW, **over):
        return {**co_page.ROW, "Onboarding_Product__c": product, "Onboarding_Type__c": kind, "Main_Domain__c": "ati.example",
                "Alternate_Domains__c": None, "Surface_Account_ID__c": None, "LastModifiedDate": REV, **over}

    def vm_page(self, row, *, enabled=True, owner=True, **page):
        token = dashboard._current_operator.set(OWNER if owner else "someone@example.test")
        try:
            with mock.patch.object(dashboard, "vm_remote_start_enabled", return_value=enabled), \
                    mock.patch.dict("os.environ", {remote_start.OWNER_ENV: OWNER}):
                return self.main(self.page(row=row, vm=True, **page))
        finally:
            dashboard._current_operator.reset(token)

    def test_every_pair_shows_the_button_or_its_own_reason_and_never_the_generic_pc_card(self):
        for (product, kind), supported in PAIRS.items():
            with self.subTest(product=product, kind=kind):
                main = self.vm_page(self.row(product, kind))
                self.assertNotIn("Runs on your PC", main)
                self.assertNotIn("Open this CO on my PC", main)
                if supported:
                    self.assertIn("action='" + dashboard.REMOTE_START_PATH + "'", main)
                    self.assertIn(">Onboard in production</button>", main)
                else:
                    self.assertNotIn("<form", main)
                    self.assertIn("<code>route_not_supported</code>", main)

    def test_the_button_the_pc_gate_the_approval_tool_and_the_runner_agree_on_the_routes(self):
        creates = set()
        for (product, kind), supported in PAIRS.items():
            row = {"Onboarding_Product__c": product, "Onboarding_Type__c": kind}
            route = ui._row_route(row)
            self.assertEqual(route is not None, supported, (product, kind))
            self.assertEqual(issuer.route_for_row(row), route)
            if route is not None:
                self.assertIsNotNone(approval.scope_for(route), route)
                self.assertIn(approval.scope_for(route), dashboard._APPROVAL_SCOPE_LABELS | {approval.SURFACE_RENEWAL_SCOPE: ""})
                creates.add(route)
        self.assertEqual(creates, {*runner.PRODUCTION_CREATE_ROUTES, approval.SURFACE_RENEWAL_ROUTE})

    def test_the_dashboard_starts_every_route_the_page_offers(self):
        started = []
        with mock.patch.object(dashboard, "local_browser_launch_allowed", return_value=True), \
                mock.patch.object(dashboard, "runner_log_dir", return_value=None), \
                mock.patch.object(dashboard.subprocess, "Popen", side_effect=lambda argv, **_kw: started.append(argv) or mock.Mock()):
            for route in (None, *(r for r in runner.PRODUCTION_CREATE_ROUTES if r != runner.CE_ENGINE), approval.SURFACE_RENEWAL_ROUTE):
                self.assertIsNotNone(dashboard._launch_production_create("CO-0920", REV, {}, route=route), route)
            self.assertIsNone(dashboard._launch_production_create("CO-0920", REV, {}, route="case_6_renew_both"))
        self.assertEqual(started[1][-2:], ["--route", CASE3])
        self.assertEqual(started[2][-2:], ["--route", SURFACE])

    def test_every_reason_has_its_own_words(self):
        cases = {"not_approved": {"Onboarding_Approval_Status__c": "Pending"}, "ids_present": {"Surface_Account_ID__c": "a" * 24},
                 "subdomains_not_supported": {"Alternate_Domains__c": "app.ati.com", "Main_Domain__c": "ati.com"},
                 "domains_invalid": {"Main_Domain__c": None}}
        for code, change in cases.items():
            with self.subTest(code=code):
                main = self.vm_page(self.row(**change))
                self.assertIn("<code>" + code + "</code>", main)
                self.assertIn(dashboard.REMOTE_START_REFUSAL_TEXT[code].split(".")[0], main)
                self.assertNotIn("<form", main)
        self.assertIn("<code>not_the_owner</code>", self.vm_page(self.row(), owner=False))

    def test_with_the_switch_off_the_pc_link_stays_only_for_a_co_the_pc_can_start(self):
        self.assertIn("Open this CO on my PC", self.vm_page(self.row(), enabled=False))
        main = self.vm_page(self.row("Credential Exposure", "Renewal of Existing Product"), enabled=False)
        self.assertNotIn("Open this CO on my PC", main)
        self.assertIn("<code>route_not_supported</code>", main)

    def test_every_refusal_code_of_the_check_has_words(self):
        import inspect
        codes = set(re.findall(r'return "([a-z_]+)"', inspect.getsource(dashboard.remote_start_problem)
                               + inspect.getsource(dashboard._remote_start_snapshot_problem)))
        codes |= set(dashboard._ELIGIBILITY_REASONS.values())
        self.assertGreater(len(codes), 14)
        self.assertEqual(codes - set(dashboard.REMOTE_START_REFUSAL_TEXT), set())

    def refused(self, code, main):
        self.assertIn("<code>" + code + "</code>", main)
        self.assertIn(dashboard.escape(dashboard.REMOTE_START_REFUSAL_TEXT[code].split(".")[0]), main)
        self.assertNotIn("<form", main)

    def test_the_vm_never_offers_a_button_the_pc_would_refuse_for_the_row(self):
        # Review 2026-12-30: the PC refuses these after the click, and the VM never shows that refusal.
        ce, both = "Credential Exposure", "Surface & Credential Exposure"
        cases = (("email_domain_invalid", self.row(ce, Email_Domains__c=None)),
                 ("email_domain_not_single", self.row(both, Email_Domains__c="@a.example, @b.example")),
                 ("main_domain_missing", self.row("Surface", "Renewal of Existing Product", Main_Domain__c=None)),
                 ("networks_not_supported", self.row(Alternate_Domains__c="198.51.100.0/24")),
                 ("co_unavailable", self.row(LastModifiedDate=None)))
        for code, row in cases:
            with self.subTest(code=code):
                self.refused(code, self.vm_page(row))

    def test_a_known_duplicate_an_earlier_attempt_or_another_region_is_said_before_the_click(self):
        with mock.patch.object(dashboard, "_match_of", return_value=co_page.DUPLICATE):
            self.refused("duplicate_in_production", self.vm_page(self.row()))
            self.assertIn("action='" + dashboard.REMOTE_START_PATH, self.vm_page(self.row("Surface", "Renewal of Existing Product")))
        started = [{"outcome": "attempt_started", "co_reference": co_page.REF, "approval_ref": "A", "salesforce_revision": REV}]
        with mock.patch.object(ui, "load_co_records", return_value=started):
            self.refused("prior_attempt_needs_review", self.vm_page(self.row()))
        for region in ("US", "IL"):
            with mock.patch.object(runner, "_snapshot_region", return_value=region):
                self.refused("region_not_supported", self.vm_page(self.row()))
        with mock.patch.object(runner, "_snapshot_region", return_value=runner.VM_REGION_UNKNOWN):  # unknown here: the PC decides
            self.assertIn("action='" + dashboard.REMOTE_START_PATH, self.vm_page(self.row()))

    def test_a_licence_that_starts_later_says_when_it_opens(self):
        main = self.vm_page(self.row(), starts={co_page.REF: "2027-01-20"})
        self.refused("too_early", main)
        self.assertIn("Licence start: 2027-01-20. Opens on 2027-01-18.", main)

    def test_the_approval_copy_decides_only_on_a_definite_no(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "approvals.json"
            now = co_page.base.NOW  # the page's own clock on this test bench

            def issued(co, days):
                path.unlink(missing_ok=True)
                approval.issue(path, "PROD-SURFACE-1", co, SURFACE, REV, "owner", frozenset({"owner"}), now - timedelta(days=days),
                               tenant_name="Example")
            with mock.patch.object(dashboard, "approvals_read_path", return_value=path):
                issued(co_page.REF, 8)
                self.refused("approval_expired", self.vm_page(self.row()))
                issued(co_page.REF, 0)
                self.assertIn("action='" + dashboard.REMOTE_START_PATH, self.vm_page(self.row()))
                issued("CO-0555", 0)  # this copy can be an hour old: a note beside the button, not a refusal
                main = self.vm_page(self.row())
                self.assertIn("action='" + dashboard.REMOTE_START_PATH, main)
                self.assertIn("CO-0555 has an open production approval", main)
                path.write_text("{broken", encoding="utf-8")
                self.assertIn("action='" + dashboard.REMOTE_START_PATH, self.vm_page(self.row()))

    def test_a_surface_renewal_never_reads_onboard_it_by_hand_beside_its_button(self):
        main = self.vm_page(self.row("Surface", "Renewal of Existing Product"))
        self.assertIn("action='" + dashboard.REMOTE_START_PATH, main)
        self.assertNotIn("No automated route", main)
        self.assertIn("Surface renewal: the run extends the licence of the existing tenant", main)

    def test_a_long_account_name_says_what_to_confirm_first(self):
        main = self.vm_page(self.row(Account_Name__c="Example Company With A Really Long Legal Name Incorporated"))
        self.assertIn("confirm the short tenant name on the PC dashboard first", main)


if __name__ == "__main__":
    unittest.main()
