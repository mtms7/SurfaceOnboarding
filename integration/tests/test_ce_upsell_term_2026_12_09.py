"""CE term of a co-termed mid-term upsell (owner rule 2026-12-09, CO-0883).

An add-on deal (CE, Surface or Core) is co-termed with the Core end date and lists the final quantities (Guru "Dealhub
How-to: Existing Business", Use Case #2), so the account carries two Active Core Plus baseline rows with the same end and
different starts. The CE term is the upsell deal's (latest start) only when it equals the Onboarding Comments range.
Everything else stays ``ce_subscription_ambiguous``. Hermetic: Salesforce reads are stubbed."""

from __future__ import annotations

import unittest
from datetime import date
from unittest.mock import MagicMock, patch

import tools.attended_ce_only_playwright as runner

ORIGINAL = "006000000000001AAA"   # synthetic deal ids (the real ones are never needed)
UPSELL = "006000000000002AAA"
OTHER = "006000000000003AAA"
COMMENTS = "Approved. DealHub 2026-12-01 - 2029-10-29"


def row(product, start, end, deal, status="Active", quantity=None):
    return {"Product_Full_Name__c": product, "DealHub_Status__c": status, "DealHub_Subscription_Start_Date__c": start,
            "DealHub_Subscription_End_Date__c": end, "DealHub_Opportunity__c": deal, "DealHub_Quantity__c": quantity}


def co0883_rows():
    """The six Active rows of CO-0883 as read 2026-12-09 (deal ids replaced)."""
    return [
        row("Pentera Core Plus Bulk - Additional 500 End Points", "2026-10-30", "2029-10-29", ORIGINAL, quantity=5),
        row("Pentera Core Plus Commercial - 500 End Points", "2026-10-30", "2029-10-29", ORIGINAL),
        row("Pentera Core Plus Bulk - Additional 500 End Points", "2026-12-01", "2029-10-29", UPSELL, quantity=5),
        row("Current Product - Remaining Usage Value", "2026-12-01", "2029-10-29", UPSELL, quantity=1),
        row("Credential Exposure - Additional Email Domain", "2026-12-01", "2029-10-29", UPSELL, quantity=4),
        row("Pentera Core Plus Commercial - 500 End Points", "2026-12-01", "2029-10-29", UPSELL),
    ]


RANGE = (date(2026, 12, 1), date(2029, 10, 29))


class UpsellRuleTests(unittest.TestCase):
    def ambiguous(self, rows, comment_range=RANGE, **kwargs):
        with self.assertRaisesRegex(RuntimeError, "^ce_subscription_ambiguous$"):
            runner.select_upsell_ce_subscription(rows, comment_range, **kwargs)

    def test_co0883_rows_are_still_ambiguous_for_the_plain_rule(self):
        with self.assertRaisesRegex(RuntimeError, "ce_subscription_ambiguous"):
            runner.select_ce_subscription(co0883_rows(), active_only=True)

    def test_co0883_takes_the_upsell_deal_term_that_the_comments_confirm(self):
        self.assertEqual(runner.select_upsell_ce_subscription(co0883_rows(), RANGE, active_only=True), RANGE)

    def test_comments_missing_or_naming_another_term_stay_ambiguous(self):
        self.ambiguous(co0883_rows(), None)
        self.ambiguous(co0883_rows(), (date(2026, 10, 30), date(2029, 10, 29)))   # the original deal: not the upsell
        self.ambiguous(co0883_rows(), (date(2026, 12, 1), date(2029, 10, 28)))

    def test_deals_that_end_on_different_days_are_a_real_conflict(self):
        rows = co0883_rows()
        rows[1] = row("Pentera Core Plus Commercial - 500 End Points", "2026-10-30", "2028-10-29", ORIGINAL)
        self.ambiguous(rows)

    def test_two_deals_starting_last_on_the_same_day_stay_ambiguous(self):
        rows = co0883_rows() + [row("Pentera Core Plus Enterprise - 1000 End Points", "2026-12-01", "2029-10-29", OTHER)]
        self.ambiguous(rows)

    def test_one_deal_with_two_core_plus_terms_stays_ambiguous(self):
        rows = co0883_rows() + [row("Pentera Core Plus Commercial - 500 End Points", "2026-11-15", "2029-10-29", UPSELL)]
        self.ambiguous(rows)

    def test_a_missing_or_malformed_deal_id_stays_ambiguous(self):
        for deal in (None, "", "not-an-id", 7):
            rows = co0883_rows()
            rows[5] = dict(rows[5], DealHub_Opportunity__c=deal)
            self.ambiguous(rows)

    def test_a_core_plus_row_with_bad_dates_stays_ambiguous(self):
        rows = co0883_rows()
        rows[5] = dict(rows[5], DealHub_Subscription_End_Date__c="2026-11-30")
        self.ambiguous(rows)

    def test_a_single_deal_is_never_treated_as_an_upsell(self):
        self.ambiguous([row("Pentera Core Plus Commercial - 500 End Points", "2026-12-01", "2029-10-29", UPSELL),
                        row("Pentera Core Plus Commercial - 500 End Points", "2026-10-30", "2029-10-29", UPSELL)])

    def test_add_on_rows_never_vote_only_core_plus_baselines_do(self):
        rows = [r for r in co0883_rows() if r["Product_Full_Name__c"] != "Pentera Core Plus Commercial - 500 End Points"]
        self.ambiguous(rows)   # no baseline left: nothing to choose from

    def test_expired_rows_and_with_active_only_pending_rows_are_ignored(self):
        rows = co0883_rows() + [row("Pentera Core Plus Commercial - 500 End Points", "2023-10-30", "2026-10-29", OTHER,
                                    status="Expired")]
        self.assertEqual(runner.select_upsell_ce_subscription(rows, RANGE, active_only=True), RANGE)
        pending = co0883_rows() + [row("Pentera Core Plus Commercial - 500 End Points", "2027-01-01", "2029-10-29", OTHER,
                                       status="Pending")]
        self.assertEqual(runner.select_upsell_ce_subscription(pending, RANGE, active_only=True), RANGE)
        self.ambiguous(pending, active_only=False)   # counted when pending rows count: it starts last and is not confirmed


