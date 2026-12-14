"""Owner decision 2026-12-14 (CO-0895, Seguros Monterrey, term start 2027-01-01): the CSM early-activation exception, until now
CE-only (2026-10-29, CO-0801), is also allowed for a Case 3 CO (Surface & Credential Exposure, New). The owner ticks the same box
next to "Onboard in production"; it is recorded on the one-CO Case 3 approval (still bound to the confirmed tenant name) and the
runner reads it from that file only. For Case 3 it ONLY opens the timing gate (``csm_request_recorded``): the Case 3 source read is
unchanged (Active Surface and Core Plus terms, no Pending stand-in) and the licence starts on the run day as every Case 3 create.
The Surface renewal never takes it. Hermetic: temporary folders and fakes only.
"""

from __future__ import annotations

import dataclasses
import json
import re
import unittest
from datetime import date, timedelta
from types import SimpleNamespace

from integration.onboarding import production_approval as approval
from integration.onboarding import production_create_ui as ui
from integration.tests import test_case3_live_create_ui as page
from integration.tests import test_case3_live_runner as live
from integration.tests.test_case3_dry_run_runner import make_case3_source
import tools.attended_ce_only_playwright as runner

CASE3 = approval.CASE3_ROUTE
BOX = "name='early_activation' value='1'"
FUTURE_START = date(2026, 11, 6)  # the runner tests run on 2026-10-16: the Start-minus-2-days window opens 2026-11-04


class ApprovalTests(page.Base):
    def records(self):
        return json.loads(self.approvals.read_text(encoding="utf-8"))

    def test_a_case_3_approval_records_the_flag_and_keeps_the_tenant_name(self):
        record = approval.issue(self.approvals, page.REF + "-EA", page.CO, CASE3, page.REV, page.OWNER, frozenset({page.OWNER}),
                                page.NOW, tenant_name=page.NAME, early_activation=True)
        self.assertEqual((record["early_activation"], record["tenant_name"]), (True, page.NAME))
        stored = self.records()
        self.assertIn("superseded_at", stored[page.REF])  # the live approval of the same revision without the flag
        self.assertNotIn("early_activation", stored[page.REF])
        self.assertIsNone(approval.check(self.approvals, page.REF + "-EA", page.CO, CASE3, page.REV, page.NOW))

    def test_only_true(self):
        for value in ("1", 1, None):
            with self.assertRaisesRegex(approval.ApprovalRefused, "early_activation_not_allowed"):
                approval.issue(self.approvals, page.REF + "-Y", page.CO, CASE3, page.REV, page.OWNER, frozenset({page.OWNER}),
                               page.NOW, tenant_name=page.NAME, early_activation=value)

    def test_the_surface_renewal_never_takes_it(self):
        self.assertNotIn(approval.SURFACE_RENEWAL_ROUTE, approval.EARLY_ACTIVATION_ROUTES)
        stored = self.records()
        stored[page.REF].update(route=approval.SURFACE_RENEWAL_ROUTE, scope=approval.SURFACE_RENEWAL_SCOPE, early_activation=True)
        stored[page.REF].pop("tenant_name")
        self.approvals.write_text(json.dumps(stored), encoding="utf-8")
        self.assertEqual(approval.check(self.approvals, page.REF, page.CO, approval.SURFACE_RENEWAL_ROUTE, page.REV, page.NOW),
                         "approval_unreadable")


