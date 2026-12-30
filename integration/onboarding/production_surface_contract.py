"""The Surface-only (Surface / New Product Onboarding, Case 1) production create contract (owner request 2026-12-30, CO-0920).

A Surface-only tenant is the Case 3 tenant without Credential Exposure: the same form, tier rule, switches and licence, with Leaked
Credentials OFF (owner decision 2026-09-29; created live on Leonardo Development 2026-09-30, CO-0649). This module takes the Case 3
contract and changes only the Leaked Credentials fields, so the two routes can never drift apart.

Evidence for the Leaked Credentials fields while the switch is OFF:
- the form keeps the interval and the scanned-domains controls but disables them (Leonardo Development, docs/37);
- the production clone of 2026-12-30: 20 of 20 paid tenants created in 2026 with Leaked Credentials OFF hold the interval ``NO_SCHEDULE``;
- a recorded Edit Account of a tenant with Leaked Credentials OFF sent the interval ``NO_SCHEDULE``, the domains ``[]`` and no
  ``leakedCredentialsSettings`` key.
No create body with Leaked Credentials OFF was ever recorded, so the body comparison accepts the inert forms of those fields (nothing
scheduled, no domain, SpyCloud set, unset or left out). ``license.leakedCredentialsAllowed`` must be exactly False, and the readback of
the created tenant stays strict: Leaked Credentials not allowed and nothing scheduled.

Pure: builds nothing, sends nothing, unlocks nothing. Mismatches are field NAMES only.
"""

from __future__ import annotations

from typing import Any, Mapping

from . import production_case3_contract as case3
from . import production_contract as pc

LC_INTERVAL_OFF = "NO_SCHEDULE"
_PLACEHOLDER_DOMAIN = "credential-exposure-off.invalid"  # never typed or sent: replaced below before anything is compared

_NOTHING_SCHEDULED = pc._Shape("nothing_scheduled", lambda v: v is None or v == LC_INTERVAL_OFF, optional=True)
_NO_DOMAIN = pc._Shape("no_domain", lambda v: v is None or v == [], optional=True)
_INERT_SWITCH = pc._Shape("inert_switch", lambda v: v is None or isinstance(v, bool), optional=True)
_EMPTY = pc._Shape("empty", lambda v: v is None or v == {}, optional=True)


def surface_intended(**facts: Any) -> dict[str, Any]:
    """The ``intended`` values of a Surface-only New create: ``case3_intended`` without a Credential Exposure domain. A caller that
    passes one is refused (this route never turns Leaked Credentials on)."""
    if "ce_email_domains" in facts:
        raise ValueError("credential_exposure_not_on_this_route")
    built = case3.case3_intended(ce_email_domains=case3.NO_CREDENTIAL_EXPOSURE, **facts)
    built.pop("leaked_domain")
    return built


def _checked(intended: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(intended, Mapping) or intended.get("leaked_domain") is not None:
        raise ValueError("credential_exposure_not_on_this_route")
    return {**intended, "leaked_domain": _PLACEHOLDER_DOMAIN}


def expected_surface_create_payload(intended: Mapping[str, Any]) -> dict[str, Any]:
    """Flat dotted field name -> expected value (or shape) for the ``account/add`` body. Raises ValueError (fail closed)."""
    expected = case3.expected_case3_create_payload(_checked(intended))
    expected.update({
        "license.leakedCredentialsAllowed": False,
        "leakedCredentialsScanningInterval": _NOTHING_SCHEDULED,
        "leakedCredentialsScannedDomains": _NO_DOMAIN,
        "leakedCredentialsSettings.spyCloudSettings.enabled": _INERT_SWITCH,
        "leakedCredentialsSettings.spyCloudSettings": _EMPTY,
        "leakedCredentialsSettings": _EMPTY,
    })
    return expected


def expected_surface_readback_row(intended: Mapping[str, Any]) -> dict[str, Any]:
    """Logical row field name -> expected value for the created tenant's row. SpyCloud is not compared: without Leaked Credentials it
    does nothing, and a tenant must not be reported as wrong for a switch this route never sets. The stored alternate domains are
    compared as a set: a customer can list dozens (CO-0920: 49), and a lost one would never be scanned."""
    expected = case3.expected_case3_readback_row(_checked(intended))
    expected["accountLicense.leakedCredentialsAllowed"] = False
    expected["leakedCredentialsScanningInterval"] = LC_INTERVAL_OFF
    expected.pop("leakedCredentialsSettings.spyCloudSettings.enabled")
    wanted = sorted(domain.casefold() for domain in case3._alternates(intended))
    expected["alternateDomains"] = pc._Shape(
        "the_alternate_domains", lambda v: (v is None and not wanted) or sorted(domain.casefold() for domain in v) == wanted)
    return expected
