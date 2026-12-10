"""Owner report 2026-12-10, CO-0883: the identity clone check missed an existing tenant.

CO-0883's plan read failed (ce_subscription_ambiguous), so the page fell back to the identity check. That check compared
only the Salesforce account name ("Banca Mediolanum"), while the CE-only route names its tenant "<name> - CE Only". The live,
paid tenant "Banca Mediolanum - CE Only" (primary domain mediolanum.it, no alternates) matched neither the name nor any of
the CO's four email domains, so the page read Clear and Ready to onboard. The identity now also carries the tenant name the
CO's own new route creates. Pure data: Salesforce is stubbed, no network.
"""

import unittest
from unittest import mock

import tools.attended_ce_only_playwright as runner
from integration.onboarding import production_match as pm
from integration.onboarding import production_views as views
from integration.tests.test_production_match import snapshot, tenant

CO = "CO-0883"
DOMAINS = "bancaexample.it; consulenti.example.it; assistenti.familyexample.it; agenti.bancaexample.it"


def row(product, onboarding_type, name="Banca Example"):
    return {"Name": CO, "Account_Name__c": name, "Main_Domain__c": None, "Alternate_Domains__c": None,
            "Email_Domains__c": DOMAINS, "Account_UUID__c": None, "Surface_Tenant_Region__c": None,
            "Onboarding_Product__c": product, "Onboarding_Type__c": onboarding_type}


def read(product, onboarding_type, name="Banca Example"):
    with mock.patch.object(runner, "_sf_records", return_value=[row(product, onboarding_type, name)]) as sf:
        found = runner._identity_for(CO)
    return found, sf.call_args[0][0]


class RouteTenantNameTests(unittest.TestCase):
    def test_a_ce_only_co_also_looks_for_its_ce_only_tenant_name(self):
        found, query = read(runner.CE_ROUTE_PRODUCT, runner.CE_ROUTE_TYPE)
        self.assertIn("Onboarding_Product__c", query)
        self.assertIn("Onboarding_Type__c", query)
        self.assertEqual(found["names"], ("Banca Example", "Banca Example - CE Only"))

    def test_surface_and_case3_look_for_the_name_without_trailing_periods(self):
        for product, kind in ((runner.SURFACE_ROUTE_PRODUCT, runner.SURFACE_ROUTE_TYPE),
                              (runner.CASE3_ROUTE_PRODUCT, runner.CASE3_ROUTE_TYPE)):
            found, _ = read(product, kind, name="Tango Group Ltd.")
            self.assertEqual(found["names"], ("Tango Group Ltd.", "Tango Group Ltd"), product)
            found, _ = read(product, kind, name="Tango Group")
            self.assertEqual(found["names"], ("Tango Group",), product)  # the same name is not listed twice

    def test_renewals_and_unknown_routes_keep_the_account_name_alone(self):
        for product, kind in (("Credential Exposure", "Renewal"), ("Surface", "Renewal"), (None, None), ("Other", "New")):
            found, _ = read(product, kind)
            self.assertEqual(found["names"], ("Banca Example",), (product, kind))

    def test_no_usable_account_name_adds_nothing(self):
        for name in (None, "", "   ", "..."):
            found, _ = read(runner.CE_ROUTE_PRODUCT, runner.CE_ROUTE_TYPE, name=name)
            self.assertNotIn(" - CE Only", " ".join(found["names"]), repr(name))


class Co0883ShapeTests(unittest.TestCase):
    """The clone held the live, paid "<name> - CE Only" tenant on a parent domain and two retired evaluation tenants."""

    SNAP = snapshot(tenant("Banca Example - CE Only", "example.it"), tenant("Example - Eval", "example.it", kind="EVALUATION"),
                    tenant("Example - Ctrl Eval", "example.it", kind="EVALUATION"))

    def test_the_account_name_alone_missed_it(self):
        ident = {"names": ("Banca Example",), "domains": tuple(DOMAINS.split("; ")), "uuid": None}
        self.assertEqual(pm.identity_match(ident, self.SNAP, renewal=False)["status"], "not_in_production")

    def test_with_the_route_name_it_is_a_blocking_duplicate(self):
        found, _ = read(runner.CE_ROUTE_PRODUCT, runner.CE_ROUTE_TYPE)
        result = pm.identity_match(found, self.SNAP, renewal=False)
        self.assertEqual(result["status"], "exists_differs")
        self.assertEqual(result["target"]["name"], "Banca Example - CE Only")
        check = views.production_check(result)
        self.assertEqual(check["code"], "duplicate")
        self.assertTrue(check["blocked"])


if __name__ == "__main__":
    unittest.main()