class PageTests(page.Base):
    def setUp(self):
        super().setUp()
        self.unlocked()
        self.launched, self.issued = [], []

    def launch(self, ref, revision, env, **kw):
        self.launched.append((ref, kw))
        return SimpleNamespace(poll=lambda: None)

    def issue(self, ref, revision, route, **kw):
        self.issued.append((route, kw))
        approval.issue(self.approvals, page.REF + ("-EA" if kw.get("early_activation") else "-N"), ref, route, revision,
                       page.OWNER, frozenset({page.OWNER}), page.NOW, tenant_name=page.NAME, **kw)
        return True

    def post(self, inputs, **extra):
        token = re.search(r"name='nonce' value='([^']+)'", ui.create_card_html(inputs)).group(1)
        return ui.handle_create_post({"reference": page.CO, "nonce": token, **extra}, inputs, self.launch, self.issue)

    def test_the_case_3_card_offers_the_box_unticked_with_the_case_3_text(self):
        card = ui.create_card_html(self.inputs())
        self.assertIn(BOX, card)
        self.assertNotIn("checked", card)
        self.assertIn("Active Surface and Pentera Core Plus terms are still required", card)
        self.assertNotIn("Pending (renewal) term", card)  # the CE-only stand-in does not apply to Case 3
        self.assertEqual(card.count("<form"), 1)

    def test_an_open_window_shows_no_box(self):
        card = ui.create_card_html(self.inputs(early_offer=False))
        self.assertNotIn(BOX, card)
        self.assertIn("Onboard in production", card)

    def test_ticking_the_box_records_the_flag_then_launches_once_naming_the_case_3_route(self):
        self.assertEqual(self.post(self.inputs(), early_activation="1"), "launched")
        self.assertEqual(self.issued, [(CASE3, {"early_activation": True})])
        self.assertEqual(self.launched, [(page.CO, {"route": CASE3})])
        _reason, ctx = ui.gate(self.inputs())
        self.assertIs(ctx["approval"]["early_activation"], True)
        self.assertEqual(ctx["approval"]["tenant_name"], page.NAME)

    def test_without_the_box_nothing_is_reissued(self):
        self.assertEqual(self.post(self.inputs()), "launched")
        self.assertEqual(self.issued, [])

    def test_a_recorded_flag_is_shown_instead_of_the_box(self):
        approval.issue(self.approvals, page.REF + "-EA", page.CO, CASE3, page.REV, page.OWNER, frozenset({page.OWNER}), page.NOW,
                       tenant_name=page.NAME, early_activation=True)
        card = ui.create_card_html(self.inputs(early_offer=False))
        self.assertIn("Early activation recorded", card)
        self.assertNotIn("name='early_activation'", card)

    def test_the_first_click_of_an_approved_case_3_co_records_the_flag_with_the_approval(self):
        self.approvals.unlink()
        inputs = self.inputs(row=page.row(Onboarding_Approval_Status__c="Approved"))
        self.assertIn(BOX, ui.create_card_html(inputs))
        self.assertEqual(self.post(inputs, issue_approval="1", early_activation="1"), "launched")
        self.assertEqual(self.issued, [(CASE3, {"early_activation": True})])
        self.assertEqual(len(self.launched), 1)

    def test_the_renewal_route_still_refuses_a_ticked_box(self):
        self.assertEqual(ui._early_state(approval.SURFACE_RENEWAL_ROUTE, None, True), "")
        self.assertIn("Case 3", ui.gate_text("early_activation_not_allowed"))


def future_source():
    base = make_case3_source(ce_subscription_start=FUTURE_START)
    entitlement = dataclasses.replace(base.surface.entitlement, subscription_start=FUTURE_START)
    return dataclasses.replace(base, surface=dataclasses.replace(base.surface, entitlement=entitlement))


class RunnerTests(unittest.TestCase):
    def flag(self, h):
        stored = json.loads(h.approval_path.read_text(encoding="utf-8"))
        stored[live.REF]["early_activation"] = True
        h.approval_path.write_text(json.dumps(stored), encoding="utf-8")

    def test_the_source_starts_after_the_window(self):
        self.assertFalse(runner.onboarding_allowed_now(FUTURE_START, live.NOW.date(), environment="prod"))

    def test_a_future_case_3_start_is_refused_before_the_browser_without_the_flag(self):
        h = live.C3Harness(self, source=future_source())
        out = h.go()
        self.assertEqual(out["result"], "timing_window_not_met", out)
        self.assertEqual((h.opened, h.page.confirm_clicks), (0, 0))
        self.assertFalse(h.consumed())

    def test_the_recorded_flag_opens_the_timing_gate_for_case_3(self):
        h = live.C3Harness(self, source=future_source())
        self.flag(h)
        out = h.go()
        self.assertNotEqual(out["result"], "timing_window_not_met")
        self.assertEqual((out["result"], out["outcome"]), ("created_verified", "readback_verified"), out)
        self.assertEqual(h.page.confirm_clicks, 1)
        self.assertTrue(h.consumed())

    def test_one_duplicate_check_per_run_each_domain_searched_once(self):
        # Owner request 2026-12-14 (CO-0895: two passes x 8 domains x 5 reads took 7.5 min and went stale): one pass, right
        # before the form opens; the control, the name and each domain are searched once in it.
        h = live.C3Harness(self, source=future_source())
        self.flag(h)
        self.assertEqual(h.go()["result"], "created_verified")
        asked = h.page.search.asked
        for value in (live.MAIN, live.EMAIL, *live.live_tests.CONTROL_SEARCH):
            self.assertEqual(asked.count(value), 1, value)

    def test_the_case_3_source_read_is_unchanged_by_the_flag(self):
        # Without a load_source fake the runner would read the route's own source; the CE-only Pending stand-in is never used.
        text = repr(runner.run_production_create.__code__.co_consts) + repr(runner.run_production_create.__code__.co_names)
        self.assertIn("early_activation", text)
        self.assertNotIn("SURFACE_EARLY_ACTIVATION", text)


if __name__ == "__main__":
    unittest.main()
