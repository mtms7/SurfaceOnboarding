"""Owner report 2026-12-15 (CO-0897): an approved Surface renewal whose licence had expired showed "Renew in production" on
its CO page but was in no tab of the production list. A Surface renewal now gets the list's tab flags: Ready while Approved,
the tenant is in production and no renewal edit is recorded; Blocked when the tenant is not found or an edit is unresolved;
Created once renewed. Salesforce, the clone and BackOffice are never reached; state files are temporary.
"""
from __future__ import annotations

import re
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import tools.serve_attended_open_onboardings_dashboard as dashboard
from integration.onboarding import production_surface_renewal as renewal
from integration.onboarding import surface_renewal_followup as followup

REF = "CO-0897"
MOMENT = datetime(2026, 12, 15, 9, 0, tzinfo=timezone.utc)


def co_row(**changes):
    row = {"Name": REF, "LastModifiedDate": "2026-12-14T10:00:00.000+0000", "Onboarding_Product__c": "Surface",
           "Onboarding_Type__c": "Renewal of Existing Product", "Onboarding_Approval_Status__c": "Approved",
           "Onboarding_Stage__c": "Request Approved", "Account__r.Name": "Expired Renewal Co", "Submission_Date__c": "2026-12-10"}
    row.update(changes)
    return row


def match(status="tenant_found", live=False, end="2026-11-30"):
    """An expired tenant: still in the clone (found by name/domain), licence end in the past, not live-paid."""
    if status != "tenant_found":
        return {"status": status, "reason": "", "candidates": []}
    tenant = {"id": "x", "name": "Expired Renewal Co", "live_paid": live, "license_end": end, "scanning_interval": "NO_SCHEDULE"}
    return {"status": status, "reason": "", "candidates": [tenant]}


class RenewalQueueReadyTests(unittest.TestCase):
    def setUp(self):
        self.parent = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.parent, True)

    def render(self, row=None, the_match=None, flt="ready"):
        def starts(_refs):
            dashboard.QUEUE_END_DATES[REF] = "2027-11-30"
            return {REF: "2026-12-01"}

        with mock.patch.object(dashboard, "queue_rows", return_value=[row or co_row()]), \
                mock.patch.object(dashboard, "queue_start_dates", side_effect=starts), \
                mock.patch.object(dashboard, "prefetch_display_read"), \
                mock.patch.object(dashboard, "QUEUE_MATCH_NOWAIT", False), \
                mock.patch.object(dashboard, "_match_of", return_value=the_match if the_match is not None else match()), \
                mock.patch.object(dashboard, "_clone_payload_for_job", return_value=None), \
                mock.patch.object(dashboard, "_clone_strip", return_value=""), \
                mock.patch.object(dashboard, "production_records_parent", return_value=self.parent), \
                mock.patch.object(dashboard, "approvals_read_path", return_value=self.parent / "approvals.json"):
            return dashboard.render_onboard_queue(flt)

    @staticmethod
    def count(page, label):
        found = re.search(re.escape(label) + r" <b>(\d+)</b>", page)
        assert found, label
        return int(found.group(1))

    def listed(self, page):
        return "href='/co/" + REF + "?env=prod" in page

    def test_an_approved_expired_renewal_is_ready(self):
        page = self.render()
        self.assertEqual(self.count(page, "Ready to onboard"), 1)
        self.assertEqual(self.count(page, "Blocked"), 0)
        self.assertEqual(self.count(page, "Created"), 0)
        self.assertTrue(self.listed(page))
        self.assertIn("Surface renewal · one Edit Account", page)

    def test_an_approved_live_renewal_due_is_ready(self):
        page = self.render(the_match=match(live=True, end="2026-11-30"))
        self.assertEqual(self.count(page, "Ready to onboard"), 1)
        self.assertIn("Renewal due: licence until 2026-11-30", page)

    def test_a_pending_renewal_is_not_ready(self):
        page = self.render(row=co_row(Onboarding_Approval_Status__c="Pending", Onboarding_Stage__c="New"))
        self.assertEqual(self.count(page, "Ready to onboard"), 0)
        self.assertFalse(self.listed(page))

    def test_a_missing_tenant_is_blocked_not_ready(self):
        page = self.render(the_match=match(status="tenant_missing"), flt="blocked")
        self.assertEqual(self.count(page, "Ready to onboard"), 0)
        self.assertEqual(self.count(page, "Blocked"), 1)
        self.assertTrue(self.listed(page))

    def test_an_unavailable_clone_is_blocked_not_ready(self):
        page = self.render(the_match=match(status="clone_unavailable"))
        self.assertEqual(self.count(page, "Ready to onboard"), 0)
        self.assertEqual(self.count(page, "Blocked"), 1)

    def test_a_verified_renewal_is_created_not_ready(self):
        followup.record(self.parent, REF, renewal.STEP, renewal.VERIFIED, MOMENT)
        page = self.render(flt="created")
        self.assertEqual(self.count(page, "Ready to onboard"), 0)
        self.assertEqual(self.count(page, "Created"), 1)
        self.assertTrue(self.listed(page))

    def test_an_already_current_tenant_is_created(self):
        followup.record(self.parent, REF, renewal.STEP, renewal.ALREADY_CURRENT, MOMENT)
        page = self.render()
        self.assertEqual(self.count(page, "Ready to onboard"), 0)
        self.assertEqual(self.count(page, "Created"), 1)

    def test_an_unresolved_edit_is_blocked_never_ready_again(self):
        followup.record(self.parent, REF, renewal.STEP, "renewal_saved_unverified", MOMENT)
        page = self.render()
        self.assertEqual(self.count(page, "Ready to onboard"), 0)
        self.assertEqual(self.count(page, "Blocked"), 1)

    def test_a_renewed_licence_is_created(self):
        page = self.render(the_match=match(live=True, end="2027-11-30"))
        self.assertEqual(self.count(page, "Ready to onboard"), 0)
        self.assertEqual(self.count(page, "Created"), 1)

    def test_an_unreadable_follow_up_log_is_never_ready(self):
        with mock.patch.object(dashboard.surface_renewal_followup, "edit_attempted", side_effect=OSError("x")):
            page = self.render()
        self.assertEqual(self.count(page, "Ready to onboard"), 0)
        self.assertEqual(self.count(page, "Blocked"), 1)

    def test_a_ce_renewal_still_gets_no_tab(self):
        page = self.render(row=co_row(Onboarding_Product__c="Credential Exposure"), flt="")
        self.assertEqual(self.count(page, "Ready to onboard"), 0)
        self.assertIn("No automated route", page)


if __name__ == "__main__":
    unittest.main()