class CommentRangeTests(unittest.TestCase):
    def test_one_range_is_read_and_anything_else_is_none(self):
        self.assertEqual(runner._comment_range(COMMENTS), RANGE)
        for text in (None, "", "no dates", "2026-12-01 - 2029-10-29 and 2026-10-30 - 2029-10-29", "2029-10-29 - 2026-12-01"):
            self.assertIsNone(runner._comment_range(text), text)


class CeFillSourceUpsellTests(unittest.TestCase):
    CO = {"Name": "CO-0883", "LastModifiedDate": "2026-12-09T15:56:56.000+0000", "Account__c": "001000000000001AAA",
          "Account_Name__c": "Example Bank", "Email_Domains__c": "bank.example agents.bank.example",
          "Account_Country__c": "Italy", "Onboarding_Product__c": "Credential Exposure",
          "Onboarding_Type__c": "New Product Onboarding", "Onboarding_Comments__c": COMMENTS}

    def read(self, co, rows):
        queries: list[str] = []

        def records(query):
            queries.append(query)
            return [co] if "FROM Customer_Onboarding__c" in query else rows
        with patch.object(runner, "_sf_records", side_effect=records):
            return runner.ce_fill_source("CO-0883"), queries

    def test_co0883_shape_gives_the_upsell_term_and_reads_the_deal_and_the_comments(self):
        source, queries = self.read(self.CO, co0883_rows())
        self.assertEqual((source.subscription_start, source.subscription_end), RANGE)
        self.assertIn("Onboarding_Comments__c", queries[0])
        self.assertIn("DealHub_Opportunity__c", queries[1])

    def test_without_matching_comments_the_create_still_refuses(self):
        for comments in (None, "2026-10-30 - 2029-10-29"):
            with self.assertRaisesRegex(RuntimeError, "^ce_subscription_ambiguous$"):
                self.read(dict(self.CO, Onboarding_Comments__c=comments), co0883_rows())

    def test_a_single_deal_co_ignores_the_comments_as_before(self):
        rows = [row("Pentera Core Plus Commercial - 500 End Points", "2026-10-30", "2029-10-29", ORIGINAL)]
        source, _queries = self.read(dict(self.CO, Onboarding_Comments__c=None), rows)
        self.assertEqual((source.subscription_start, source.subscription_end), (date(2026, 10, 30), date(2029, 10, 29)))

    def test_the_license_dates_follow_the_upsell_term(self):
        source, _queries = self.read(self.CO, co0883_rows())
        self.assertEqual(runner.ce_license_dates(source.subscription_start, source.subscription_end), RANGE)


class Case3UpsellTests(unittest.TestCase):
    def test_case3_uses_the_same_rule_for_its_ce_term(self):
        co = {"Name": "CO-0001", "Onboarding_Product__c": runner.CASE3_ROUTE_PRODUCT,
              "Onboarding_Type__c": runner.CASE3_ROUTE_TYPE, "Email_Domains__c": "bank.example",
              "Onboarding_Comments__c": COMMENTS}
        surface = MagicMock()
        surface.entitlement.core_plus_present = True
        for comments, expected in ((COMMENTS, RANGE), (None, None)):
            with patch.object(runner, "_sf_records", return_value=[dict(co, Onboarding_Comments__c=comments)]), \
                    patch.object(runner, "_surface_source_from_row", return_value=(surface, co0883_rows())):
                if expected is None:
                    with self.assertRaisesRegex(RuntimeError, "^ce_subscription_ambiguous$"):
                        runner.read_case3_fill_source("CO-0001")
                else:
                    source = runner.read_case3_fill_source("CO-0001")
                    self.assertEqual((source.ce_subscription_start, source.ce_subscription_end), expected)


if __name__ == "__main__":
    unittest.main()
