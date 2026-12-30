"""Desktop-only, attended Leonardo Development auto-confirm runner.

Two route contracts share the browser, duplicate-check, fill, confirm, and
readback machinery (ROUTES): the CE-only route (case_2_new_ce_only, the
default, unchanged) and the Surface-only route (case_1_new_surface_only,
selected with --route). A RouteContract supplies the source reader, license
dates, fill plan, duplicate lookups, run-log redactions, and whether the
readback may observe a tenant that is already scanning.

The runner deliberately has no Salesforce writeback.  It uses a dedicated,
persisted, desktop-only browser profile (the documented §10 option-3 temporary
development bridge) so the operator's Leonardo Development session is retained
and SSO/MFA is only required when it expires.  That profile is never the
operator's main Chrome, never placed on the VM, and never copied to Git, logs,
or backups.  A read-only session check (check_leonardo_session) reports the
session state and a reset (reset_leonardo_profile) clears it.

One automation Chrome window is reused: each attended operation opens its own
new tab in the already-running automation browser (discovered and verified via
the profile's DevToolsActivePort file and the loopback /json/version endpoint),
or launches it when none is running, and closes only that tab afterwards.
While the window stays open its loopback CDP port lets local processes on the
desktop drive that Leonardo Development session; the operator closes the
automation window (or runs --close-browser) at the end of the day.

After a clear duplicate check and a validated fill, the runner auto-confirms:
it clicks the single Add Account Confirm control exactly once and never retries
an uncertain submit.  After the form closes it re-searches (read-only) and
reads the exact tenant back, recording minimal local readback evidence; it
never updates Salesforce.

The runner is revision-bound: it accepts the source revision acknowledged by
the dashboard and fails closed if its fresh source read differs.  Each
acknowledged revision may be run once; the local state file records the start
and the final result so the dashboard can display it and refuse a retry.  A
completed, non-successful run may be re-armed by reset_runner_record; a
verified creation can never be reset.

The Leonardo Development details-page labels used for the readback
("Surface Account ID", "Account UUID", "Account Scanning") are derived from
the dashboard display names and must be confirmed on the first attended run;
any unavailable or ambiguous control stops the runner without writing
evidence.
"""
from __future__ import annotations

import argparse
import dataclasses
import functools
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import json
import os
import unicodedata
from pathlib import Path
import re
import shutil
import socket
import contextvars
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from time import monotonic, sleep
from typing import Any
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from integration.onboarding import (  # noqa: E402
    read_ahead,
    production_approval, production_case3_contract as case3_contract, production_contract, production_create,
    production_create_record, production_dry_run, production_probe, production_surface_contract as surface_contract,
    run_progress, runner_child_log, tenant_name_decision, verified_tenant)
from integration.onboarding.run_target import (  # noqa: E402
    ProductionLocked, RunTarget, development_target, production_dry_run_target, production_target)
from integration.onboarding.state_paths import state_file  # noqa: E402  (docs/40 section 5: one state-folder helper)

REFERENCE = re.compile(r"CO-[0-9]{4,10}$")
# Origin, profile directory name and URLs come from a validated RunTarget (docs/42 section 3). The default target is
# Leonardo Development, so every value below is exactly what it was when these were literals.
DEV_TARGET = development_target()
TENANT_MANAGEMENT_PATH = "/backoffice/tenantManagement"
DEVELOPMENT_LOGIN = DEV_TARGET.origin + "/login"
TENANT_MANAGEMENT = DEV_TARGET.origin + TENANT_MANAGEMENT_PATH
MAX_WAIT_SECONDS = 15 * 60
POLL_SECONDS = 5
# Bounded window for the read-only session check: long enough for a valid
# session to reach tenant-management, short enough to keep the check snappy.
SESSION_CHECK_SECONDS = 25
# Reused automation browser (one window, one new tab per attended run). Chrome
# writes the chosen CDP port (line 1) and its per-instance browser WebSocket
# path (line 2) to this file inside the user-data-dir.
DEVTOOLS_ACTIVE_PORT_FILE = "DevToolsActivePort"
DEVTOOLS_ACTIVE_PORT_MAX_BYTES = 512
BROWSER_LAUNCH_SECONDS = 30.0
BROWSER_CLOSE_SECONDS = 15.0
PROFILE_REMOVE_ATTEMPTS = 5
# The launched window keeps this neutral anchor tab so closing the run's own
# tab never closes the last tab (which would exit the reused browser).
ANCHOR_TAB_URL = "about:blank"
CDP_TARGET_ID = re.compile(r"[A-Za-z0-9-]{1,128}")
CDP_BROWSER_WS_PATH = re.compile(r"/devtools/browser/[A-Za-z0-9-]{1,128}")
RUNNER_STATE_PATH = state_file(Path(__file__).resolve().parents[1] / "integration" / "attended_ce_only_runner_state.json")
# Latest read-only check per CO (duplicate check / readback): local evidence
# for the dashboard only; it never gates or consumes a create run.
CHECK_STATE_PATH = state_file(Path(__file__).resolve().parents[1] / "integration" / "attended_ce_only_check_state.json")
DEV_MIRROR_SKIP_REASON = "dev_mirror_skipped"  # same code as integration.onboarding.renewal_mirror
CHECK_KINDS = frozenset({"duplicate_check", "production_duplicate", "readback", "scan_status", "validation"})
READBACK_PATH = state_file(Path(__file__).resolve().parents[1] / "integration" / "attended_leonardo_readbacks.json")
# Surface-only scan observations (plan §5: Surface-owned, short-lived, never in Salesforce).
SCAN_STATUS_PATH = state_file(Path(__file__).resolve().parents[1] / "integration" / "attended_scan_status.json")
SCAN_STATUS_TTL = timedelta(hours=6)
# lastScanStatusEnum values whose meaning has been confirmed from a live read.
# Empty until the first live sweep is reviewed: until then a set status shows
# raw and the tenant is "Scan started", never "Scan completed" (fail closed).
# COMPLETED confirmed 2026-10-01 (CO-0649: Leonardo UI showed the finished
# weekly scan, Last Scan Sep 30 15:45 local, duration 03:08:12, matching the
# read's lastReconScan and lastReconScanDurationMilliseconds).
SCAN_STATUS_COMPLETED: frozenset[str] = frozenset({"COMPLETED"})
SCAN_STATUS_FAILED: frozenset[str] = frozenset()
SCAN_STATUS_ENUM_PATTERN = r"[A-Za-z][A-Za-z0-9_]{0,39}"
# Surface validation (2026-10-02): checks of a tenant's own search row against
# the route plan. Values are kept only for booleans, enums, numbers, and dates;
# names, domains, and emails are reduced to ok/drift plus counts.
VALIDATION_PATH = state_file(Path(__file__).resolve().parents[1] / "integration" / "attended_surface_validation.json")
VALIDATION_TTL = timedelta(hours=6)
DIAGNOSTICS_PATH = state_file(Path(__file__).resolve().parents[1] / "integration" / "attended_ce_only_diagnostics.json")
READBACK_SOURCE = "Leonardo Development Details readback"
READBACK_STATE = "Account Scanning"
SURFACE_ACCOUNT_ID_PATTERN = r"[A-Za-z0-9]{16,64}"
ACCOUNT_UUID_PATTERN = r"[a-f0-9]{32}"
# CE-only Add Account fill contract (owner-confirmed 2026-09-25, per the
# CO-0702 creation HAR and the 2026-09-24 live form diagnostics). The form
# has no "Email Domains" or "Primary User Email" controls. The accessible
# label is the primary locator for every control; native selects are
# resolved by label and set by option label text; checkboxes are resolved
# by their stable name attribute (the "Scan now" control by its aria name).
CE_PRIMARY_USER_FIRST_NAME = "Milton"
CE_PRIMARY_USER_LAST_NAME = "Stevenson"
CE_PRIMARY_USER_EMAIL_LOCAL = "milton.stevenson"
CE_USER_EMAIL_DOMAIN = "pentera.io"
# All Pentera Core Plus subscriptions include CE; the license dates come from
# the account's Core Plus subscription rows ("Bulk"/"Additional" rows never
# match this prefix).
CE_SUBSCRIPTION_PRODUCT_PREFIX = "Pentera Core Plus Commercial"
# Exact Salesforce picklist values of the only route this runner may create
# (observed live on CO-0679/CO-0728, 2026-09-29).
CE_ROUTE_PRODUCT = "Credential Exposure"
CE_ROUTE_TYPE = "New Product Onboarding"
# License quantities are fixed 1/1/1 for the CE-only pilot; the subscription
# endpoint count is not the license quantity.
CE_LICENSE_QUANTITIES = {
    "Number of assets": "1",
    "Number of domains": "1",
    "Number of subdomains": "1",
}
# License date controls (confirmed by the 2026-09-25 extended read-only
# diagnostic): two plain text inputs with NO label, name, id, or placeholder.
# They are identified only by their stable data-am attributes, which is the
# primary locator. The label candidates below are kept only as a fallback in
# case the form regresses to labeled controls.
LICENSE_DATE_DATA_AM = {
    "license_start": "AddEditTenantModal-date-startDate",
    "license_end": "AddEditTenantModal-date-expirationDate",
}
# Display format the date-picker text inputs accept (strftime pattern),
# confirmed by the operator from the CO-0702 manual creation (YYYY-MM-DD).
# The post-fill re-read still verifies the value and fails closed on any
# mismatch (e.g. if the picker reformats the input).
LICENSE_DATE_INPUT_FORMAT = "%Y-%m-%d"
# Live form (2026-09-29 probe): the date inputs are readonly, display
# "Sep 29, 2026", and are set through a Material-UI (v3/v4) picker dialog.
LICENSE_DATE_DISPLAY_FORMATS = ("%b %d, %Y", "%B %d, %Y", "%Y-%m-%d")
PICKER_DIALOG_SELECTOR = ".MuiPickersModal-dialogRoot"
PICKER_HEADER_SELECTOR = ".MuiPickersCalendarHeader-transitionContainer"
PICKER_ARROW_SELECTOR = ".MuiPickersCalendarHeader-switchHeader button"
PICKER_DAY_SELECTOR = "button.MuiPickersDay-day:not(.MuiPickersDay-hidden)"
PICKER_DAY_DISABLED_CLASS = "MuiPickersDay-dayDisabled"
PICKER_DAY_SELECTED_SELECTOR = "button.MuiPickersDay-daySelected:not(.MuiPickersDay-hidden)"
# react-transition-group classes present only while a month slide runs.
PICKER_TRANSITION_SELECTOR = '[class*="MuiPickersSlideTransition-slideE"]'
PICKER_MAX_MONTH_STEPS = 60
DRY_RUN_MODE = "dry_run"
ADD_ACCOUNT_MODAL_SELECTOR = ".tenants-add-account"
PICKER_SETTLE_POLLS = 20  # x 100 ms per month step
LICENSE_DATE_LABEL_CANDIDATES = {
    "license_start": ("Start date", "Start Date", "License start date", "License start"),
    "license_end": ("Expiration date", "Expiration Date", "License expiration date", "Expiration", "End date"),
}
# Observed Account Scanning states accepted in local readback evidence.
READBACK_STATES = frozenset({"Account Scanning", "No scan started"})
# Normalized (casefolded, whitespace-collapsed, trailing period removed)
# MUIDataTable zero-result messages. Only these exact texts mark a clean,
# zero-result search; anything else in a short row fails closed.
EMPTY_STATE_MESSAGES = frozenset({
    "no records found", "no matching records found", "sorry, no matching records found",
})
# Re-reads of an unclassifiable table after a search (1 s apart) so a
# transient loading row can settle; a table that never settles fails closed.
TABLE_SETTLE_RETRIES = 4
DEVELOPMENT_ORIGIN = DEV_TARGET.origin
# Add Account <select> controls by their stable name attribute (the live
# selects have no associated <label>; 2026-09-29 diagnostics).
SELECT_NAMES = {
    "Account Type": "accountType",
    "Country": "accountCountry",
    "Scanning interval": "scanningInterval",
    "Leaked Credentials scanning interval": "leakedCredentialsScanningInterval",
    "Type": "licenseType",
}
# Bounded per-field wait so a disabled/hidden control fails fast and is logged
# instead of hanging on Playwright's 30 s default.
FIELD_TIMEOUT_MS = 5_000
TOGGLE_CLICK_TIMEOUT_MS = 6_000  # was 2 s; Leonardo Development is slow at times (CO-0765, 2026-10-08)
CONFIRM_ENABLE_POLLS = 12  # x 250 ms
DIAGNOSE_SETTLE_MS = 700  # per no-submit Confirm probe (--diagnose-confirm)
# Toggles no diagnostic probe may ever switch ON (a Surface-only tenant has no CE).
DIAGNOSE_NEVER_ENABLE = frozenset({"leakedCredentialsAllowed", "phishingEnabled"})
FORM_CLOSE_POLL_SECONDS = 0.5
# Server-side tenant search (getAllDetailedAccounts per edit, HAR-verified):
# wait for the response that carries this lookup instead of a fixed sleep.
TENANT_SEARCH_API = "getAllDetailedAccounts"
SEARCH_RESPONSE_TIMEOUT_MS = 45_000  # 2026-10-06: Leonardo Development took 20-30 s to load the table
# Rows per invisible search; more matches than this is ambiguous (fail closed).
API_SEARCH_PAGE_SIZE = 100
ACCOUNT_ADD_API = "/backoffice/account/add"
# Selects that can reset dependent controls are set before the toggles.
EARLY_SELECTS = ("Account Type", "Type", "Scanning interval")
# The Surface/web toggles live under a collapsed "Advanced options" section
# (2026-09-29 probe). Three of them default ON and must be OFF for CE-only
# (owner decision 2026-09-29); the rest default OFF and are pinned OFF so the
# form is verified against the CO-0702 HAR contract. Two dependent controls
# (MAS for subdomains, Web Agent) are disabled by the form and left alone.
ADVANCED_OPTIONS_TEXT = "Advanced options"
ADVANCED_TOGGLES_OFF = (
    "automatedDiscoveryEnabled", "subDomainsReconEnabled", "webDictionaryBruteForceEnabled",
    "webDorkingEnabled", "fullNucleiScanEnabled", "authenticatedTestingEnabled",
    "staticOutboundIpEnabled", "aiEnabled", "multipleAttackStacksEnabled",
)
ADVANCED_EXPAND_POLLS = 20  # x 100 ms
RUN_LOG_PATH = state_file(Path(__file__).resolve().parents[1] / "integration" / "attended_ce_only_run_log.json")
# The owner-confirmed short tenant names (docs/60; owner decision 2026-10-21): one record per CO, bound to the account name.
TENANT_NAMES_PATH = state_file(Path(__file__).resolve().parents[1] / "integration" / tenant_name_decision.STATE_FILE_NAME)
# Milestone steps of a run in progress (no values), read by the dashboard's progress bar; the run log above is
# written only when a run ends.
PROGRESS_PATH = state_file(Path(__file__).resolve().parents[1] / "integration" / "attended_ce_only_progress.json")
RUN_LOG_MAX_EVENTS = 700
# Diagnose timeline: which run-log steps trigger a Confirm/state snapshot.
TIMELINE_STEP_PREFIXES = ("add_account_open", "fill_", "absent_toggle", "advanced_options", "max_scan_duration",
                          "verify_", "pick_date", "diagnose_lc_prefill")
# Value-free snapshot: Confirm enabled/disabled and the boolean hooks of the
# form component (the one whose state object carries "<field>Error" keys).
TIMELINE_SNAPSHOT_JS = """() => {
    const b = Array.from(document.querySelectorAll('button')).find(x => (x.textContent || '').trim() === 'Confirm');
    if (!b) return 'confirm=absent';
    const s = 'confirm=' + (b.disabled ? 'disabled' : 'enabled');
    const key = Object.keys(b).find(k => k.startsWith('__reactFiber$') || k.startsWith('__reactInternalInstance$'));
    if (!key) return s;
    let f = b[key];
    for (let d = 0; f && d < 30; d++, f = f.return) {
        let h = f.memoizedState; const bools = []; let form = false;
        for (let i = 0; h && typeof h === 'object' && 'next' in h && i < 60; i++, h = h.next) {
            const v = h.memoizedState;
            if (typeof v === 'boolean') bools.push(i + ':' + v);
            else if (v && typeof v === 'object' && !Array.isArray(v) && Object.keys(v).some(k => /Error$/.test(k))) form = true;
        }
        if (form) return s + ' form_hooks=' + bools.join(',');
    }
    return s;
}"""
RUN_LOG_MAX_RUNS = 20
RUN_LOG_DETAIL_CHARS = 300
RUN_LOG_MAX_DIAGNOSTICS = 3


class RunnerStateUnavailable(RuntimeError):
    """The local runner state file is unreadable or violates its schema."""


class LoginTimeout(Exception):
    """The operator did not reach tenant-management within the wait window."""


@dataclass(frozen=True, slots=True)
class CeOnlyNames:
    tenant_name: str
    primary_user_alias: str


def _account_display_name_and_alias(account_name: str) -> tuple[str, str]:
    """Shared naming rule: (display name without trailing periods, email alias).

    Used by every attended route so the primary-user alias rule is identical:
    names of 15 characters or fewer drop spaces and symbols; longer names use
    word initials; the alias is always lowercase.
    """
    compact = " ".join(account_name.split())
    if not compact:
        raise ValueError("account_name_unavailable")
    # Owner decision 2026-09-29: a trailing period is dropped from the tenant
    # name ("Tango Group Ltd." -> "Tango Group Ltd - CE Only"). Only trailing
    # periods are removed; internal ones stay. The alias below is unchanged.
    display_name = compact.rstrip(". ")
    if not display_name:
        raise ValueError("account_name_unavailable")
    # Owner decision 2026-10-22: an umlaut never splits a word ("Brüder" -> "Bruder"), so the alias keeps one initial per word.
    folded = "".join(ch for ch in unicodedata.normalize("NFKD", compact) if not unicodedata.combining(ch))
    alphanumeric = re.findall(r"[A-Za-z0-9]+", folded)
    if not alphanumeric:
        raise ValueError("account_name_unavailable")
    if len(compact) <= 15:
        alias = "".join(alphanumeric).casefold()
    else:
        alias = "".join(word[0] for word in alphanumeric).casefold()
    if not alias:
        raise ValueError("primary_user_alias_unavailable")
    return display_name, alias


def ce_only_names(account_name: str) -> CeOnlyNames:
    """Derive the owner-approved CE-only tenant name and Pentera alias."""
    display_name, alias = _account_display_name_and_alias(account_name)
    return CeOnlyNames(display_name + " - CE Only", alias)


def surface_names(account_name: str) -> CeOnlyNames:
    """Surface-only tenant name (the account name, trailing periods removed,
    no suffix) and the same Pentera alias rule as the CE-only route."""
    display_name, alias = _account_display_name_and_alias(account_name)
    return CeOnlyNames(display_name, alias)


def one_email_domain(value: object) -> str | None:
    """Return exactly one valid CE domain; no normalization expands its scope."""
    if not isinstance(value, str):
        return None
    # One leading "@" (Salesforce "@example.com") is stripped; nothing else is normalised.
    domains = [item.removeprefix("@").casefold() for item in re.split(r"[,;\s]+", value.strip()) if item]
    if len(domains) != 1:
        return None
    domain = domains[0]
    pattern = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+"
    return domain if re.fullmatch(pattern, domain) else None


def ce_email_domains(value: object) -> tuple[str, ...] | None:
    """Every CE-only email domain, normalised (owner 2026-11-03, CO-0814 "seidor.com seidor.es"): split on spaces, commas and
    semicolons, one leading "@" stripped, lower case, repeats dropped, Salesforce order kept. None when there is none or any
    item is not a valid domain (never a partial list). The first is the primary domain."""
    if not isinstance(value, str):
        return None
    items = [item for item in re.split(r"[,;\s]+", value.strip()) if item]
    found = [one_email_domain(item) for item in items]
    if not found or any(domain is None for domain in found):
        return None
    return tuple(dict.fromkeys(found))


def ce_scanned_domains(source: Any) -> tuple[str, ...]:
    """The CE-only Leaked Credentials scanned domains of a fill source: all its email domains (primary first)."""
    return tuple(getattr(source, "email_domains", ()) or ()) or (source.email_domain,)


class SalesforceUnavailableInVmMode(OSError, RuntimeError):
    """The VM has no Salesforce connection (docs/41): handled like a missing CLI by every caller (fail closed)."""


def sf_command() -> str:
    if os.environ.get("SURFACE_ONBOARDING_RUNTIME", "desktop").casefold() == "vm":
        raise SalesforceUnavailableInVmMode("salesforce_cli_unavailable_in_vm_mode")
    return os.environ.get("SURFACE_SF_CLI", "sf.cmd" if os.name == "nt" else "sf")


def sf_target_org() -> str:
    """The Salesforce CLI alias every runner read is pinned to (the dashboard's alias).

    Since 2026-10-03 the dashboard no longer sets a global default org, so an
    unpinned read finds no org (every validation sweep failed that way).
    """
    alias = os.environ.get("SURFACE_SF_TARGET_ORG", "surface-onboarding")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", alias):
        raise RuntimeError("invalid_salesforce_target_org")
    return alias


def source_for_fill(reference: str) -> tuple[str, str, str, str, str]:
    """Fresh, fixed-field source read; retain values only in this process.

    For a Credential Exposure the Primary Domain is the single Email Domains
    value; Main_Domain__c is not required and is not used.
    """
    if not REFERENCE.fullmatch(reference):
        raise RuntimeError("invalid_co_reference")
    query = (
        "SELECT Name, LastModifiedDate, Account_Name__c, "
        "Email_Domains__c FROM Customer_Onboarding__c WHERE Name = '" + reference + "' LIMIT 2"
    )
    try:
        # Decode CLI output as UTF-8 (the --json contract) rather than the
        # locale code page; cp1252 cannot decode UTF-8 continuation bytes and
        # would otherwise leave completed.stdout as None and fail the read.
        completed = subprocess.run([sf_command(), "data", "query", "--query", query, "--json",
                                    "--target-org", sf_target_org()],
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                                   timeout=45, check=False)
        if completed.stdout is None:
            raise ValueError()
        payload = json.loads(completed.stdout)
        rows = payload["result"]["records"]
        if completed.returncode or payload["status"] != 0 or not isinstance(rows, list) or len(rows) != 1:
            raise ValueError()
        row = rows[0]
        if not isinstance(row, dict) or row.get("Name") != reference:
            raise ValueError()
        revision, account = row.get("LastModifiedDate"), row.get("Account_Name__c")
        email_domain = one_email_domain(row.get("Email_Domains__c"))
        if not all(isinstance(value, str) and value.strip() for value in (revision, account, email_domain)):
            raise ValueError()
        # CE-only: the Primary Domain is the single Email Domains value.
        return revision, account, email_domain, email_domain, ce_only_names(account).tenant_name
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise RuntimeError("salesforce_fill_source_unavailable") from exc


def _sf_records(query: str) -> list[Any]:
    """The records of one read-only query: read now, or begun moments ago by this same start (``read_ahead``)."""
    return read_ahead.get(("sf_records", query), lambda: _sf_records_now(query))


def _sf_records_now(query: str) -> list[Any]:
    """Run one read-only sf query and return its records, failing closed.

    A timeout (subprocess.TimeoutExpired is not an OSError) becomes a
    ValueError, so every caller reports its normal "source unavailable" code
    instead of crashing the run (review item 4, 2026-10-01).
    """
    try:
        completed = subprocess.run(
            [sf_command(), "data", "query", "--query", query, "--json", "--target-org", sf_target_org()],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", timeout=60, check=False,
        )
    except subprocess.SubprocessError as exc:
        raise ValueError("salesforce_cli_timeout") from exc
    except RuntimeError as exc:  # an invalid alias setting: a normal "source unavailable"
        raise ValueError("invalid_salesforce_target_org") from exc
    if completed.stdout is None:
        raise ValueError()
    payload = json.loads(completed.stdout)
    records = payload["result"]["records"]
    if completed.returncode or payload["status"] != 0 or not isinstance(records, list):
        raise ValueError()
    return records


# The fixed source reads, each written once: a start begins the independent ones together (``read_ahead``), and the check that needs one
# asks for exactly the same text.
def _ce_co_query(reference: str) -> str:
    return (
        "SELECT Name, LastModifiedDate, Account__c, Account_Name__c, "
        "Email_Domains__c, Account_Country__c, Onboarding_Product__c, Onboarding_Type__c, Account_UUID__c, "
        "Surface_Tenant_Region__c, Onboarding_Comments__c "
        "FROM Customer_Onboarding__c WHERE Name = '" + reference + "' LIMIT 2")


def _surface_co_query(reference: str) -> str:
    return (
        "SELECT Name, LastModifiedDate, Account__c, Account_Name__c, Account_Country__c, "
        "Main_Domain__c, Alternate_Domains__c, Onboarding_Product__c, Onboarding_Type__c, Surface_Account_ID__c, "
        "Account_UUID__c, Onboarding_Approval_Status__c, Surface_Tenant_Region__c, Account__r.Delivery_Engineer__r.Name "
        "FROM Customer_Onboarding__c WHERE Name = '" + reference + "' LIMIT 2")


def _case3_co_query(reference: str) -> str:
    return (
        "SELECT Name, LastModifiedDate, Account__c, Account_Name__c, Account_Country__c, "
        "Main_Domain__c, Alternate_Domains__c, Email_Domains__c, Onboarding_Product__c, Onboarding_Type__c, "
        "Surface_Account_ID__c, Account_UUID__c, Onboarding_Approval_Status__c, Surface_Tenant_Region__c, "
        "Account__r.Delivery_Engineer__r.Name, Onboarding_Comments__c "
        "FROM Customer_Onboarding__c WHERE Name = '" + reference + "' LIMIT 2")


def _dealhub_query(account_id: str) -> str:
    return ("SELECT Product_Full_Name__c, DealHub_Status__c, DealHub_Subscription_Start_Date__c, "
            "DealHub_Subscription_End_Date__c, DealHub_Opportunity__c FROM DealHub_Subscription__c "
            "WHERE DealHub_Account__c = '" + account_id + "' LIMIT 100")


def _identity_query(reference: str) -> str:
    return ("SELECT Name, Account_Name__c, Main_Domain__c, Alternate_Domains__c, Email_Domains__c, Account_UUID__c, "
            "Surface_Tenant_Region__c, Onboarding_Product__c, Onboarding_Type__c FROM Customer_Onboarding__c "
            "WHERE Name = '" + reference + "' LIMIT 2")


ORG_ID_QUERY = "SELECT Id FROM Organization LIMIT 1"
READ_AHEAD_ACCOUNT_ENV = "SURFACE_ONBOARDING_PRODUCTION_READ_AHEAD_ACCOUNT"  # which DealHub read to begin early; the run uses the account of its own CO read


def begin_source_reads(route: Any, reference: str, account_id: Any) -> None:
    """Begin the CO and DealHub reads of ``route`` (nothing for a route or reference it does not know)."""
    query = {CE_ENGINE: _ce_co_query, SURFACE_ENGINE: _surface_co_query, CASE3_ENGINE: _case3_co_query}.get(route)
    if query is None or not REFERENCE.fullmatch(reference):
        return
    queries = [query(reference)]
    if isinstance(account_id, str) and re.fullmatch(r"[A-Za-z0-9]{15,18}", account_id):
        queries.append(_dealhub_query(account_id))
    for text in queries:
        read_ahead.start(("sf_records", text), functools.partial(_sf_records, text))


def _parse_subscription_date(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None


def select_ce_subscription(rows: list[Any], *, prefer_latest: bool = False, active_only: bool = False,
                           pending_if_no_active: bool = False) -> tuple[date, date]:
    """Select the CE license subscription dates, failing closed.

    Uses "Pentera Core Plus ..." baseline rows of any tier (Commercial,
    Enterprise, ...; all include CE); "Bulk"/"Additional" rows never match.
    Every matching row must carry parseable dates with end after
    start, and all matching rows must agree on the same (start, end) pair.

    Review item 20 (2026-10-06): a row whose DealHub_Status__c is Expired /
    Cancelled / Inactive is ignored, so an expired term next to an active
    Core Plus term is no longer ambiguous (rows without a status key keep
    the old behaviour). ``prefer_latest`` (renewals: the old active term and
    the new pending term coexist) keeps only the rows with the latest start.

    ``pending_if_no_active`` (owner decision 2026-10-29, CO-0801 early activation on a CSM request): with ``active_only``,
    when NO Active Core Plus row exists, the Pending Core Plus rows are used instead; they must agree on one term.
    """
    matches: list[tuple[date, date]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        product = row.get("Product_Full_Name__c")
        if not isinstance(product, str):
            continue
        # Owner decision 2026-10-08 (Guru "Surface License Tiers Breakdown": CE depends on Core Plus for
        # every tier): any "Pentera Core Plus ..." baseline row (Commercial, Enterprise, ...) carries CE.
        # "Bulk"/"Additional" rows never do (is_core_plus_baseline_row excludes them).
        if not is_core_plus_baseline_row(product):
            continue
        if "DealHub_Status__c" in row and _row_status(row) in _INACTIVE_STATUSES:
            continue
        if active_only and "DealHub_Status__c" in row and _row_status(row) != "active":
            continue  # CE-only New (owner decision 2026-10-23): only the Active row, as the CO's DealHub Subscriptions list shows
        start = _parse_subscription_date(row.get("DealHub_Subscription_Start_Date__c"))
        end = _parse_subscription_date(row.get("DealHub_Subscription_End_Date__c"))
        if start is None or end is None or end <= start:
            raise RuntimeError("ce_subscription_ambiguous")
        matches.append((start, end))
    if not matches and active_only and pending_if_no_active:
        return select_ce_subscription([row for row in rows if isinstance(row, dict) and _row_status(row) == "pending"])
    if not matches:
        raise RuntimeError("ce_subscription_unavailable")
    if prefer_latest:
        latest = max(pair[0] for pair in matches)
        matches = [pair for pair in matches if pair[0] == latest]
    if any(pair != matches[0] for pair in matches[1:]):
        raise RuntimeError("ce_subscription_ambiguous")
    return matches[0]


_OPPORTUNITY_ID = re.compile(r"[A-Za-z0-9]{15,18}")


def select_upsell_ce_subscription(rows: list[Any], comment_range: tuple[date, date] | None, *,
                                  active_only: bool = False) -> tuple[date, date]:
    """The CE term of a co-termed mid-term upsell, failing closed (owner rule 2026-12-09, CO-0883).

    Only used after ``select_ce_subscription`` found Core Plus baseline rows that disagree. Guru "Dealhub How-to: Existing
    Business", Use Case #2: a mid-term upsell (an add-on for Credential Exposure, Surface or Core) is a new deal co-termed
    with the Core end date that lists the FINAL quantities, so it replaces the earlier deal. The rows are grouped by deal
    (``DealHub_Opportunity__c``) and the term is the upsell deal's when:

    * there are at least two deals, each with exactly one Core Plus term, and every row has a valid deal id and dates;
    * all deals end on the same day (co-termed);
    * exactly one deal starts last (the upsell);
    * its term equals the Onboarding Comments range the approval was based on (``comment_range``).

    Anything else stays ``ce_subscription_ambiguous``. Row filtering matches ``select_ce_subscription``.
    """
    if comment_range is None:
        raise RuntimeError("ce_subscription_ambiguous")
    deals: dict[str, set[tuple[date, date]]] = {}
    for row in rows:
        if not isinstance(row, dict) or not is_core_plus_baseline_row(row.get("Product_Full_Name__c")):
            continue
        if "DealHub_Status__c" in row and _row_status(row) in _INACTIVE_STATUSES:
            continue
        if active_only and "DealHub_Status__c" in row and _row_status(row) != "active":
            continue
        start = _parse_subscription_date(row.get("DealHub_Subscription_Start_Date__c"))
        end = _parse_subscription_date(row.get("DealHub_Subscription_End_Date__c"))
        deal = row.get("DealHub_Opportunity__c")
        if start is None or end is None or end <= start or not isinstance(deal, str) or not _OPPORTUNITY_ID.fullmatch(deal):
            raise RuntimeError("ce_subscription_ambiguous")
        deals.setdefault(deal, set()).add((start, end))
    if len(deals) < 2 or any(len(terms) != 1 for terms in deals.values()):
        raise RuntimeError("ce_subscription_ambiguous")
    terms = [next(iter(terms)) for terms in deals.values()]
    if len({end for _start, end in terms}) != 1:
        raise RuntimeError("ce_subscription_ambiguous")  # not co-termed: a real conflict
    latest = max(start for start, _end in terms)
    upsell = [term for term in terms if term[0] == latest]
    if len(upsell) != 1 or upsell[0] != comment_range:
        raise RuntimeError("ce_subscription_ambiguous")
    return upsell[0]


def _comment_range(comments: Any) -> tuple[date, date] | None:
    """The single Onboarding Comments date range (phase1 extractor), or None when missing, several or invalid."""
    from phase1_validator.onboarding_comment_dates import extract_dealhub_dates

    found = extract_dealhub_dates(comments)
    if found.get("result") != "dealhub_dates_extracted":
        return None
    return date.fromisoformat(str(found["dealhub_start_date"])), date.fromisoformat(str(found["dealhub_end_date"]))


def _add_one_year(value: date) -> date:
    try:
        return value.replace(year=value.year + 1)
    except ValueError:  # February 29
        return value.replace(year=value.year + 1, day=28)


def ce_license_dates(subscription_start: date, subscription_end: date) -> tuple[date, date]:
    """CE license dates per the owner rule of 2026-10-19 (replaces the 2026-09-25 one-year rule).

    startDate is the Core Plus subscription start; expirationDate is the Core Plus subscription END. CO-0798 (a 3-year
    deal, 2026-06-22 - 2029-06-21) was entered with the old one-year expiry 2027-06-21 and corrected by hand.
    (Future renewal rule: a CE renewal never modifies the start date.)
    """
    return subscription_start, subscription_end


def annual_license_dates(subscription_start: date, subscription_end: date) -> tuple[date, date]:
    """Surface-only and Case 3 licence dates. Owner decision 2026-10-20: the expiration is the subscription END for every
    onboarding (the same rule as CE-only since 2026-10-19); the one-year rule of 2026-09-25 is retired. The name is kept
    because the Surface routes still call it."""
    return subscription_start, subscription_end


def _run_day() -> date:
    """The local calendar day of this attended run (patched in tests)."""
    return date.today()


def ce_run_license_dates(subscription_start: date, subscription_end: date,
                         run_day: date | None = None) -> tuple[date, date]:
    """License dates entered for an attended Development run.

    Owner decision 2026-09-29: Leonardo Development refuses a start date after
    the current day, so the license starts on the day the onboarding runs.
    The expiration keeps the contract rule (ce_license_dates). Raises
    ValueError ("ce_license_dates_unavailable") when that expiration is not
    after the run day, so the run stops before any browser work.
    """
    return _run_dates(ce_license_dates, subscription_start, subscription_end, run_day)


def annual_run_license_dates(subscription_start: date, subscription_end: date,
                             run_day: date | None = None) -> tuple[date, date]:
    """``ce_run_license_dates`` with the one-year rule (Surface-only and Case 3)."""
    return _run_dates(annual_license_dates, subscription_start, subscription_end, run_day)


def _run_dates(rule: Any, subscription_start: date, subscription_end: date, run_day: date | None) -> tuple[date, date]:
    day = run_day or _run_day()
    _contract_start, expiration = rule(subscription_start, subscription_end)
    if expiration <= day:
        raise ValueError("ce_license_dates_unavailable")
    return day, expiration


@dataclass(frozen=True, slots=True)
class CeFillSource:
    reference: str
    source_revision: str
    account_id: str
    account_name: str
    email_domain: str
    country: str
    subscription_start: date
    subscription_end: date
    tenant_name: str
    primary_user_alias: str
    # True when Account_UUID__c already holds a value (pre-create gate).
    salesforce_id_present: bool = False
    # The CO's Account_UUID__c text, kept only for the read-only production readback comparison (never printed,
    # never in a repr, never part of equality).
    salesforce_account_uuid: str = field(default="", repr=False, compare=False)
    # Every normalised email domain, primary first (owner 2026-11-03, CO-0814); empty means just ``email_domain``.
    email_domains: tuple[str, ...] = ()
    # Surface_Tenant_Region__c as read (owner 2026-11-04: blank means EU; the production create covers EU only).
    tenant_region: str = field(default="", compare=False)


class RouteMismatch(RuntimeError):
    """The CO is not a new Credential Exposure onboarding; nothing may run."""

    def __init__(self) -> None:
        super().__init__("ce_route_mismatch")


def ce_fill_source(reference: str, early_activation: bool = False) -> CeFillSource:
    """Fresh, fixed-field CE fill source read (CO + DealHub subscription).

    Fails closed (RuntimeError) on any missing or ambiguous value: the CO
    must be a single row with a valid account id, account name, country,
    and one valid email domain, and the account must carry an unambiguous
    Pentera Core Plus Commercial subscription.
    """
    if not REFERENCE.fullmatch(reference):
        raise RuntimeError("invalid_co_reference")
    try:
        rows = _sf_records(_ce_co_query(reference))
        if len(rows) != 1 or not isinstance(rows[0], dict) or rows[0].get("Name") != reference:
            raise ValueError()
        row = rows[0]
        # Route gate: this runner creates CE-only tenants, so the CO must be
        # exactly a new Credential Exposure onboarding (2026-09-29 audit: the
        # route was previously inferred from the email-domain count alone).
        if (row.get("Onboarding_Product__c") != CE_ROUTE_PRODUCT
                or row.get("Onboarding_Type__c") != CE_ROUTE_TYPE):
            raise RouteMismatch()
        revision = row.get("LastModifiedDate")
        account_id = row.get("Account__c")
        account_name = row.get("Account_Name__c")
        country = row.get("Account_Country__c")
        if not isinstance(revision, str) or not revision:
            raise ValueError()
        if not isinstance(account_id, str) or not re.fullmatch(r"[A-Za-z0-9]{15,18}", account_id):
            raise ValueError()
        if not isinstance(account_name, str) or not " ".join(account_name.split()):
            raise ValueError()
        if not isinstance(country, str) or not " ".join(country.split()):
            raise ValueError()
        domains = ce_email_domains(row.get("Email_Domains__c"))
        if domains is None:
            raise ValueError()
        email_domain = domains[0]
        names = ce_only_names(account_name)
        subscription_rows = _sf_records(_dealhub_query(account_id))
        try:
            subscription_start, subscription_end = select_ce_subscription(
                subscription_rows, active_only=True, pending_if_no_active=early_activation is True)
        except RuntimeError as error:  # a co-termed mid-term upsell (owner rule 2026-12-09, CO-0883), else still ambiguous
            if str(error) != "ce_subscription_ambiguous":
                raise
            subscription_start, subscription_end = select_upsell_ce_subscription(
                subscription_rows, _comment_range(row.get("Onboarding_Comments__c")), active_only=True)
        return CeFillSource(
            reference, revision, account_id, " ".join(account_name.split()),
            email_domain, " ".join(country.split()),
            subscription_start, subscription_end,
            names.tenant_name, names.primary_user_alias,
            salesforce_id_present=bool((row.get("Account_UUID__c") or "").strip()),
            salesforce_account_uuid=(row.get("Account_UUID__c") or "").strip()
            if isinstance(row.get("Account_UUID__c"), str) else "", email_domains=domains,
            tenant_region=row.get("Surface_Tenant_Region__c") if isinstance(row.get("Surface_Tenant_Region__c"), str) else "")
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise RuntimeError("salesforce_fill_source_unavailable") from exc


def build_ce_only_fill(source: CeFillSource, run_day: date | None = None) -> dict[str, Any]:
    """Build the full CE-only Add Account fill plan from one fresh source read.

    The contract (owner-confirmed 2026-09-25, per the CO-0702 creation HAR):
    company name "<Account> - CE Only", customer type, the single Email
    Domains value as primary domain, pentera.io user email domain, Milton
    Stevenson as primary user with the lowercase-alias organization email,
    the Salesforce country, no account scan, weekly leaked-credentials scan
    on the primary domain, a prepaid annual subscription with 1/1/1
    quantities and the CE license date rule, tenant MFA required (owner
    decision 2026-09-29, matching the CO-0702 manual creation HAR and the
    Leonardo default), and every feature toggle off except Leaked
    Credentials, Provisioning, and Subdomains.
    """
    start, end = ce_run_license_dates(source.subscription_start, source.subscription_end, run_day)
    return {
        "texts": {
            "Company name": source.tenant_name,
            "Company primary domain": source.email_domain,
            "User email domains  (Comma Separated Values)": CE_USER_EMAIL_DOMAIN,
            "First name": CE_PRIMARY_USER_FIRST_NAME,
            "Last name": CE_PRIMARY_USER_LAST_NAME,
            "Organization Email": (
                f"{CE_PRIMARY_USER_EMAIL_LOCAL}+{source.primary_user_alias}@{CE_USER_EMAIL_DOMAIN}"),
            # Every email domain, comma separated (owner 2026-11-03, CO-0814: "seidor.com, seidor.es").
            "Leaked Credentials scanned domains (Comma Separated Values)": ", ".join(ce_scanned_domains(source)),
            **CE_LICENSE_QUANTITIES,
        },
        "selects": {
            "Account Type": "Customer",
            "Country": source.country,
            "Scanning interval": "None",
            "Leaked Credentials scanning interval": "Weekly",
            "Type": "Prepaid annual subscription",
        },
        "checkboxes": {
            "mfaRequired": True,
            # Owner decision 2026-11-13 (CO-0839): CE-only starts its scan when the tenant is created ("Scan now" ON; the control
            # exists because Scanning interval is None).
            "scan_now": True,
            **{key: False for key in ADVANCED_TOGGLES_OFF},
            "notificationsAllowed": False,
            "multipleUsersAllowed": False,
            "apiAccessAllowed": False,
            "phishingEnabled": False,
            "leakedCredentialsAllowed": True,
            "provisioningEnabled": True,
            "subDomainsNumberAllowed": True,
        },
        "license_start": start,
        "license_end": end,
    }


# --- Surface-only route (Case 1, engine case_1_new_surface_only) -------------
# Owner decisions 2026-09-29 (operator), per the Guru card "Surface Customer
# Onboarding - New Surface Account Only" (docs/37_CASE1_SURFACE_ONLY_GURU_NOTES).
CE_ENGINE = "case_2_new_ce_only"
SURFACE_ENGINE = "case_1_new_surface_only"
SURFACE_ROUTE_PRODUCT = "Surface"
SURFACE_ROUTE_TYPE = "New Product Onboarding"
# Engine values a runner-state record may carry in its optional "route" key.
RUNNER_STATE_ROUTES = frozenset({CE_ENGINE, SURFACE_ENGINE, "case_3_combined_baseline",
                                 "case_4_renew_surface_new_ce", "case_5_renew_ce_new_surface", "case_6_renew_both"})
# Renewal runs (owner decision 2026-10-07) share the runner state. A run that may have written to Leonardo
# Development carries "uncertain": the apply step ("renewal_write") or the mirror create ("mirror_create").
RENEWAL_UNCERTAIN_STAGES = ("renewal_write", "mirror_create")
RUNNER_SETTLED_VALUES = ("no_tenant", "not_applied")
# Core Plus detection lives behind is_core_plus_baseline_row so the rule can
# change in one place: any "Pentera Core Plus ..." baseline row (Commercial,
# Enterprise, any tier); "Bulk"/"Additional" rows are add-ons of a Core Plus
# baseline and are ignored. Owner decision 2026-09-29: on an exact Surface /
# New Product Onboarding CO a Core Plus row does NOT block; the Surface-only
# tenant is created (Leaked Credentials OFF) and the dashboard reminds the
# operator to enable Credential Exposure later.
CORE_PLUS_PRODUCT_PREFIX = "Pentera Core Plus"
CORE_PLUS_ADDON_MARKERS = ("bulk", "additional")
# A Surface baseline/add-on row counts when Active, or when Pending and its
# subscription starts within this many days of the run day. Other statuses
# (Expired, later-starting Pending, ...) are ignored.
SURFACE_PENDING_START_WINDOW_DAYS = 14
# Owner decision 2026-10-04: an Approved CO (Onboarding_Approval_Status__c =
# "Approved", the team's review) counts a Pending baseline whatever its start
# date (CO-0757 started Nov 3, 30 days out). Not Approved keeps the window.
APPROVED_STATUS = "Approved"
# Owner decision 2026-10-04 on timing: in production a tenant is onboarded 2 days
# before the subscription starts, unless the CSM asks for immediate onboarding
# (force option). Leonardo Development onboards immediately, for manual checks.
ONBOARD_DAYS_BEFORE_START = 2


def earliest_onboarding_day(subscription_start: date) -> date:
    return subscription_start - timedelta(days=ONBOARD_DAYS_BEFORE_START)


def onboarding_allowed_now(subscription_start: date, run_day: date, *, environment: str = "dev",
                           csm_immediate: bool = False) -> bool:
    """Development: always. Production: from 2 days before the start, or earlier on a CSM request."""
    if environment == "dev" or csm_immediate:
        return True
    return run_day >= earliest_onboarding_day(subscription_start)
SURFACE_LICENSE_ASSETS = "10000"
SURFACE_LICENSE_DOMAINS = "10000"  # owner 2026-10-21: Surface creates type 10000 domains; subdomains stay the licence (baseline + add-ons)
RENEWAL_CASE5_ENGINE = "case_5_renew_ce_new_surface"
SURFACE_MAX_SCAN_DURATION_LABEL = "Maximum scan Duration (hours)"
SURFACE_MAX_SCAN_DURATION_HOURS = "90"
ALTERNATE_DOMAINS_LABEL = "Alternate Domains (Comma Separated Values)"
SUBDOMAINS_LABEL = "SubDomains (Comma Separated Values)"
NETWORKS_LABEL = "Networks (Comma Separated Values)"
USER_EMAIL_DOMAINS_LABEL = "User email domains  (Comma Separated Values)"
# The Operator Account control is a react-select text input (2026-09-24 form
# inventory: placeholder "Select Operator Accounts"). Development has no
# operator mapping, so it must stay empty (owner decision: Dev skip).
OPERATOR_ACCOUNT_INPUT_SELECTOR = 'input[placeholder="Select Operator Accounts"]'
# Surface advanced-option profile (Guru card; MAS for subdomains and Web Agent
# are disabled by the form and left untouched).
SURFACE_ADVANCED_TOGGLES = {
    "automatedDiscoveryEnabled": False,
    "subDomainsReconEnabled": True,
    "webDictionaryBruteForceEnabled": True,
    "webDorkingEnabled": False,
    "fullNucleiScanEnabled": True,
    "authenticatedTestingEnabled": False,
    "staticOutboundIpEnabled": False,
    "aiEnabled": False,
    "multipleAttackStacksEnabled": False,
}


class SurfaceSourceError(RuntimeError):
    """A stable, value-free Surface source result code (fail closed)."""


def is_core_plus_baseline_row(product: object) -> bool:
    """True for a "Pentera Core Plus ..." baseline row (CE purchased on the account)."""
    if not isinstance(product, str):
        return False
    name = " ".join(product.split()).casefold()
    return (name.startswith(CORE_PLUS_PRODUCT_PREFIX.casefold())
            and not any(marker in name for marker in CORE_PLUS_ADDON_MARKERS))


def _row_status(row: dict[str, Any]) -> str:
    status = row.get("DealHub_Status__c")
    return " ".join(status.split()).casefold() if isinstance(status, str) else ""


def _surface_row_counts(status: str, start: date | None, run_day: date, approved: bool = False) -> bool:
    """Owner rule: Active counts; Pending counts when it starts within the window, or at all once Approved."""
    if status == "active":
        return True
    if status == "pending":
        if start is None:
            return False
        return approved or start <= run_day + timedelta(days=SURFACE_PENDING_START_WINDOW_DAYS)
    return False


@dataclass(frozen=True, slots=True)
class SurfaceEntitlement:
    tier: str
    scanning_interval: str
    baseline_subdomains: int
    addon_subdomains: int
    product_domains: int | None
    subscription_start: date
    subscription_end: date
    core_plus_present: bool = False

    @property
    def licensed_subdomains(self) -> int:
        return self.baseline_subdomains + self.addon_subdomains


def select_surface_entitlement(rows: list[Any], run_day: date | None = None, *,
                               approved: bool = False) -> SurfaceEntitlement:
    """Select exactly one counted Surface baseline plus its subdomain add-ons.

    A Surface row counts when Active, or Pending with a start no later than
    run day + SURFACE_PENDING_START_WINDOW_DAYS; Expired and later Pending
    rows are ignored. A Core Plus baseline row (is_core_plus_baseline_row)
    that is not Expired never blocks: it only sets core_plus_present (CE is
    enabled later, separately). Fails closed (SurfaceSourceError) on: a
    product row without a name, or a Surface row without a status
    (surface_product_unrecognized / surface_subscription_invalid); an
    unrecognized "Pentera Surface" product; zero or several counted
    baselines (surface_baseline_unavailable / surface_baseline_ambiguous); a
    baseline without an approved tier (surface_tier_unknown); unparseable
    baseline dates (surface_subscription_invalid).
    """
    from phase1_validator.surface_source_readiness import classify_surface_product, surface_scanning_interval

    day = run_day or _run_day()
    baselines: list[tuple[Any, date, date]] = []
    addon_subdomains = 0
    core_plus_present = False
    for row in rows:
        if not isinstance(row, dict):
            raise SurfaceSourceError("surface_subscription_invalid")
        product = row.get("Product_Full_Name__c")
        if not isinstance(product, str) or not product.strip():
            raise SurfaceSourceError("surface_product_unrecognized")
        status = _row_status(row)
        start = _parse_subscription_date(row.get("DealHub_Subscription_Start_Date__c"))
        end = _parse_subscription_date(row.get("DealHub_Subscription_End_Date__c"))
        if is_core_plus_baseline_row(product):
            # Conservative: an unknown status still shows the (non-blocking)
            # "enable Credential Exposure later" reminder.
            if status not in ("expired", "cancelled", "canceled", "inactive"):
                core_plus_present = True
            continue
        classified = classify_surface_product(product)
        if classified is None:
            continue
        if classified.kind == "unrecognized":
            raise SurfaceSourceError("surface_product_unrecognized")
        if not status:
            raise SurfaceSourceError("surface_subscription_invalid")
        if not _surface_row_counts(status, start, day, approved):
            continue
        if classified.kind == "baseline":
            if start is None or end is None or end <= start:
                raise SurfaceSourceError("surface_subscription_invalid")
            baselines.append((classified, start, end))
        elif classified.kind == "subdomain_addon":
            addon_subdomains += classified.subdomains
    if not baselines:
        raise SurfaceSourceError("surface_baseline_unavailable")
    if len(baselines) != 1:
        raise SurfaceSourceError("surface_baseline_ambiguous")
    baseline, start, end = baselines[0]
    interval = surface_scanning_interval(baseline.tier)
    if interval is None:
        raise SurfaceSourceError("surface_tier_unknown")
    return SurfaceEntitlement(baseline.tier, interval, baseline.subdomains, addon_subdomains,
                              baseline.domains, start, end, core_plus_present)


_PSL: Any = None


def _public_suffix_list() -> Any:
    """The pinned Public Suffix List snapshot (loaded once; local file only)."""
    global _PSL
    if _PSL is None:
        from phase2_leonardo.intake import PublicSuffixList
        _PSL = PublicSuffixList()
    return _PSL


def classify_surface_domains(main_domain: object, alternate_domains: object) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """Return (main root, alternate roots, subdomains) with the shared normalizer.

    Main_Domain__c must be one valid registrable root (not a subdomain, not a
    public suffix, not a network). Alternate_Domains__c entries (comma,
    semicolon, or any whitespace separated) are split into alternate roots and
    subdomains; a duplicate of the main root is dropped. Networks/IPs are not
    supported in v1 (surface_networks_not_supported); wildcards and malformed
    entries fail closed (surface_domains_invalid).
    """
    from phase2_leonardo.intake import IntakeError, normalize_domain_candidate

    psl = _public_suffix_list()
    if not isinstance(main_domain, str) or not main_domain.strip():
        raise SurfaceSourceError("surface_main_domain_invalid")
    try:
        main = normalize_domain_candidate(main_domain, psl)
    except IntakeError as exc:
        raise SurfaceSourceError("surface_main_domain_invalid") from exc
    if main.kind != "root_domain":
        raise SurfaceSourceError("surface_main_domain_invalid")
    if alternate_domains is None:
        alternate_domains = ""
    if not isinstance(alternate_domains, str):
        raise SurfaceSourceError("surface_domains_invalid")
    roots: set[str] = set()
    subdomains: set[str] = set()
    for raw in (item.strip() for item in re.split(r"[,;\s]+", alternate_domains)):
        if not raw:
            continue
        try:
            candidate = normalize_domain_candidate(raw, psl)
        except IntakeError as exc:
            raise SurfaceSourceError("surface_domains_invalid") from exc
        if candidate.kind == "network":
            raise SurfaceSourceError("surface_networks_not_supported")
        if candidate.kind == "root_domain":
            if candidate.value != main.value:
                roots.add(candidate.value)
        elif candidate.kind == "subdomain":
            subdomains.add(candidate.value)
        else:
            raise SurfaceSourceError("surface_domains_invalid")
    return main.value, tuple(sorted(roots)), tuple(sorted(subdomains))


SURFACE_DOMAIN_SEPARATOR = ", "  # exactly what the tenant form fill joins with (build_surface_fill / mirror fill)


def _rejection_reason(raw: str, code: str) -> str:
    """A short, value-free reason for an alternate entry the shared normalizer refused."""
    if "*" in raw:
        return "wildcard"
    if "@" in raw:
        return "email"
    if "://" in raw:
        return "url"
    if code == "domain:public_suffix_not_registrable":
        return "public_suffix"
    return "malformed"


def format_surface_domains(main_domain: object, alternate_domains: object) -> dict[str, Any]:
    """Pure, never-raising preview of the domains the tenant form would receive.

    Uses the same normalizer and splitter as classify_surface_domains, so
    ``result`` always equals what the runner would decide. Nothing is read or
    written outside this process.
    """
    from phase2_leonardo.intake import IntakeError, normalize_domain_candidate

    psl = _public_suffix_list()
    try:
        _main, _roots, _subs = classify_surface_domains(main_domain, alternate_domains)
        result = "ok"
    except SurfaceSourceError as exc:
        result = str(exc)
    main: str | None = None
    main_error: str | None = None
    if isinstance(main_domain, str) and main_domain.strip():
        try:
            candidate = normalize_domain_candidate(main_domain, psl)
            if candidate.kind == "root_domain":
                main = candidate.value
        except IntakeError:
            pass
    if main is None:
        main_error = "surface_main_domain_invalid"
    notes: list[str] = []

    def note(code: str) -> None:
        if code not in notes:
            notes.append(code)

    roots: set[str] = set()
    subdomains: set[str] = set()
    rejected: list[dict[str, str]] = []
    text = alternate_domains if isinstance(alternate_domains, str) else ""
    if not isinstance(alternate_domains, (str, type(None))):
        rejected.append({"entry": "", "reason": "malformed"})
    parts = re.split(r"([,;\s]+)", text)
    for index in range(1, len(parts) - 1, 2):
        if (parts[index - 1] and parts[index + 1] and not re.search(r"[,;]", parts[index])
                and re.search(r"[ \t]", parts[index])):
            note("space_separated")
    seen: set[str] = set()
    for raw in (item for item in parts[0::2] if item):
        try:
            candidate = normalize_domain_candidate(raw, psl)
        except IntakeError as exc:
            rejected.append({"entry": raw, "reason": _rejection_reason(raw, exc.code)})
            continue
        if candidate.kind == "network":
            rejected.append({"entry": raw, "reason": "network"})
            continue
        if candidate.kind not in ("root_domain", "subdomain"):
            rejected.append({"entry": raw, "reason": "malformed"})
            continue
        if raw != raw.lower():
            note("lowercased")
        if "://" in raw:
            note("url_reduced_to_host")
        if raw.endswith("."):
            note("trailing_dot_removed")
        if raw.lower().startswith("www."):
            note("www_removed")
        if candidate.kind == "root_domain" and candidate.value == main:
            note("main_repeated")
            continue
        if candidate.value in seen:
            note("duplicate_removed")
            continue
        seen.add(candidate.value)
        (roots if candidate.kind == "root_domain" else subdomains).add(candidate.value)
    accepted = sorted((*roots, *subdomains))
    return {
        "main": main,
        "main_error": main_error,
        "alternate_domains": SURFACE_DOMAIN_SEPARATOR.join(sorted(roots)),
        "subdomains": SURFACE_DOMAIN_SEPARATOR.join(sorted(subdomains)),
        "rejected": rejected,
        "notes": notes,
        "salesforce_clean_value": SURFACE_DOMAIN_SEPARATOR.join(accepted) if accepted else None,
        "result": result,
    }


def run_domains_preview(reference: str) -> dict[str, Any]:
    """CLI: --co CO-XXXX --domains. One read-only Salesforce read; nothing persisted."""
    if not REFERENCE.fullmatch(reference):
        return {"result": "invalid_co_reference"}
    try:
        rows = _sf_records(
            "SELECT Name, Main_Domain__c, Alternate_Domains__c "
            "FROM Customer_Onboarding__c WHERE Name = '" + reference + "' LIMIT 2")
        if len(rows) != 1 or not isinstance(rows[0], dict) or rows[0].get("Name") != reference:
            raise ValueError()
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
        return {"result": "domains_source_unavailable"}
    row = rows[0]
    return {"co": reference, **format_surface_domains(row.get("Main_Domain__c"), row.get("Alternate_Domains__c"))}


@dataclass(frozen=True, slots=True)
class SurfaceFillSource:
    reference: str
    source_revision: str
    account_id: str
    account_name: str
    country: str
    main_domain: str
    alternate_domains: tuple[str, ...]
    subdomains: tuple[str, ...]
    entitlement: SurfaceEntitlement
    tenant_name: str
    primary_user_alias: str
    # True when Surface_Account_ID__c already holds a value (pre-create gate).
    salesforce_id_present: bool = False
    # True for an account name over 40 characters without an owner-confirmed short name (docs/60): the production dry run refuses it.
    tenant_name_unconfirmed: bool = field(default=False, repr=False, compare=False)
    # The Surface-only production create (owner request 2026-12-30, CO-0920) needs the same facts Case3FillSource carries: the CO's
    # own IDs (read-only readback comparison), the Account's Technical Advisor (operator) and the tenant region (blank = EU).
    salesforce_account_uuid: str = field(default="", repr=False, compare=False)
    salesforce_surface_account_id: str = field(default="", repr=False, compare=False)
    technical_advisor: str = field(default="", repr=False, compare=False)
    tenant_region: str = field(default="", compare=False)

    @property
    def listed_domains(self) -> int:
        """Domains the CO lists: 1 (main) + the alternate root domains."""
        return 1 + len(self.alternate_domains)

    @property
    def number_of_domains(self) -> int:
        """Owner rule 2026-09-30: the licensed subdomains (baseline + DealHub add-ons).

        Replaces the 2026-09-29 rule (1 + alternate roots). The listed domains
        must fit in it (surface_fill_source fails closed otherwise).
        """
        return self.entitlement.licensed_subdomains

    @property
    def subscription_start(self) -> date:
        return self.entitlement.subscription_start

    @property
    def subscription_end(self) -> date:
        return self.entitlement.subscription_end

    @property
    def core_plus_present(self) -> bool:
        return self.entitlement.core_plus_present


def surface_fill_source(reference: str, run_day: date | None = None) -> SurfaceFillSource:
    """Fresh, fixed-field Surface-only fill source read (CO + DealHub rows).

    The CO must be exactly Onboarding_Product__c "Surface" with
    Onboarding_Type__c "New Product Onboarding" (surface_route_mismatch).
    Fails closed with a stable SurfaceSourceError code on any missing,
    ambiguous, or unsupported value. Values stay in this process only.
    """
    if not REFERENCE.fullmatch(reference):
        raise RuntimeError("invalid_co_reference")
    try:
        rows = _sf_records(_surface_co_query(reference))
        if len(rows) != 1 or not isinstance(rows[0], dict) or rows[0].get("Name") != reference:
            raise ValueError()
        row = rows[0]
        if (row.get("Onboarding_Product__c") != SURFACE_ROUTE_PRODUCT
                or row.get("Onboarding_Type__c") != SURFACE_ROUTE_TYPE):
            raise SurfaceSourceError("surface_route_mismatch")
        source, _subscription_rows = _surface_source_from_row(reference, row, run_day)
        def text(name: str) -> str:
            return row[name].strip() if isinstance(row.get(name), str) else ""

        uuid, surface_id = text("Account_UUID__c"), text("Surface_Account_ID__c")
        # A CO that already holds either ID is never created again (as on Case 3; before 2026-12-30 only the Surface ID counted).
        return dataclasses.replace(
            source, salesforce_id_present=bool(uuid or surface_id), salesforce_account_uuid=uuid,
            salesforce_surface_account_id=surface_id, technical_advisor=_person_name(row),
            tenant_region=text("Surface_Tenant_Region__c"))
    except SurfaceSourceError:
        raise
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise SurfaceSourceError("surface_source_unavailable") from exc


def _surface_source_from_row(reference: str, row: dict[str, Any],
                             run_day: date | None = None) -> tuple[SurfaceFillSource, list[Any]]:
    """Validate one CO row and read its DealHub rows into a Surface source.

    Shared by the Surface-only and the combined (Case 3) routes; the caller
    checks the route and wraps errors. Returns the source and the DealHub rows.
    """
    revision = row.get("LastModifiedDate")
    account_id = row.get("Account__c")
    account_name = row.get("Account_Name__c")
    country = row.get("Account_Country__c")
    if not isinstance(revision, str) or not revision:
        raise ValueError()
    if not isinstance(account_id, str) or not re.fullmatch(r"[A-Za-z0-9]{15,18}", account_id):
        raise ValueError()
    if not isinstance(account_name, str) or not " ".join(account_name.split()):
        raise ValueError()
    if not isinstance(country, str) or not " ".join(country.split()):
        raise ValueError()
    main, roots, subdomains = classify_surface_domains(row.get("Main_Domain__c"), row.get("Alternate_Domains__c"))
    names = surface_names(account_name)
    resolved = tenant_name_decision.resolve(TENANT_NAMES_PATH, reference, names.tenant_name)
    subscription_rows = _sf_records(_dealhub_query(account_id))
    entitlement = select_surface_entitlement(subscription_rows, run_day,
                                             approved=row.get("Onboarding_Approval_Status__c") == APPROVED_STATUS)
    if 1 + len(roots) > entitlement.licensed_subdomains:
        raise SurfaceSourceError("surface_domains_exceed_license")
    return SurfaceFillSource(
        reference, revision, account_id, " ".join(account_name.split()), " ".join(country.split()),
        main, roots, subdomains, entitlement, resolved.name, names.primary_user_alias,
        tenant_name_unconfirmed=resolved.needs_confirmation), subscription_rows


# --- Combined route (Case 3, engine case_3_combined_baseline) ----------------
# Owner decisions 2026-10-01: Case 3 = the Surface-only contract plus the CE
# contract's Leaked Credentials, on one tenant. The term rule fails closed:
# the Surface and Core Plus (CE) expirations must agree (1a); LC scans the
# single CE email domain (2a); both Salesforce IDs are written (3a); the
# duplicate check also searches the CE email domain (4a).
CASE3_ENGINE = "case_3_combined_baseline"
CASE3_ROUTE_PRODUCT = "Surface & Credential Exposure"
CASE3_ROUTE_TYPE = "New Product Onboarding"


@dataclass(frozen=True)
class Case3FillSource:
    """Surface source plus the CE email domain and Core Plus term (in memory only)."""

    surface: SurfaceFillSource
    ce_email_domain: str
    ce_subscription_start: date
    ce_subscription_end: date
    salesforce_id_present: bool = False
    # The CO's Account_UUID__c text, kept only for the read-only production readback comparison (never printed, never in a repr,
    # never part of equality), as on CeFillSource.
    salesforce_account_uuid: str = field(default="", repr=False, compare=False)
    # The CO's Surface_Account_ID__c, for the same read-only readback comparison (never printed, never in a repr).
    salesforce_surface_account_id: str = field(default="", repr=False, compare=False)
    # The Account's "Technical Advisor" (Delivery_Engineer__c, a User lookup) name, shown on the dashboard only (owner 2026-10-21);
    # "" when absent or odd, never a guess.
    technical_advisor: str = field(default="", repr=False, compare=False)
    # Surface_Tenant_Region__c as read (owner 2026-11-04: blank means EU; the production create covers EU only).
    tenant_region: str = field(default="", compare=False)

    def __getattr__(self, name: str) -> Any:
        # Surface fields (reference, source_revision, tenant_name, ...) by delegation.
        if name == "surface":
            raise AttributeError(name)
        return getattr(self.surface, name)


# Set only by the dashboard: its per-CO display read of the source (2026-11-02, CO-0757: one Case 3 page read the same CO +
# DealHub three times). Outside a dashboard page build that read is fresh, so the create and every other caller are unchanged.
CASE3_SOURCE_READ: Any = None


def case3_fill_source(reference: str, run_day: date | None = None) -> Case3FillSource:
    """The Case 3 source of ``read_case3_fill_source``, through the dashboard's display read when one is set."""
    if CASE3_SOURCE_READ is not None and run_day is None:
        return CASE3_SOURCE_READ(reference)
    return read_case3_fill_source(reference, run_day)


def read_case3_fill_source(reference: str, run_day: date | None = None) -> Case3FillSource:
    """Fresh, fixed-field Case 3 source read (one CO read, one DealHub read).

    The CO must be exactly "Surface & Credential Exposure" / "New Product
    Onboarding" (case3_route_mismatch), carry exactly one valid CE email
    domain (case3_ce_email_domain_invalid), and have a Core Plus row
    (case3_core_plus_missing) with an unambiguous Core Plus Commercial term.
    """
    if not REFERENCE.fullmatch(reference):
        raise RuntimeError("invalid_co_reference")
    try:
        rows = _sf_records(_case3_co_query(reference))
        if len(rows) != 1 or not isinstance(rows[0], dict) or rows[0].get("Name") != reference:
            raise ValueError()
        row = rows[0]
        if (row.get("Onboarding_Product__c") != CASE3_ROUTE_PRODUCT
                or row.get("Onboarding_Type__c") != CASE3_ROUTE_TYPE):
            raise SurfaceSourceError("case3_route_mismatch")
        email_domain = one_email_domain(row.get("Email_Domains__c"))
        if email_domain is None:
            raise SurfaceSourceError("case3_ce_email_domain_invalid")
        surface, subscription_rows = _surface_source_from_row(reference, row, run_day)
        if not surface.entitlement.core_plus_present:
            raise SurfaceSourceError("case3_core_plus_missing")
        try:
            try:
                ce_start, ce_end = select_ce_subscription(subscription_rows)
            except RuntimeError as error:  # a co-termed mid-term upsell (owner rule 2026-12-09), else still ambiguous
                if isinstance(error, SurfaceSourceError) or str(error) != "ce_subscription_ambiguous":
                    raise
                ce_start, ce_end = select_upsell_ce_subscription(subscription_rows,
                                                                 _comment_range(row.get("Onboarding_Comments__c")))
        except SurfaceSourceError:
            raise
        except RuntimeError as error:
            raise SurfaceSourceError(str(error)) from error
        present = any((row.get(field) or "").strip() for field in ("Surface_Account_ID__c", "Account_UUID__c"))
        uuid = row.get("Account_UUID__c")
        return Case3FillSource(surface, email_domain, ce_start, ce_end, salesforce_id_present=present,
                               salesforce_account_uuid=uuid.strip() if isinstance(uuid, str) else "",
                               salesforce_surface_account_id=(row.get("Surface_Account_ID__c") or "").strip()
                               if isinstance(row.get("Surface_Account_ID__c"), str) else "",
                               technical_advisor=_person_name(row),
                               tenant_region=row.get("Surface_Tenant_Region__c")
                               if isinstance(row.get("Surface_Tenant_Region__c"), str) else "")
    except SurfaceSourceError:
        raise
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise SurfaceSourceError("case3_source_unavailable") from exc


def case3_term_problem(source: Case3FillSource, run_day: date | None = None) -> str | None:
    """Plain-language explanation when the Surface and Core Plus terms disagree, else None."""
    surface_start, surface_end = surface_run_license_dates(source.surface, run_day)
    ce_start, ce_end = annual_run_license_dates(source.ce_subscription_start, source.ce_subscription_end, run_day)
    if surface_end == ce_end:
        return None
    return (f"The Surface licence would end {surface_end.isoformat()} but the Core Plus (Credential Exposure) "
            f"licence would end {ce_end.isoformat()}. One tenant has one licence term, so this CO needs a "
            "manual review: correct the DealHub terms in Salesforce, or onboard it manually.")


def case3_license_dates(source: Case3FillSource, run_day: date | None = None) -> tuple[date, date]:
    """The shared licence dates; raises ValueError("case3_term_mismatch") when the terms disagree (1a)."""
    if case3_term_problem(source, run_day) is not None:
        raise ValueError("case3_term_mismatch")
    return surface_run_license_dates(source.surface, run_day)


def build_case3_fill(source: Case3FillSource, run_day: date | None = None) -> dict[str, Any]:
    """The Surface-only plan with Leaked Credentials ON for the CE email domain."""
    start, end = case3_license_dates(source, run_day)
    plan = build_surface_only_fill(source.surface, run_day)
    plan["texts"]["Leaked Credentials scanned domains (Comma Separated Values)"] = source.ce_email_domain
    plan["selects"]["Leaked Credentials scanning interval"] = "Weekly"
    plan["checkboxes"]["leakedCredentialsAllowed"] = True
    plan["checkboxes"]["apiAccessAllowed"] = True  # Core Plus is required on this route
    plan["license_start"], plan["license_end"] = start, end
    return plan


def case3_scope_summary(source: Case3FillSource, run_day: date | None = None) -> dict[str, Any]:
    """Surface scope summary plus the CE overlay (counts only)."""
    scope = surface_scope_summary(source.surface, run_day)
    start, end = case3_license_dates(source, run_day)
    scope.update({"license_start": start.isoformat(), "license_end": end.isoformat(),
                  "leaked_credentials_domains": 1, "leaked_credentials_interval": "Weekly"})
    return scope


def _op_note(reference: str, step: str, outcome: str, clock: Any) -> None:
    """One operator-edit milestone for the dashboard bar (owner request 2026-11-13); fixed words only; never raises."""
    from integration.onboarding import operator_edit_progress as op_progress

    try:
        run_progress.record_milestone(PROGRESS_PATH, reference, {"t": clock().strftime(PDR_STAMP), "step": step,
                                                                 "outcome": op_progress.safe_word(outcome)})
    except Exception:
        pass


def _pcr_technical_advisor(reference: str) -> str:
    """The CO Account's Technical Advisor name by one fixed read-only query ("" when absent, odd or unreadable; never a guess)."""
    if not REFERENCE.fullmatch(reference):
        return ""
    try:
        rows = _sf_records("SELECT Name, Account__r.Delivery_Engineer__r.Name FROM Customer_Onboarding__c WHERE Name = '"
                           + reference + "' LIMIT 2")
    except Exception:
        return ""
    if len(rows) != 1 or not isinstance(rows[0], dict) or rows[0].get("Name") != reference:
        return ""
    return _person_name(rows[0])


def _person_name(row: dict[str, Any]) -> str:
    """The Account's Technical Advisor name from a CO row ("" unless it is one short single-line text)."""
    account = row.get("Account__r")
    person = account.get("Delivery_Engineer__r") if isinstance(account, dict) else None
    name = person.get("Name") if isinstance(person, dict) else None
    if not isinstance(name, str) or re.search(r"[\x00-\x1f\x7f]", name):
        return ""
    name = " ".join(name.split())
    return name if 1 <= len(name) <= 80 else ""


def case3_values(reference: str, run_day: date | None = None) -> tuple[str, dict[str, Any]]:
    """(source revision, fill plan) of one Case 3 CO for the read-only "Add Account values" card.

    The same source read and plan the production dry run uses (``build_case3_fill``), so the card shows exactly the values the dry
    run typed and verified. Raises like ``case3_fill_source`` / ``build_case3_fill`` (stable value-free codes)."""
    source = case3_fill_source(reference)
    plan = build_case3_fill(source, run_day or _run_day())
    # Display only (the dry run uses the plain plan): the Technical Advisor and the full account name (the plan's Company name is the
    # owner-confirmed short name once there is one).
    return source.source_revision, {**plan, "technical_advisor": source.technical_advisor,
                                    "tenant_full_name": surface_names(source.account_name).tenant_name}


def surface_values(reference: str, run_day: date | None = None) -> tuple[str, dict[str, Any]]:
    """``case3_values`` for one Surface-only CO (owner request 2026-12-30, CO-0920): the plan the production create types, for the
    read-only "Add Account values" card. Raises the same stable value-free codes."""
    source = surface_fill_source(reference)
    plan = build_surface_only_fill(source, run_day or _run_day())
    return source.source_revision, {**plan, "technical_advisor": source.technical_advisor,
                                    "tenant_full_name": surface_names(source.account_name).tenant_name}


# --- Renewal plan (Cases 4-6), read-only, 2026-10-02 -------------------------
# Proposed rules pending owner answers (docs/38 Q1, Q3, Q7, Q10, Q11): only
# new-model rows (Surface Go/Prime + same-term add-ons, Core Plus) define the
# new term; legacy rows are listed as ignored; both expiration options are
# shown; the start date never changes (Renew card R4).
RENEWAL_CASES = {
    ("Surface & Credential Exposure", "Renewal of Existing Product"): ("case_6_renew_both", "Case 6 · renew Surface + CE", True, True),
    ("Surface & Credential Exposure", "Renewal of Surface + New Credential Exposure Module"):
        ("case_4_renew_surface_new_ce", "Case 4 · renew Surface + new CE", True, True),
    ("Surface & Credential Exposure", "Renewal of Credential Exposure Module + New Surface Product"):
        ("case_5_renew_ce_new_surface", "Case 5 · renew CE + new Surface", True, True),
    ("Surface", "Renewal of Existing Product"): ("surface_renewal", "Surface renewal (not one of the six cases, Q10)", True, False),
    ("Credential Exposure", "Renewal of Existing Product"): ("ce_renewal", "CE renewal (not one of the six cases, Q10)", False, True),
}
RENEWAL_NEW_MODEL_TIERS = frozenset({"go", "prime"})
RENEWAL_APPLY_WINDOW_DAYS = 14  # Guide G8: a renewal may be applied up to two weeks before it starts
# "Cancelled Reopened" (CO-0804, 2026-10-23): the superseded old row; the Active row is the term the CO page shows.
_INACTIVE_STATUSES = ("expired", "cancelled", "canceled", "inactive", "cancelled reopened")


def renewal_case(product: Any, onboarding_type: Any) -> tuple[str, str, bool, bool] | None:
    """(engine, label, renews Surface, renews CE) for a renewal CO, else None."""
    return RENEWAL_CASES.get((product, onboarding_type))


def _renewal_term(rows: list[dict[str, Any]], today: date) -> dict[str, Any]:
    start, end = rows[0]["start"], rows[0]["end"]
    annual = min(_add_one_year(start) - timedelta(days=1), end)
    apply_from = start - timedelta(days=RENEWAL_APPLY_WINDOW_DAYS)
    return {"products": [row["product"] for row in rows], "status": rows[0]["status"],
            "start": start.isoformat(), "end": end.isoformat(), "annual_expiration": annual.isoformat(),
            "apply_from": apply_from.isoformat(), "applicable_now": apply_from <= today}


def renewal_apply_window_blocks(env_name: Any, apply_from: Any, today: date) -> bool:
    """Guide G8 apply window (owner 2026-10-07): enforced for production only. Pure.

    "dev" never blocks (Dev mirrors may be renewed early for testing). A production environment ("prod",
    "production") blocks while ``today < apply_from``. Any other / unknown environment blocks (fail closed), and so
    does an unreadable ``apply_from`` for a non-dev environment. Dry runs never call this.
    """
    if env_name == "dev":
        return False
    if env_name not in ("prod", "production"):
        return True
    if isinstance(apply_from, str):
        try:
            apply_from = date.fromisoformat(apply_from)
        except ValueError:
            return True
    if not isinstance(apply_from, date) or isinstance(apply_from, datetime):
        return True
    return today < apply_from


def build_renewal_plan(product: Any, onboarding_type: Any, subscription_rows: list[Any],
                       today: date | None = None) -> dict[str, Any] | None:
    """Read-only renewal plan for one CO from its DealHub rows (pure; values are not stored).

    Returns None for a non-renewal CO. Blockers (never raised) explain why a
    term cannot be planned: no_new_surface_term, no_core_plus_term,
    surface_term_ambiguous, core_plus_term_ambiguous, terms_differ.
    """
    from phase1_validator.surface_source_readiness import classify_surface_product, surface_scanning_interval

    case = renewal_case(product, onboarding_type)
    if case is None:
        return None
    engine, label, renews_surface, renews_ce = case
    today = today or _run_day()
    baselines: list[dict[str, Any]] = []
    addons: list[dict[str, Any]] = []
    core_plus: list[dict[str, Any]] = []
    ce_domain_addons: list[dict[str, Any]] = []
    legacy: list[str] = []
    for raw in subscription_rows:
        if not isinstance(raw, dict):
            continue
        name = raw.get("Product_Full_Name__c")
        status = _row_status(raw)
        start = _parse_subscription_date(raw.get("DealHub_Subscription_Start_Date__c"))
        end = _parse_subscription_date(raw.get("DealHub_Subscription_End_Date__c"))
        if not isinstance(name, str) or status in _INACTIVE_STATUSES or start is None or end is None or end <= start:
            continue
        row = {"product": name, "status": status, "start": start, "end": end}
        if is_core_plus_baseline_row(name):
            core_plus.append(row)
            continue
        match = re.search(r"Credential Exposure - Additional (\d+) Email Domain", name)
        if match:
            ce_domain_addons.append(dict(row, count=int(match.group(1))))
            continue
        classified = classify_surface_product(name)
        if classified is None:
            continue
        if classified.kind == "baseline" and classified.tier in RENEWAL_NEW_MODEL_TIERS:
            baselines.append(dict(row, tier=classified.tier, subdomains=classified.subdomains))
        elif classified.kind == "subdomain_addon" and any(tier in name.casefold() for tier in ("surface go", "surface prime")):
            addons.append(dict(row, subdomains=classified.subdomains))
        else:
            legacy.append(name)  # older model, or an unrecognized legacy product (Q11)
    blockers: list[str] = []
    plan: dict[str, Any] = {"engine": engine, "label": label, "renews_surface": renews_surface, "renews_ce": renews_ce,
                            "legacy_ignored": legacy, "blockers": blockers}
    surface_term = ce_term = None
    if renews_surface:
        if not baselines:
            blockers.append("no_new_surface_term")
        else:
            latest = max(row["start"] for row in baselines)
            current = [row for row in baselines if row["start"] == latest]
            if len({(row["tier"], row["subdomains"], row["end"]) for row in current}) != 1:
                blockers.append("surface_term_ambiguous")
            else:
                surface_term = _renewal_term(current, today)
                term_addons = [row for row in addons if row["start"] == latest]
                subdomains = current[0]["subdomains"] + sum(row["subdomains"] for row in term_addons)
                surface_term.update({
                    "tier": current[0]["tier"], "scanning_interval": surface_scanning_interval(current[0]["tier"]),
                    "baseline_subdomains": current[0]["subdomains"],
                    "addon_subdomains": sum(row["subdomains"] for row in term_addons),
                    "addon_products": [row["product"] for row in term_addons],
                    "subdomains": subdomains, "domains": subdomains, "assets": int(SURFACE_LICENSE_ASSETS)})
    if renews_ce:
        if not core_plus:
            blockers.append("no_core_plus_term")
        else:
            latest = max(row["start"] for row in core_plus)
            current = [row for row in core_plus if row["start"] == latest]
            if len({row["end"] for row in current}) != 1:
                blockers.append("core_plus_term_ambiguous")
            else:
                ce_term = _renewal_term(current, today)
                extra = sum(row["count"] for row in ce_domain_addons if row["start"] == latest)
                ce_term.update({"leaked_credentials_interval": "Weekly", "ce_domains_included": 1,
                                "ce_domains_addon": extra})
    if surface_term and ce_term:
        same_annual = surface_term["annual_expiration"] == ce_term["annual_expiration"]
        same_end = surface_term["end"] == ce_term["end"]
        plan["terms_agree"] = {"annual": same_annual, "term_end": same_end}
        if not (same_annual and same_end):
            blockers.append("terms_differ")
    plan["surface_term"], plan["ce_term"] = surface_term, ce_term
    return plan


def surface_run_license_dates(source: SurfaceFillSource, run_day: date | None = None) -> tuple[date, date]:
    """Surface license dates: the one-year rule (start = run day; expiration =
    min(subscription start + 1 year - 1 day, subscription end)); CE-only uses the subscription end since 2026-10-19.

    Raises ValueError("surface_license_dates_unavailable") when that
    expiration is not after the run day.
    """
    try:
        return annual_run_license_dates(source.subscription_start, source.subscription_end, run_day)
    except ValueError as exc:
        raise ValueError("surface_license_dates_unavailable") from exc


# Open owner question (2026-09-29): the Guru tier card says API access
# "depends on Core Plus" while the Verified Case 1 card says API access ON.
# Until answered, API access stays ON; flip this constant to derive it from
# core_plus_present instead (one place).
SURFACE_API_ACCESS_REQUIRES_CORE_PLUS = False


def surface_api_access(source: SurfaceFillSource) -> bool:
    """apiAccessAllowed for the Surface route (see SURFACE_API_ACCESS_REQUIRES_CORE_PLUS)."""
    return source.core_plus_present if SURFACE_API_ACCESS_REQUIRES_CORE_PLUS else True


def surface_primary_user_email(source: SurfaceFillSource | CeFillSource) -> str:
    return f"{CE_PRIMARY_USER_EMAIL_LOCAL}+{source.primary_user_alias}@{CE_USER_EMAIL_DOMAIN}"


def build_surface_only_fill(source: SurfaceFillSource, run_day: date | None = None) -> dict[str, Any]:
    """Build the Surface-only Add Account fill plan (owner decisions 2026-09-29).

    Company name = account name (no suffix); Customer; main root as primary
    domain; alternate roots / subdomains as CSV when provided (verified empty
    otherwise); pentera.io user email domain; Networks, phone, job title
    verified empty; Salesforce country; Milton Stevenson with the shared alias
    rule; MFA ON; Operator Account verified empty (Dev skip); Scanning
    interval per tier; Scan now ON; Surface advanced profile with Maximum scan
    Duration 90 h; Notifications/Multiple users/API ON; Phishing and Leaked
    Credentials OFF (their interval/domains untouched); Provisioning and
    Subdomains ON; Prepaid annual subscription, 10000 assets, domains and
    subdomains both = baseline + add-on subdomains (owner rule 2026-09-30);
    CE date rule.
    """
    start, end = surface_run_license_dates(source, run_day)
    texts: dict[str, str] = {
        "Company name": source.tenant_name,
        "Company primary domain": source.main_domain,
    }
    blank_texts: list[str] = []
    for label, values in ((ALTERNATE_DOMAINS_LABEL, source.alternate_domains), (SUBDOMAINS_LABEL, source.subdomains)):
        if values:
            texts[label] = ", ".join(values)
        else:
            blank_texts.append(label)
    texts.update({
        USER_EMAIL_DOMAINS_LABEL: CE_USER_EMAIL_DOMAIN,
        "First name": CE_PRIMARY_USER_FIRST_NAME,
        "Last name": CE_PRIMARY_USER_LAST_NAME,
        "Organization Email": surface_primary_user_email(source),
        "Number of assets": SURFACE_LICENSE_ASSETS,
        "Number of domains": SURFACE_LICENSE_DOMAINS,
        "Number of subdomains": str(source.entitlement.licensed_subdomains),
    })
    blank_texts.extend((NETWORKS_LABEL, "Phone number", "Job title"))
    # Live form (2026-09-29 probe): the "Scan now" control exists only while
    # Scanning interval is None; a Weekly/Monthly schedule removes it. With a
    # schedule it is verified absent instead of being set.
    interval = source.entitlement.scanning_interval
    scan_now = {"scan_now": True} if interval == "None" else {}
    absent_checkboxes = () if scan_now else ("scan_now",)
    return {
        "texts": texts,
        "selects": {
            "Account Type": "Customer",
            "Country": source.country,
            "Scanning interval": interval,
            "Type": "Prepaid annual subscription",
        },
        "absent_checkboxes": absent_checkboxes,
        "checkboxes": {
            "mfaRequired": True,
            **scan_now,
            **SURFACE_ADVANCED_TOGGLES,
            "notificationsAllowed": True,
            "multipleUsersAllowed": True,
            "apiAccessAllowed": surface_api_access(source),
            "phishingEnabled": False,
            "leakedCredentialsAllowed": False,
            "provisioningEnabled": True,
            "subDomainsNumberAllowed": True,
        },
        "advanced_texts": {SURFACE_MAX_SCAN_DURATION_LABEL: SURFACE_MAX_SCAN_DURATION_HOURS},
        "blank_texts": tuple(blank_texts),
        "operator_account_empty": True,
        "license_start": start,
        "license_end": end,
    }


def surface_scope_summary(source: SurfaceFillSource, run_day: date | None = None) -> dict[str, Any]:
    """Counts-only scope summary for the dashboard's manual scope review."""
    from integration.onboarding.scope_policy import ScopeCounts, manual_review_reason

    entitlement = source.entitlement
    start, end = surface_run_license_dates(source, run_day)
    counts = ScopeCounts(root_domains=source.listed_domains, subdomains=len(source.subdomains),
                         licensed_domains=source.number_of_domains,
                         licensed_subdomains=entitlement.licensed_subdomains)
    return {
        "tier": entitlement.tier,
        "scanning_interval": entitlement.scanning_interval,
        "main_domains": 1,
        "alternate_root_domains": len(source.alternate_domains),
        "requested_subdomains": len(source.subdomains),
        "number_of_domains": source.number_of_domains,
        "baseline_subdomains": entitlement.baseline_subdomains,
        "addon_subdomains": entitlement.addon_subdomains,
        "licensed_subdomains": entitlement.licensed_subdomains,
        "product_domains": entitlement.product_domains,
        "assets": int(SURFACE_LICENSE_ASSETS),
        "license_start": start.isoformat(),
        "license_end": end.isoformat(),
        "large_scope": manual_review_reason(counts) is not None,
        "core_plus_present": entitlement.core_plus_present,
        # Timing rule (owner decision 2026-10-04); Development onboards immediately.
        "subscription_start": entitlement.subscription_start.isoformat(),
        "production_onboarding_day": earliest_onboarding_day(entitlement.subscription_start).isoformat(),
    }


@dataclass(frozen=True)
class RouteContract:
    """One attended route: how to read its source and build/verify its tenant."""

    engine: str
    load_source: Any  # (reference) -> source
    license_dates: Any  # (source, run_day | None) -> (start, end)
    build_fill: Any  # (source, run_day | None) -> fill plan
    primary_domain: Any  # (source) -> str
    redactions: Any  # (source) -> tuple[str, ...]
    allow_scan_started: bool

    extra_lookups: Any = None  # (source) -> tuple[(name, lookup, expected_domain), ...]
    # Review item 19: "create" (Add Account; the only mode _run accepts) or "edit" (renewals: edit one existing
    # tenant, identified by its captured Dev ids + name + domain; see run_renewal).
    mode: str = "create"

    def duplicate_lookups(self, source: Any) -> tuple[tuple[str, str], ...]:
        """Duplicate check: tenant name, then primary domain, then any route extras."""
        lookups = (("tenant_name", source.tenant_name), ("primary_domain", self.primary_domain(source)))
        extras = self.extra_lookups(source) if self.extra_lookups else ()
        return lookups + tuple((name, lookup) for name, lookup, _domain in extras)

    def lookup_domain(self, source: Any, lookup_name: str) -> str:
        """The domain a lookup's rows are compared against (the primary domain by default)."""
        for name, _lookup, domain in (self.extra_lookups(source) if self.extra_lookups else ()):
            if name == lookup_name:
                return domain
        return self.primary_domain(source)


def _ce_license_dates(source: CeFillSource, run_day: date | None = None) -> tuple[date, date]:
    return ce_run_license_dates(source.subscription_start, source.subscription_end, run_day)


# Module-level lookups (not bound functions) so tests can patch the source
# readers and plan builders by name.
CE_ROUTE = RouteContract(
    engine=CE_ENGINE,
    load_source=lambda reference: ce_fill_source(reference),
    license_dates=lambda source, run_day=None: _ce_license_dates(source, run_day),
    build_fill=lambda source, run_day=None: build_ce_only_fill(source, run_day),
    primary_domain=lambda source: source.email_domain,
    redactions=lambda source: (source.account_name, source.tenant_name, source.email_domain,
                               *ce_scanned_domains(source)[1:], surface_primary_user_email(source)),
    allow_scan_started=False,
)
SURFACE_ROUTE = RouteContract(
    engine=SURFACE_ENGINE,
    load_source=lambda reference: surface_fill_source(reference),
    license_dates=lambda source, run_day=None: surface_run_license_dates(source, run_day),
    build_fill=lambda source, run_day=None: build_surface_only_fill(source, run_day),
    primary_domain=lambda source: source.main_domain,
    redactions=lambda source: (source.account_name, source.tenant_name, source.main_domain,
                               *source.alternate_domains, *source.subdomains,
                               surface_primary_user_email(source)),
    allow_scan_started=True,
)
CASE3_ROUTE = RouteContract(
    engine=CASE3_ENGINE,
    load_source=lambda reference: case3_fill_source(reference),
    license_dates=lambda source, run_day=None: case3_license_dates(source, run_day),
    build_fill=lambda source, run_day=None: build_case3_fill(source, run_day),
    primary_domain=lambda source: source.main_domain,
    redactions=lambda source: (source.account_name, source.tenant_name, source.main_domain,
                               *source.alternate_domains, *source.subdomains, source.ce_email_domain,
                               surface_primary_user_email(source)),
    allow_scan_started=True,
    # 4a: an existing CE-only tenant for the customer is found by its email domain. Owner go 2026-11-02 (CO-0757): every
    # alternate domain the create types is searched too.
    extra_lookups=lambda source: (("ce_email_domain", source.ce_email_domain, source.ce_email_domain),
                                  *((f"alternate_domain_{index}", domain, domain)
                                    for index, domain in enumerate(source.alternate_domains, 1))),
)
ROUTES = {CE_ENGINE: CE_ROUTE, SURFACE_ENGINE: SURFACE_ROUTE, CASE3_ENGINE: CASE3_ROUTE}


def _format_date_for_placeholder(value: date, placeholder: Any) -> str:
    """Format a date for a date-picker input from its placeholder skeleton.

    Recognizes yyyy/yy/mm/m/dd/d tokens (e.g. "mm/dd/yyyy" -> "10/24/2026",
    "yyyy-mm-dd" -> "2026-10-24"), preserving the placeholder separators.
    Any missing or unrecognized placeholder falls back to mm/dd/yyyy so the
    fill stays deterministic; the post-fill re-read still verifies the value.
    """
    skeleton = (placeholder or "").casefold()
    tokens = re.findall(r"yyyy|yy|mm|m|dd|d", skeleton)
    if not tokens or not (any(t in ("yyyy", "yy") for t in tokens)
                          and any(t in ("mm", "m") for t in tokens)
                          and any(t in ("dd", "d") for t in tokens)):
        return value.strftime("%m/%d/%Y")
    parts = {
        "yyyy": str(value.year), "yy": str(value.year % 100).zfill(2),
        "mm": str(value.month).zfill(2), "m": str(value.month),
        "dd": str(value.day).zfill(2), "d": str(value.day),
    }
    output: list[str] = []
    index = 0
    while index < len(skeleton):
        match = re.match(r"yyyy|yy|mm|m|dd|d", skeleton[index:])
        if match:
            output.append(parts[match.group(0)])
            index += len(match.group(0))
        else:
            output.append(skeleton[index])
            index += 1
    return "".join(output)


def _locate_checkbox(page: Any, key: str) -> Any | None:
    """Locate one Add Account checkbox by its stable name (or aria name)."""
    try:
        if key == "scan_now":
            control = page.get_by_role("checkbox", name="primary checkbox", exact=True)
        else:
            control = page.locator(f'input[type=checkbox][name="{key}"]')
        if control.count() == 1:
            return control
    except Exception:
        return None
    return None


def _set_checkbox(page: Any, key: str, target: bool) -> bool:
    """Set one checkbox to its target state, verifying by re-reading it.

    Returns False (fail-closed) when the control is missing or ambiguous,
    cannot be set, or does not report the target state afterwards.
    """
    control = _locate_checkbox(page, key)
    if control is None:
        _log().event("fill_toggle", "not_found", key)
        return False
    try:
        if control.first.is_checked() == target:
            return True
        try:
            control.first.click(timeout=TOGGLE_CLICK_TIMEOUT_MS)
        except Exception as exc:
            # A switch's visual track can intercept the pointer on the input;
            # retry once with a forced click (the state is still re-verified).
            _log().error("fill_toggle", f"{key}:click", exc)
            control.first.click(force=True, timeout=TOGGLE_CLICK_TIMEOUT_MS)
        for _poll in range(20):  # up to 4 s for the form to re-render; the state is still verified
            if control.first.is_checked() == target:
                return True
            page.wait_for_timeout(200)
        _log().event("fill_toggle", "state_unchanged", key)
        return False
    except Exception as exc:
        _log().error("fill_toggle", key, exc)
        return False


def _locate_license_date(page: Any, key: str) -> Any | None:
    """Locate one license date control.

    Primary: the stable data-am attribute (the live form's date inputs carry
    no label, name, id, or placeholder). Fallback: candidate accessible labels,
    in case the form regresses to labeled controls.
    """
    data_am = LICENSE_DATE_DATA_AM.get(key)
    if data_am:
        try:
            control = page.locator(f'[data-am="{data_am}"]')
            if control.count() == 1:
                return control
        except Exception:
            pass
    for label in LICENSE_DATE_LABEL_CANDIDATES[key]:
        control = _locate_form_field(page, label, "")
        if control is not None:
            return control
    return None


def _fill_license_date(page: Any, key: str, value: date) -> bool:
    """Fill one license date control, verifying the value by re-reading it.

    The date inputs are plain text fields with no placeholder, so the value is
    formatted with the confirmed LICENSE_DATE_INPUT_FORMAT. Returns False
    (fail-closed) when the control is missing, the fill fails, or the control
    does not keep the formatted value (a date-picker reformat is caught here).
    """
    control = _locate_license_date(page, key)
    if control is None:
        _log().event("fill_date", "not_found", key)
        return False
    element = control.first
    try:
        read_only = element.get_attribute("readonly") is not None
    except Exception:
        read_only = False
    if read_only:
        # Live form (2026-09-29 probe): the date inputs are readonly and set
        # only through a Material-UI picker dialog; typing can never work.
        return _pick_license_date(page, element, key, value)
    formatted = value.strftime(LICENSE_DATE_INPUT_FORMAT)
    # The picker keeps its own datetime state (the CO-0702 HAR carries the
    # form-open minute), so a typed value can revert on blur: blur (Tab) and
    # re-read after a short settle. One keystroke-by-keystroke retry covers a
    # picker that ignores programmatic fill.
    for attempt in ("fill", "type"):
        try:
            if attempt == "fill":
                element.fill(formatted, timeout=FIELD_TIMEOUT_MS)
            else:
                element.fill("", timeout=FIELD_TIMEOUT_MS)
                element.press_sequentially(formatted, delay=30, timeout=FIELD_TIMEOUT_MS)
            element.press("Tab")
            page.wait_for_timeout(300)
            actual = element.input_value()
        except Exception as exc:
            _log().error("fill_date", f"{key}:{attempt}", exc)
            continue
        if actual == formatted:
            return True
        _log().event("fill_date", "reverted", f"{key}:{attempt}", f"length={len(actual or '')}")
    return False


def _parse_display_date(text: object) -> date | None:
    """Parse a license date as the form displays it ("Sep 29, 2026") or ISO."""
    if not isinstance(text, str):
        return None
    cleaned = " ".join(text.split())
    for pattern in LICENSE_DATE_DISPLAY_FORMATS:
        try:
            return datetime.strptime(cleaned, pattern).date()
        except ValueError:
            continue
    return None


def _picker_month(header_text: object) -> tuple[int, int] | None:
    """Parse the picker header ("September 2026") to (year, month)."""
    if not isinstance(header_text, str):
        return None
    try:
        parsed = datetime.strptime(" ".join(header_text.split()), "%B %Y")
    except ValueError:
        return None
    return parsed.year, parsed.month


def _settled_picker_month(page: Any, header: Any, previous: tuple[int, int] | None = None) -> tuple[int, int] | None:
    """Read the picker header once its slide transition has settled.

    Mid-transition the header holds both the outgoing and incoming month, so
    poll (bounded) until it parses as exactly one month that differs from
    ``previous`` (when given).
    """
    month = None
    for _poll in range(PICKER_SETTLE_POLLS):
        try:
            month = _picker_month(header.first.inner_text()) if header.count() >= 1 else None
        except Exception:
            month = None
        if month is not None and month != previous:
            return month
        page.wait_for_timeout(100)
    return month


def _picker_idle(page: Any, picker: Any) -> bool:
    """True once no slide transition (header or day grid) is in progress."""
    transitions = picker.first.locator(PICKER_TRANSITION_SELECTOR)
    for _poll in range(PICKER_SETTLE_POLLS):
        try:
            if transitions.count() == 0:
                return True
        except Exception:
            pass
        page.wait_for_timeout(100)
    return False


def _close_picker(page: Any, picker: Any) -> bool:
    """Dismiss an open picker without accepting a value; always returns False.

    The picker's own Cancel (scoped to the picker dialog, never the Add
    Account form's Cancel) is preferred; Escape is the fallback.
    """
    try:
        if picker.count() >= 1 and picker.first.is_visible():
            cancel = picker.first.get_by_role("button", name="Cancel", exact=True)
            if cancel.count() == 1:
                cancel.first.click(timeout=FIELD_TIMEOUT_MS)
            else:
                page.keyboard.press("Escape")
            picker.first.wait_for(state="hidden", timeout=FIELD_TIMEOUT_MS)
    except Exception:
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
    return False


def _pick_license_date(page: Any, element: Any, key: str, value: date) -> bool:
    """Set one readonly license date through the Material-UI picker dialog.

    Opens the picker, steps month by month to the target (bounded, and it
    stops if the header does not advance), clicks the single enabled day
    button with the exact day number, accepts with the picker's own OK, and
    verifies the displayed value parses back to the target date. Fails
    closed (False) on any missing or ambiguous picker control.
    """
    log = _log()
    picker = page.locator(PICKER_DIALOG_SELECTOR)
    try:
        element.click(timeout=FIELD_TIMEOUT_MS)
        picker.first.wait_for(state="visible", timeout=FIELD_TIMEOUT_MS)
        if picker.count() != 1:
            log.event("pick_date", "picker_ambiguous", key, f"count={picker.count()}")
            return False
        header = picker.first.locator(PICKER_HEADER_SELECTOR)
        arrows = picker.first.locator(PICKER_ARROW_SELECTOR)
        target = (value.year, value.month)
        current = _settled_picker_month(page, header)
        for _step in range(PICKER_MAX_MONTH_STEPS + 1):
            if current is None:
                log.event("pick_date", "header_unreadable", key)
                return _close_picker(page, picker)
            if current == target:
                break
            if arrows.count() != 2:
                log.event("pick_date", "arrows_unavailable", key, f"count={arrows.count()}")
                return _close_picker(page, picker)
            (arrows.nth(1) if current < target else arrows.nth(0)).click(timeout=FIELD_TIMEOUT_MS)
            # The header slides: mid-transition it holds both months, so wait
            # for a single, different month before the next step.
            following = _settled_picker_month(page, header, previous=current)
            if following is None or following == current:
                log.event("pick_date", "header_stuck", key)
                return _close_picker(page, picker)
            current = following
        else:
            log.event("pick_date", "month_out_of_range", key)
            return _close_picker(page, picker)
        # The day grid slides too: wait until no transition is in progress so
        # the counted buttons are the target month's, not the outgoing one's.
        if not _picker_idle(page, picker):
            log.event("pick_date", "calendar_not_idle", key)
            return _close_picker(page, picker)
        day_text = str(value.day)
        days = picker.first.locator(PICKER_DAY_SELECTOR)
        matches = [index for index in range(days.count())
                   if " ".join(days.nth(index).inner_text().split()) == day_text]
        if len(matches) != 1:
            log.event("pick_date", "day_ambiguous", key, f"matches={len(matches)}")
            return _close_picker(page, picker)
        day = days.nth(matches[0])
        if (day.get_attribute("disabled") is not None
                or PICKER_DAY_DISABLED_CLASS in (day.get_attribute("class") or "")):
            log.event("pick_date", "day_disabled", key)
            return _close_picker(page, picker)
        day.click(timeout=FIELD_TIMEOUT_MS)
        # Live picker auto-accepts: the day click closes it (2026-09-29 probe).
        # If it stays open instead, the day must be selected and OK accepts it.
        closed = False
        for _poll in range(PICKER_SETTLE_POLLS):
            if picker.count() == 0 or not picker.first.is_visible():
                closed = True
                break
            page.wait_for_timeout(100)
        if not closed:
            selected = picker.first.locator(PICKER_DAY_SELECTED_SELECTOR)
            if not (selected.count() == 1 and " ".join(selected.first.inner_text().split()) == day_text):
                log.event("pick_date", "day_not_selected", key, f"selected_count={selected.count()}")
                return _close_picker(page, picker)
            ok = picker.first.get_by_role("button", name="OK", exact=True)
            if ok.count() != 1:
                log.event("pick_date", "ok_unavailable", key, f"count={ok.count()}")
                return _close_picker(page, picker)
            ok.first.click(timeout=FIELD_TIMEOUT_MS)
            picker.first.wait_for(state="hidden", timeout=FIELD_TIMEOUT_MS)
        page.wait_for_timeout(300)
        shown = element.input_value()
    except Exception as exc:
        log.error("pick_date", key, exc)
        return _close_picker(page, picker)
    if _parse_display_date(shown) != value:
        # The form silently refuses some dates (e.g. a start date after today,
        # 2026-09-29 probe). A displayed license date is not sensitive.
        log.event("pick_date", "rejected_by_form", key, f"shown={shown!r} expected={value.isoformat()}")
        return False
    log.event("pick_date", "ok", key)
    return True


def _license_date_kept(page: Any, key: str, value: date) -> bool:
    """Re-read one license date control (final pre-Confirm verification)."""
    control = _locate_license_date(page, key)
    try:
        return control is not None and _parse_display_date(control.first.input_value()) == value
    except Exception:
        return False


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _capture_search_diagnostics(page: Any) -> None:
    """Capture redacted control metadata for selector diagnosis.

    Records only control metadata (roles, accessible names, input types,
    placeholders, aria-labels, ids, data-am attributes, associated label text,
    button names) — never form values, tenant names, or table contents. Written
    to a local file for offline diagnosis of page-layout (selector) drift.
    Failures are swallowed: diagnostics must never change the runner's
    fail-closed outcome.
    """
    def _safe(fn, default: str = "") -> str:
        try:
            value = fn()
            return str(value)[:120] if value is not None else default
        except Exception:
            return default
    try:
        url = _safe(lambda: page.url, "").split("?", 1)[0].split("#", 1)[0]
        title = _safe(lambda: page.title(), "")
        roles: list[dict[str, str]] = []
        for role in ("textbox", "searchbox", "combobox", "button"):
            try:
                loc = page.get_by_role(role)
                for index in range(min(loc.count(), 40)):
                    element = loc.nth(index)
                    entry: dict[str, str] = {"role": role}
                    name = _safe(lambda e=element: e.get_attribute("aria-label"))
                    if not name:
                        name = _safe(lambda e=element: e.get_attribute("placeholder"))
                    if name:
                        entry["name"] = name
                    roles.append(entry)
            except Exception:
                continue
        inputs: list[dict[str, str]] = []
        try:
            # Evaluate in-page so we can capture data-am attributes and the
            # associated <label> text (label[for], wrapping label, or
            # aria-labelledby) that Playwright's get_by_label relies on. Only
            # metadata is returned — never form values.
            collected = page.evaluate(
                """() => {
                    const inputs = Array.from(document.querySelectorAll('input, select, textarea'));
                    const safe = (fn) => { try { return fn(); } catch (e) { return null; } };
                    return inputs.slice(0, 60).map(el => {
                        const meta = { tag: el.tagName.toLowerCase() };
                        for (const attr of ['type','placeholder','aria-label','name','id','data-am']) {
                            const v = el.getAttribute(attr);
                            if (v) meta[attr] = v;
                        }
                        let labelText = '';
                        if (el.id) {
                            labelText = safe(() => {
                                const label = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
                                return label ? label.textContent : '';
                            }) || '';
                        }
                        if (!labelText) {
                            labelText = safe(() => {
                                const wrapping = el.closest('label');
                                return wrapping ? wrapping.textContent : '';
                            }) || '';
                        }
                        if (!labelText && el.getAttribute('aria-labelledby')) {
                            labelText = safe(() => {
                                const ids = el.getAttribute('aria-labelledby').split(/\\s+/);
                                return ids.map(id => {
                                    const e = document.getElementById(id);
                                    return e ? e.textContent : '';
                                }).filter(Boolean).join(' ');
                            }) || '';
                        }
                        if (labelText) meta['label'] = labelText.trim().slice(0, 120);
                        return meta;
                    });
                }"""
            )
            if isinstance(collected, list):
                for item in collected:
                    if isinstance(item, dict):
                        inputs.append({k: str(v)[:120] for k, v in item.items() if v})
        except Exception:
            pass
        table_rows: list[dict[str, str]] = []
        try:
            # Table-structure metadata only (cell counts, colspan, checkbox
            # presence) — never row contents — so an unexpected row layout
            # (e.g. a zero-result empty-state row or a selectable-row checkbox
            # column) can be diagnosed offline.
            rows = page.locator("tbody tr")
            row_count = rows.count()
            for index in range(min(row_count, 5)):
                cells = rows.nth(index).locator("td")
                cell_count = cells.count()
                entry: dict[str, str] = {"index": str(index), "cell_count": str(cell_count)}
                if cell_count == 1:
                    colspan = _safe(lambda: cells.first.get_attribute("colspan"))
                    if colspan:
                        entry["colspan"] = colspan
                checkbox_cells = 0
                for cell_index in range(min(cell_count, 12)):
                    try:
                        if cells.nth(cell_index).locator("input[type=checkbox]").count() >= 1:
                            checkbox_cells += 1
                    except Exception:
                        pass
                if checkbox_cells:
                    entry["checkbox_cells"] = str(checkbox_cells)
                if cell_count <= 3:
                    # Short-row shape only: per-cell text lengths and whether a
                    # cell is a known empty-state message — never the text.
                    lengths: list[str] = []
                    matched = False
                    for cell_index in range(cell_count):
                        text = _safe(lambda c=cells.nth(cell_index): c.inner_text())
                        lengths.append(str(len(text)))
                        matched = matched or _normalized_ui_text(text) in EMPTY_STATE_MESSAGES
                    entry["cell_text_lengths"] = ",".join(lengths)
                    entry["empty_state_message"] = "yes" if matched else "no"
                table_rows.append(entry)
        except Exception:
            pass
        payload = {
            "url": url[:200],
            "title": title[:120],
            "roles": roles,
            "inputs": inputs,
            "table_rows": table_rows,
            "captured_on": datetime.now().isoformat(timespec="seconds"),
            "note": "Redacted control and table-structure metadata only. No form values, tenant names, or table contents.",
        }
        _write_json_atomic(DIAGNOSTICS_PATH, payload)
        # Keep a copy with the run's log so a later capture (another run or a
        # session check) cannot overwrite the evidence of this failure.
        _log().diagnostics.append(payload)
    except Exception:
        pass


def load_runner_state() -> dict[str, dict[str, str]]:
    """Load one-time acknowledgement records; absence means no records."""
    try:
        raw = json.loads(RUNNER_STATE_PATH.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError()
        state: dict[str, dict[str, str]] = {}
        for reference, value in raw.items():
            if not isinstance(reference, str) or not REFERENCE.fullmatch(reference) or not isinstance(value, dict):
                raise ValueError()
            revision = value.get("source_revision")
            if not isinstance(revision, str) or not revision:
                raise ValueError()
            if set(value) - {"source_revision", "started_on", "result", "completed_on",
                             "scope_reviewed_on", "route", "license_start_entered", "license_end_entered",
                             "settled", "settled_from", "settled_on", "uncertain"}:
                raise ValueError()
            record: dict[str, str] = {"source_revision": revision}
            if "route" in value:
                # Only recorded for non-default routes (the Surface route).
                if value["route"] not in RUNNER_STATE_ROUTES:
                    raise ValueError()
                record["route"] = value["route"]
            for key in ("started_on", "completed_on", "scope_reviewed_on"):
                if key in value:
                    if not isinstance(value[key], str):
                        raise ValueError()
                    datetime.fromisoformat(value[key])
                    record[key] = value[key]
            for key in ("license_start_entered", "license_end_entered"):
                if key in value:
                    if not isinstance(value[key], str):
                        raise ValueError()
                    date.fromisoformat(value[key])
                    record[key] = value[key]
            if "settled" in value:
                if value["settled"] not in RUNNER_SETTLED_VALUES:
                    raise ValueError()
                record["settled"] = value["settled"]
            if "uncertain" in value:
                if value["uncertain"] not in RENEWAL_UNCERTAIN_STAGES:
                    raise ValueError()
                record["uncertain"] = value["uncertain"]
            if "settled_from" in value:
                if not isinstance(value["settled_from"], str) or not value["settled_from"]:
                    raise ValueError()
                record["settled_from"] = value["settled_from"]
            if "settled_on" in value:
                if not isinstance(value["settled_on"], str):
                    raise ValueError()
                datetime.fromisoformat(value["settled_on"])
                record["settled_on"] = value["settled_on"]
            if "completed_on" in record and "result" not in value:
                raise ValueError()
            if "result" in value:
                if not isinstance(value["result"], str) or not value["result"]:
                    raise ValueError()
                record["result"] = value["result"]
            state[reference] = record
        return state
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        raise RunnerStateUnavailable() from exc


def load_check_state() -> dict[str, dict[str, str]]:
    """Load the latest read-only check per CO (duplicate check or readback).

    Local evidence only: it never gates a create run. A missing file means no
    checks; a corrupt one raises ValueError so the dashboard can say so.
    """
    try:
        raw = json.loads(CHECK_STATE_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("check_state_unreadable") from exc
    if not isinstance(raw, dict):
        raise ValueError("check_state_unreadable")
    state: dict[str, dict[str, str]] = {}
    for reference, value in raw.items():
        if (not isinstance(reference, str) or not REFERENCE.fullmatch(reference) or not isinstance(value, dict)
                or value.get("kind") not in CHECK_KINDS
                or set(value) - {"kind", "started_on", "completed_on", "result", "detail"}
                or not all(isinstance(item, str) and item for item in value.values())):
            raise ValueError("check_state_unreadable")
        state[reference] = dict(value)
    return state


def record_check_start(reference: str, kind: str, started_on: str) -> None:
    """Record that a read-only check started; it replaces the CO's previous check."""
    if not REFERENCE.fullmatch(reference) or kind not in CHECK_KINDS:
        raise ValueError("invalid_check_record")
    state = load_check_state()
    state[reference] = {"kind": kind, "started_on": started_on}
    _write_json_atomic(CHECK_STATE_PATH, state)


def record_check_result(reference: str, kind: str, result: str, completed_on: str, detail: str = "") -> None:
    """Record a read-only check's result (keeps the recorded start when it matches); ``detail`` is optional text."""
    if not REFERENCE.fullmatch(reference) or kind not in CHECK_KINDS or not result:
        raise ValueError("invalid_check_record")
    state = load_check_state()
    previous = state.get(reference, {})
    record = {"kind": kind, "result": result, "completed_on": completed_on}
    if detail:
        record["detail"] = detail
    if previous.get("kind") == kind and "result" not in previous and previous.get("started_on"):
        record["started_on"] = previous["started_on"]
    state[reference] = record
    _write_json_atomic(CHECK_STATE_PATH, state)


def create_uncertain(record: dict[str, str] | None) -> bool:
    """True when a failed run had already entered the licence dates (set right before Confirm).

    Review item 2 (2026-10-01): such a run may have created a tenant, so it is
    never "nothing was created". A read-only readback settles it: a found
    tenant promotes the run to readback_verified; no tenant marks it settled.
    """
    return bool(record and record.get("license_start_entered") and record.get("result")
                and record["result"] != "readback_verified" and record.get("settled") != "no_tenant")


def renewal_uncertain(record: dict[str, str] | None) -> bool:
    """True when a renewal run stopped after a Leonardo write that may have happened but was not verified."""
    return bool(record and record.get("uncertain") in RENEWAL_UNCERTAIN_STAGES and record.get("result")
                and record["result"] != "renewal_edit_verified" and not record.get("settled"))


def settle_uncertain_renewal(reference: str, dry_run_result: str, settled_on: str) -> str | None:
    """Apply a read-only renewal dry run to an uncertain APPLY: current = verified, still planned = not applied."""
    if not REFERENCE.fullmatch(reference):
        return None
    state = load_runner_state()
    record = state.get(reference)
    if not renewal_uncertain(record) or record.get("uncertain") != "renewal_write":
        return None
    if dry_run_result == "renewal_already_current":
        record["settled_from"], record["result"], record["settled_on"] = record["result"], "renewal_edit_verified", settled_on
        change = "applied"
    elif dry_run_result == "renewal_dry_run_planned":
        record["settled"], record["settled_on"] = "not_applied", settled_on
        change = "not_applied"
    else:
        return None
    _write_json_atomic(RUNNER_STATE_PATH, state)
    return change


def settle_uncertain_create(reference: str, readback_result: str, settled_on: str) -> str | None:
    """Apply a read-only readback outcome to an uncertain create; returns what changed, if anything."""
    if not REFERENCE.fullmatch(reference):
        return None
    state = load_runner_state()
    record = state.get(reference)
    if not create_uncertain(record):
        return None
    if readback_result == "readback_only_verified":
        record["settled_from"], record["result"], record["settled_on"] = record["result"], "readback_verified", settled_on
        change = "tenant_found"
    elif readback_result == "readback_only_tenant_not_found":
        record["settled"], record["settled_on"] = "no_tenant", settled_on
        change = "no_tenant"
    else:
        return None
    _write_json_atomic(RUNNER_STATE_PATH, state)
    return change


def start_blocker(record: dict[str, str] | None) -> str | None:
    """Why a new attended start must not happen for a CO, whatever its revision, else None.

    "run_in_progress": a recorded start has no result yet (a runner may still
    be filling or confirming). "tenant_already_verified": a tenant was
    created and read back. Review item 1 (2026-10-01): before this, a CO
    edited in Salesforce during a run could launch a second runner.
    """
    if record is None:
        return None
    if not record.get("result"):
        return "run_in_progress"
    if record["result"] == "readback_verified":
        return "tenant_already_verified"
    if create_uncertain(record):
        return "create_uncertain"
    if renewal_uncertain(record):
        return "renewal_uncertain"
    return None


def record_runner_start(reference: str, revision: str, started_on: str, *,
                        route: str | None = None, scope_reviewed_on: str | None = None) -> None:
    """Record one acknowledged start; a finished, failed run of another revision is superseded.

    Refuses (ValueError with the start_blocker code) while the CO's current
    record is in progress or verified, regardless of revision.

    ``route`` and ``scope_reviewed_on`` are recorded only when given (the
    Surface route's revision-bound scope-review acknowledgement), so a CE-only
    start writes exactly the same record as before.
    """
    if not REFERENCE.fullmatch(reference) or not revision:
        raise ValueError("invalid_runner_state_record")
    if route is not None and route not in RUNNER_STATE_ROUTES:
        raise ValueError("invalid_runner_state_record")
    if scope_reviewed_on is not None:
        try:
            datetime.fromisoformat(scope_reviewed_on)
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid_runner_state_record") from exc
    state = load_runner_state()
    blocker = start_blocker(state.get(reference))
    if blocker is not None:
        raise ValueError(blocker)
    record = {"source_revision": revision, "started_on": started_on}
    if route is not None:
        record["route"] = route
    if scope_reviewed_on is not None:
        record["scope_reviewed_on"] = scope_reviewed_on
    state[reference] = record
    _write_json_atomic(RUNNER_STATE_PATH, state)


def record_runner_result(reference: str, revision: str, result: str, completed_on: str,
                         license_entered: tuple[date, date] | None = None, uncertain: str | None = None) -> None:
    """Record the final result for the acknowledged revision; the first result wins.

    ``license_entered`` is the (start, end) actually entered before Confirm,
    including the one-day-earlier start fallback, so the dashboard can show it.
    """
    if not REFERENCE.fullmatch(reference) or not revision or not result:
        raise ValueError("invalid_runner_state_record")
    state = load_runner_state()
    record = state.get(reference)
    if record is None:
        record = state[reference] = {"source_revision": revision, "result": result, "completed_on": completed_on}
    elif record["source_revision"] == revision and "result" not in record:
        record["result"] = result
        record["completed_on"] = completed_on
    else:
        return
    if license_entered is not None:
        record["license_start_entered"] = license_entered[0].isoformat()
        record["license_end_entered"] = license_entered[1].isoformat()
    if uncertain in RENEWAL_UNCERTAIN_STAGES:
        record["uncertain"] = uncertain
    _write_json_atomic(RUNNER_STATE_PATH, state)


class ReadbackConflict(ValueError):
    """A readback found different IDs than the ones already captured for this CO; nothing is replaced."""

    def __init__(self) -> None:
        super().__init__("readback_id_conflict")


def write_readback_evidence(reference: str, surface_account_id: str, account_uuid: str, observed_on: str,
                            state: str = READBACK_STATE) -> None:
    """Append one minimal local readback entry; never overwrites another CO's entry.

    The observed Account Scanning state must be one of the accepted states
    (a created-and-scanning tenant or a tenant with no scan started yet).
    """
    if not REFERENCE.fullmatch(reference):
        raise ValueError("invalid_readback_reference")
    if not re.fullmatch(SURFACE_ACCOUNT_ID_PATTERN, surface_account_id):
        raise ValueError("invalid_readback_surface_account_id")
    if not re.fullmatch(ACCOUNT_UUID_PATTERN, account_uuid):
        raise ValueError("invalid_readback_account_uuid")
    if not isinstance(state, str) or state not in READBACK_STATES:
        raise ValueError("invalid_readback_state")
    date.fromisoformat(observed_on)
    try:
        raw = json.loads(READBACK_PATH.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError()
    except FileNotFoundError:
        raw: dict[str, Any] = {}
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError("readback_evidence_unreadable") from exc
    previous = raw.get(reference)
    if isinstance(previous, dict) and (
            previous.get("surface_account_id") != surface_account_id
            or str(previous.get("account_uuid", "")).casefold() != account_uuid.casefold()):
        raise ReadbackConflict()  # review item 3: refresh state/date only for the same tenant
    raw[reference] = {
        "surface_account_id": surface_account_id,
        "account_uuid": account_uuid,
        "leonardo_state": state,
        "observed_on": observed_on,
        "source": READBACK_SOURCE,
    }
    _write_json_atomic(READBACK_PATH, raw)


def _row_text_cells(cells: Any) -> list[str] | None:
    """Return a row's text-cell values, skipping leading checkbox-only cells.

    MUIDataTable renders a leading checkbox column when rows are selectable;
    such a cell has no text and must not be mistaken for the company name
    (comparing it would silently false-clear a real duplicate and break the
    readback). Returns None when the row has no usable text cells, so the
    caller can fail closed.
    """
    try:
        count = cells.count()
    except Exception:
        return None
    texts: list[str] = []
    for index in range(min(count, 12)):
        cell = cells.nth(index)
        try:
            has_checkbox = cell.locator("input[type=checkbox]").count() >= 1
            text = cell.inner_text()
        except Exception:
            return None
        if has_checkbox and not text.strip():
            continue
        texts.append(text)
    return texts or None


def _normalized_ui_text(text: str) -> str:
    return " ".join(text.casefold().split()).rstrip(".")


def _is_empty_state_row(cells: Any) -> bool:
    """True for the MUIDataTable zero-result row, e.g. "No records found".

    Two live shapes are recognized:
    - the standard layout: a single <td> spanning the table (colspan > 1);
    - the stacked (responsive) layout the Development tenant table uses, where
      every body cell renders as a label <td> plus a value <td>: the zero-result
      row is 2-3 cells, exactly one holding a known empty-state message and
      the rest blank (observed 2026-09-29: one row, two cells).

    A zero-result search is by definition a clean duplicate check: no visible
    row can be a duplicate. Any other short-row shape (a loading row, a
    truncated row, unexpected text) cannot be classified and stays fail-closed.
    """
    try:
        count = cells.count()
        if count == 1:
            colspan = cells.first.get_attribute("colspan")
            return colspan is not None and int(colspan) > 1
        if not 2 <= count <= 3:
            return False
        texts = [_normalized_ui_text(cells.nth(index).inner_text()) for index in range(count)]
    except Exception:
        return False
    messages = [text for text in texts if text]
    return len(messages) == 1 and messages[0] in EMPTY_STATE_MESSAGES


def _tenant_row_values(texts: list[str]) -> tuple[str | None, str | None]:
    """Return (company, domain) from a tenant row's text cells.

    The live tenant table renders each column as a label cell followed by its
    value cell (with an empty spacer between pairs), e.g.
    ["Company name", <name>, "", "Company primary domain", <domain>, ...].
    Comparing the fixed first two cells would therefore compare the literal
    label "Company name" against the expected company name and never match.
    The values are resolved by their label instead, which is robust to column
    reordering. Returns (None, None) when either label is absent so the caller
    fails closed.
    """
    company = None
    domain = None
    for index, cell in enumerate(texts):
        normalized = " ".join(cell.casefold().split())
        if index + 1 >= len(texts):
            continue
        if normalized == "company name":
            company = texts[index + 1]
        elif normalized == "company primary domain":
            domain = texts[index + 1]
    return company, domain


def _exact_tenant_rows(page: Any, expected_name: str, expected_domain: str) -> str:
    """Classify a visible tenant table without retaining a result row.

    The zero-result empty-state row (a single full-width cell) is the only
    legitimate short row: it means the search matched nothing, which is a
    clean duplicate check. A leading checkbox-only cell is skipped so the
    company and domain cells are compared against the right columns; the
    company and domain values are resolved by their label cells (see
    _tenant_row_values). Any other short-row shape or missing label fails
    closed.
    """
    rows = page.locator("tbody tr")
    count = rows.count()
    if count > 100:
        return "duplicate_schema_unavailable"
    exact = 0
    for index in range(count):
        cells = rows.nth(index).locator("td")
        if count == 1 and _is_empty_state_row(cells):
            return "duplicate_clear"
        texts = _row_text_cells(cells)
        if texts is None or len(texts) < 2:
            return "duplicate_schema_unavailable"
        company, domain = _tenant_row_values(texts)
        if company is None or domain is None:
            return "duplicate_schema_unavailable"
        normalized_company = " ".join(company.casefold().split())
        normalized_domain = domain.casefold().strip().rstrip(".")
        if normalized_company == " ".join(expected_name.casefold().split()) or normalized_domain == expected_domain:
            exact += 1
        elif (normalized_company.startswith(" ".join(expected_name.casefold().split()) + " ")
              or " ".join(expected_name.casefold().split()).startswith(normalized_company + " ")):
            return "duplicate_ambiguous"
    return "duplicate_clear" if exact == 0 else "duplicate_found"


def _settled_tenant_rows(page: Any, expected_name: str, expected_domain: str) -> str:
    """Classify the tenant table after a search, letting a transient row settle.

    Waits for the client-side search to apply, then re-reads an
    unclassifiable table up to TABLE_SETTLE_RETRIES times (1 s apart) so a
    loading placeholder cannot fail an otherwise valid check. It never turns
    an unclassifiable table into a clear one: only a successful read can.
    """
    # The caller has already waited for this lookup's search response; this
    # only lets the table re-render from it.
    page.wait_for_timeout(500)
    result = _exact_tenant_rows(page, expected_name, expected_domain)
    for _attempt in range(TABLE_SETTLE_RETRIES):
        if result != "duplicate_schema_unavailable":
            break
        page.wait_for_timeout(1_000)
        result = _exact_tenant_rows(page, expected_name, expected_domain)
    return result


def _detail_value(page: Any, label: str) -> str | None:
    """Read one exact-labeled details control; ambiguity stops the readback."""
    control = page.get_by_label(label, exact=True)
    if control.count() != 1:
        return None
    element = control.first
    try:
        value = element.input_value()
    except Exception:
        try:
            value = element.inner_text()
        except Exception:
            return None
    value = " ".join(value.split())
    return value or None


def _open_tenant_details(page: Any, tenant_name: str, expected_domain: str | None = None) -> bool:
    """Click the exact tenant's row to open its details page (read-only).

    Requires exactly one row whose company name (and, when given, primary
    domain) matches; zero or several matches return False (review item 3:
    the first name match was clicked before, ignoring the domain).
    """
    expected = " ".join(tenant_name.casefold().split())
    domain_wanted = expected_domain.casefold().strip().rstrip(".") if expected_domain else None
    rows = page.locator("tbody tr")
    count = rows.count()
    matches = []
    for index in range(min(count, 100)):
        cells = rows.nth(index).locator("td")
        texts = _row_text_cells(cells)
        if not texts:
            continue
        company, domain = _tenant_row_values(texts)
        if company is None or " ".join(company.casefold().split()) != expected:
            continue
        if domain_wanted is not None and (domain or "").casefold().strip().rstrip(".") != domain_wanted:
            continue
        matches.append(rows.nth(index))
    if len(matches) != 1:
        return False
    target = matches[0]
    links = target.locator("a")
    if links.count() == 1:
        links.first.click()
    else:
        target.click()
    page.wait_for_timeout(1_500)
    return True


def _unique_api_row(result: "TenantSearchResult", tenant_name: str, expected_domain: str | None) -> dict[str, Any] | None:
    """The single server row with this exact name (and domain, when given), else None."""
    name = " ".join(tenant_name.casefold().split())
    rows = [row for row in result.rows
            if isinstance(row.get("accountName"), str) and " ".join(row["accountName"].casefold().split()) == name]
    if expected_domain is not None:
        rows = [row for row in rows if isinstance(row.get("accountDomain"), str)
                and row["accountDomain"].casefold().strip().rstrip(".") == expected_domain]
    return rows[0] if len(rows) == 1 else None


def _row_ids_valid(row: dict[str, Any]) -> bool:
    return bool(isinstance(row.get("id"), str) and re.fullmatch(SURFACE_ACCOUNT_ID_PATTERN, row["id"])
                and isinstance(row.get("accountUuid"), str) and re.fullmatch(ACCOUNT_UUID_PATTERN, row["accountUuid"]))


def _details_fallback(page: Any, searched: "TenantSearchResult | None", tenant_name: str,
                      expected_domain: str | None) -> tuple[tuple[str, str, str | None] | None, str | None]:
    """Read the details view only when the tenant is provably unique; the IDs must equal the server row.

    Returns (details, failure_code). With a server response, the name (and
    domain) must match exactly one row, else readback_tenant_ambiguous. The
    details view must then show that row's IDs, else readback_value_mismatch.
    """
    row = None
    if searched is not None:
        row = _unique_api_row(searched, tenant_name, expected_domain)
        if row is None:
            return None, "readback_tenant_ambiguous"
        if not _row_ids_valid(row):
            return None, "readback_value_mismatch"
    details = _readback_details_optional_state(page, tenant_name, expected_domain)
    if details is None:
        return None, "readback_schema_unavailable"
    if row is not None and (details[0] != row["id"] or details[1].casefold() != row["accountUuid"].casefold()):
        return None, "readback_value_mismatch"
    return details, None


def _readback_details(page: Any, tenant_name: str) -> tuple[str, str, str] | None:
    """Open the exact tenant's details page and read the three evidence values."""
    if not _open_tenant_details(page, tenant_name):
        return None
    surface_account_id = _detail_value(page, "Surface Account ID")
    account_uuid = _detail_value(page, "Account UUID")
    state = _detail_value(page, "Account Scanning")
    if not all(isinstance(item, str) and item for item in (surface_account_id, account_uuid, state)):
        return None
    return surface_account_id, account_uuid, state


def _readback_details_optional_state(page: Any, tenant_name: str,
                                     expected_domain: str | None = None) -> tuple[str, str, str | None] | None:
    """Read the tenant details, tolerating an empty Account Scanning state.

    A tenant with no scan yet has no observed state; the Surface Account ID
    and Account UUID are still required. Returns None when the row or either
    required value is unavailable.
    """
    if not _open_tenant_details(page, tenant_name, expected_domain):
        return None
    surface_account_id = _detail_value(page, "Surface Account ID")
    account_uuid = _detail_value(page, "Account UUID")
    if not (isinstance(surface_account_id, str) and surface_account_id
            and isinstance(account_uuid, str) and account_uuid):
        return None
    return surface_account_id, account_uuid, _detail_value(page, "Account Scanning")


SEARCH_TOOLBAR_WAIT_SECONDS = 45.0


def _open_search(page: Any) -> Any | None:
    """Open the tenant-list search and return its input control.

    The MUIDataTable tenant search is a toolbar icon button (accessible name
    "Search"), not a text box; the text input (also accessible name "Search",
    auto-focused) only exists once the icon is clicked. Returns the input
    locator when exactly one is present, or None so the caller fails closed.
    """
    search_input = page.get_by_role("textbox", name="Search", exact=True)
    search_button = page.get_by_role("button", name="Search", exact=True)
    # 2026-10-06: Leonardo Development can take ~45 s to render the tenant table; wait for the toolbar before
    # failing closed. The rule is unchanged: exactly one Search input, or exactly one Search button.
    deadline = monotonic() + SEARCH_TOOLBAR_WAIT_SECONDS
    while True:
        if search_input.count() == 1:
            return search_input
        if search_button.count() == 1:
            break
        if monotonic() >= deadline:
            _log().event("search_toolbar", "not_rendered", detail=f"waited {SEARCH_TOOLBAR_WAIT_SECONDS:.0f}s")
            return None
        sleep(0.5)
    search_button.click()
    deadline = monotonic() + 5.0
    while monotonic() < deadline:
        if search_input.count() == 1:
            return search_input
        sleep(0.25)
    return None


def _form_field_id_by_label(page: Any, label: str) -> str | None:
    """Return the id of the single input whose associated label text matches.

    The associated label is resolved in-page from a <label for>, a wrapping
    <label>, or aria-labelledby. Returns None when zero or more than one input
    matches (or the lookup fails), so the caller fails closed on ambiguity.
    """
    try:
        matched_id = page.evaluate(
            """(label) => {
                const inputs = Array.from(document.querySelectorAll('input, select, textarea'));
                const safe = (fn) => { try { return fn(); } catch (e) { return null; } };
                const labelFor = (el) => {
                    let t = '';
                    if (el.id) {
                        t = safe(() => {
                            const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
                            return l ? l.textContent : '';
                        }) || '';
                    }
                    if (!t) {
                        t = safe(() => {
                            const w = el.closest('label');
                            return w ? w.textContent : '';
                        }) || '';
                    }
                    if (!t && el.getAttribute('aria-labelledby')) {
                        t = safe(() => {
                            const ids = el.getAttribute('aria-labelledby').split(/\\s+/);
                            return ids.map(id => {
                                const e = document.getElementById(id);
                                return e ? e.textContent : '';
                            }).filter(Boolean).join(' ');
                        }) || '';
                    }
                    return t.trim();
                };
                const matches = inputs.filter(el => labelFor(el) === label);
                return matches.length === 1 && matches[0].id ? matches[0].id : null;
            }""",
            label,
        )
    except Exception:
        return None
    return matched_id if isinstance(matched_id, str) and matched_id else None


def _locate_form_field(page: Any, label: str, data_am: str) -> Any | None:
    """Locate one Add Account form field by accessible label, then by its
    stable data-am attribute, then by its associated label text.

    Returns the resolved locator when exactly one control matches, or None so
    the caller fails closed. The accessible label is preferred (it is the
    operator-facing name); the data-am attribute and the associated label text
    are fallbacks for a renamed or unlabeled control.
    """
    control = page.get_by_label(label, exact=True)
    if control.count() == 1:
        return control
    control = page.locator(f'[data-am="{data_am}"]')
    if control.count() == 1:
        return control
    matched_id = _form_field_id_by_label(page, label)
    if matched_id:
        control = page.get_by_id(matched_id)
        if control.count() == 1:
            return control
    return None


def _finish(reference: str, acknowledged_revision: str, result: str) -> str:
    """Record the final result (best effort) and return it.

    A dry run never touches the one-time create gate; it only writes its log.
    """
    if _ACTIVE_RUN_LOG is None or _ACTIVE_RUN_LOG.mode != DRY_RUN_MODE:
        try:
            record_runner_result(reference, acknowledged_revision, result, datetime.now().isoformat(timespec="seconds"),
                                 _ENTERED_LICENSE)
        except (OSError, ValueError, RunnerStateUnavailable):
            pass
    if _ACTIVE_RUN_LOG is not None:
        _ACTIVE_RUN_LOG.event("finish", result)
        _ACTIVE_RUN_LOG.write(result)
    return result


def _free_port() -> int:
    """Return an available localhost TCP port for the CDP endpoint."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _chrome_executable() -> str | None:
    """Return the operator's installed Chrome, or None to use the bundled build."""
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    return None


def _wait_for_cdp(port: int, timeout_seconds: float = 30.0) -> bool:
    """Poll the CDP version endpoint until it answers or the deadline passes."""
    deadline = monotonic() + timeout_seconds
    while monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=3) as response:
                if response.status == 200:
                    return True
        except Exception:
            pass
        sleep(0.5)
    return False


def _cdp_request(port: int, path: str, *, method: str = "GET", timeout: float = 3.0) -> bytes | None:
    """Issue one loopback-only CDP HTTP request; return the body or None.

    The host is always 127.0.0.1: the automation browser is launched without
    --remote-debugging-address, so Chrome binds its DevTools endpoint to
    loopback only, and this helper never talks to any other host. Proxy
    settings are ignored so a loopback request is never routed via a proxy.
    """
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            if response.status != 200:
                return None
            return response.read(1_000_000)
    except Exception:
        return None


def _cdp_json(port: int, path: str, *, method: str = "GET") -> Any:
    """Return the decoded JSON body of a CDP HTTP endpoint, or None."""
    body = _cdp_request(port, path, method=method)
    if body is None:
        return None
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None


def _cdp_page_targets(port: int) -> list[dict[str, str]]:
    """Return [{"id", "url"}] for every live page target via CDP /json.

    The /json endpoint always reflects the current target list, unlike a
    Playwright context.pages reference held across a cross-origin SSO redirect
    (which can replace the underlying CDP target and leave the old reference
    stale). Returns an empty list when the endpoint is unreachable.
    """
    targets = _cdp_json(port, "/json")
    if not isinstance(targets, list):
        return []
    pages: list[dict[str, str]] = []
    for target in targets:
        if not isinstance(target, dict) or target.get("type") != "page":
            continue
        url = target.get("url")
        if not isinstance(url, str):
            continue
        target_id = target.get("id")
        pages.append({"id": target_id if isinstance(target_id, str) else "", "url": url})
    return pages


def _cdp_page_urls(port: int, tab: "_AutomationTab | None" = None) -> list[str]:
    """Return the URLs of live page targets via the CDP /json endpoint.

    With ``tab`` the result is restricted to the tab this run opened (see
    _AutomationTab.select), so another tab in the reused automation window
    (for example one the operator opened at tenant-management) can never be
    mistaken for this run's page. Without ``tab`` every page target counts.
    """
    targets = _cdp_page_targets(port)
    if tab is not None:
        targets = tab.select(targets)
    return [target["url"] for target in targets]


def _cdp_open_tab(port: int, url: str, origin: str = DEVELOPMENT_ORIGIN) -> str | None:
    """Open a new tab at url in the automation browser; return its target id.

    Uses the CDP HTTP endpoint (PUT /json/new, required since Chrome 111), so
    the tab exists before any Playwright attach and is tracked by target id.
    Only URLs of the target's exact origin (Leonardo Development unless a
    validated target says otherwise), the anchor tab, or the local
    dashboard's sign-in page are opened.
    """
    if url != ANCHOR_TAB_URL and not url.startswith(origin + "/") and _dashboard_port(url) is None:
        return None
    created = _cdp_json(port, "/json/new?" + url, method="PUT")
    if not isinstance(created, dict):
        return None
    target_id = created.get("id")
    if not isinstance(target_id, str) or not CDP_TARGET_ID.fullmatch(target_id):
        return None
    return target_id


# The operator's dashboard opens as the first tab of the automation window
# (2026-10-03): the dashboard and its Leonardo tabs then share one Chrome
# window. Only the exact loopback sign-in URL qualifies.
DASHBOARD_LOGIN_URL = re.compile(r"http://127\.0\.0\.1:([0-9]{4,5})/login")


def _dashboard_port(url: str) -> int | None:
    match = DASHBOARD_LOGIN_URL.fullmatch(url)
    port = int(match.group(1)) if match else 0
    return port if 1024 <= port <= 65535 else None


def open_dashboard_tab(dashboard_port: int) -> str:
    """Show the local dashboard in the automation window (reuse or launch it); no Leonardo action.

    An existing dashboard tab for this port is brought to the front instead of
    opening a second one. Only the persisted desktop profile is used, so the
    window outlives this process.
    """
    url = f"http://127.0.0.1:{dashboard_port}/login"
    if _dashboard_port(url) is None:
        return "dashboard_port_invalid"
    profile_dir, persist = leonardo_profile()
    if not persist:
        return "automation_profile_not_persisted"
    try:
        profile_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return "leonardo_profile_unavailable"
    port = _verified_automation_port(profile_dir)
    if port is None:
        executable = _chrome_executable()
        if executable is None:
            try:
                from playwright.sync_api import sync_playwright
            except ModuleNotFoundError:
                return "playwright_runtime_unavailable"
            with sync_playwright() as playwright:
                executable = playwright.chromium.executable_path
        _chrome_proc, port = _launch_automation_chrome(executable, profile_dir, persist=True)
        if port is None:
            return "browser_cdp_unavailable"
    prefix = f"http://127.0.0.1:{dashboard_port}/"
    for target in _cdp_page_targets(port):
        if target["url"].startswith(prefix) and CDP_TARGET_ID.fullmatch(target["id"]):
            _cdp_request(port, "/json/activate/" + target["id"])
            return "dashboard_tab_activated"
    return "dashboard_tab_opened" if _cdp_open_tab(port, url) else "browser_tab_unavailable"


def _cdp_close_tab(port: int, target_id: str) -> bool:
    """Close one tab by target id via CDP /json/close; True when accepted."""
    if not CDP_TARGET_ID.fullmatch(target_id):
        return False
    return _cdp_request(port, "/json/close/" + target_id) is not None


def _read_devtools_active_port(profile_dir: Path) -> tuple[int, str] | None:
    """Parse the DevToolsActivePort file Chrome writes into the user-data-dir.

    Line 1 is the CDP port and line 2 the per-instance browser WebSocket path
    (/devtools/browser/<id>). Returns (port, ws_path), or None when the file is
    missing, oversized, not ASCII, or malformed. The file holds no session
    material; its values are never logged.
    """
    path = profile_dir / DEVTOOLS_ACTIVE_PORT_FILE
    try:
        with path.open("rb") as handle:
            raw = handle.read(DEVTOOLS_ACTIVE_PORT_MAX_BYTES + 1)
    except OSError:
        return None
    if len(raw) > DEVTOOLS_ACTIVE_PORT_MAX_BYTES:
        return None
    try:
        lines = raw.decode("ascii").splitlines()
    except UnicodeDecodeError:
        return None
    if len(lines) < 2:
        return None
    port_text, ws_path = lines[0].strip(), lines[1].strip()
    if not re.fullmatch(r"[0-9]{1,5}", port_text):
        return None
    port = int(port_text)
    if not 1 <= port <= 65535 or not CDP_BROWSER_WS_PATH.fullmatch(ws_path):
        return None
    return port, ws_path


def _verified_automation_port(profile_dir: Path) -> int | None:
    """Return the CDP port of the live automation browser for profile_dir.

    The DevToolsActivePort entry is trusted only when the loopback
    /json/version endpoint answers with a browser WebSocket URL whose host is
    loopback, whose port matches, and whose path equals the file's per-instance
    browser path. That proves the listener is the Chrome instance using this
    dedicated profile, not a stale file (crash) or an unrelated process that
    reused the port. Anything else means "not running": nothing is deleted.
    """
    from urllib.parse import urlsplit

    entry = _read_devtools_active_port(profile_dir)
    if entry is None:
        return None
    port, ws_path = entry
    version = _cdp_json(port, "/json/version")
    if not isinstance(version, dict):
        return None
    ws_url = version.get("webSocketDebuggerUrl")
    if not isinstance(ws_url, str):
        return None
    try:
        parts = urlsplit(ws_url)
        ws_port = parts.port
    except ValueError:
        return None
    if parts.scheme != "ws" or parts.hostname not in ("127.0.0.1", "localhost") \
            or ws_port != port or parts.path != ws_path:
        return None
    return port


def _url_path(url: str) -> str:
    """Return the path component of a URL, tolerant of query strings/fragments.

    Post-login tenant-management URLs carry query strings (e.g. ?tab=accounts)
    and the SSO redirect can append fragments; an exact full-URL match misses
    those, which is what turned a valid login into a development_login_timeout.
    """
    from urllib.parse import urlsplit
    try:
        return urlsplit(url).path
    except Exception:
        return url.split("?", 1)[0].split("#", 1)[0]


def _url_origin(url: str) -> str:
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(url)
        return f"{parts.scheme}://{parts.netloc}".lower()
    except Exception:
        return ""


def _is_tenant_management_url(url: str) -> bool:
    """True when a live page target is at the Development tenant-management route (exact origin).

    The path is compared without case: after a fresh SSO sign-in Leonardo
    lands on its own spelling, /backOffice/tenantManagement (2026-10-03),
    while the runner opens /backoffice/tenantManagement.
    """
    return (_url_origin(url) == DEVELOPMENT_ORIGIN
            and TENANT_MANAGEMENT_PATH.casefold() in _url_path(url).casefold())


def _wait_for_tenant_management(port: int, timeout_seconds: float, stable_polls: int = 5,
                                tab: "_AutomationTab | None" = None) -> bool:
    """Poll the CDP /json endpoint until a page target is stably at
    tenant-management.

    "Stably" means the tenant-management URL is observed on stable_polls
    consecutive 1-second polls: the app can briefly show the
    tenant-management URL before a client-side auth redirect sends an
    expired session to /login, and that pre-redirect sighting must not
    count as having reached tenant-management. With ``tab`` only the tab this
    run opened counts.
    """
    deadline = monotonic() + timeout_seconds
    stable_count = 0
    while monotonic() < deadline:
        urls = _cdp_page_urls(port, tab) if tab is not None else _cdp_page_urls(port)
        if any(_is_tenant_management_url(url) for url in urls):
            stable_count += 1
            if stable_count >= stable_polls:
                return True
        else:
            stable_count = 0
        sleep(1)
    return False


def _classify_leonardo_session(port: int, timeout_seconds: float, stable_polls: int = 5,
                               tab: "_AutomationTab | None" = None) -> str:
    """Classify the Leonardo session from live CDP page targets (read-only).

    Returns "active" when a page is stably at tenant-management (the URL is
    observed on stable_polls consecutive 1-second polls, so a pre-redirect
    sighting of an expired session does not count), "expired" when a page is
    present but never stably reaches tenant-management (the session
    redirected to login/SSO), and "unavailable" when no page target is
    reachable (likely a VPN/network issue). With ``tab`` only the tab this
    check opened is classified. This never fills, submits, or creates anything.
    """
    deadline = monotonic() + timeout_seconds
    saw_page = False
    stable_count = 0
    while monotonic() < deadline:
        at_tenant_management = False
        urls = _cdp_page_urls(port, tab) if tab is not None else _cdp_page_urls(port)
        for url in urls:
            saw_page = True
            if _is_tenant_management_url(url):
                at_tenant_management = True
        if at_tenant_management:
            stable_count += 1
            if stable_count >= stable_polls:
                return "active"
        else:
            stable_count = 0
        sleep(1)
    return "expired" if saw_page else "unavailable"


def leonardo_profile(target: RunTarget | None = None) -> tuple[Path, bool]:
    """Return (profile_dir, persist) for the attended Leonardo browser.

    On the operator desktop this is a dedicated, persisted automation profile
    (the documented §10 option-3 temporary development bridge): it retains the
    Leonardo Development session so SSO/MFA is only required when it expires.
    It is never the operator's main Chrome profile, never placed on the VM,
    and never copied to Git, logs, or backups. persist=True means the dir must
    be retained across runs (not deleted on completion). On any non-Windows
    host, or when an override is not set, a fresh temporary profile is used and
    persist=False so no session is ever retained off the operator desktop.
    """
    target = target or DEV_TARGET
    if target.environment_key != DEV_TARGET.environment_key:
        if os.environ.get("SURFACE_ONBOARDING_PRODUCTION_FRESH_SIGNIN") == "1":
            # A VM-started run (docs/62 G9): a brand-new temporary profile, never the persisted one and never a running Chrome,
            # deleted with every cookie at the end, so BackOffice and its SSO must ask for a fresh sign-in and MFA.
            return Path(tempfile.mkdtemp(prefix="attended_fresh_signin_")), False
        # A non-Development target (the read-only production probe) never uses the Dev override and never shares
        # cookies with the Dev profile: its own directory name, persisted only on the Windows desktop.
        if os.name != "nt":
            return Path(tempfile.mkdtemp(prefix="attended_probe_chrome_")), False
        base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
        return Path(base) / "SurfaceOnboarding" / target.profile_dir_name, True
    override = os.environ.get("SURFACE_LEONARDO_PROFILE_DIR")
    if override:
        return Path(override), True
    if os.name != "nt":
        return Path(tempfile.mkdtemp(prefix="attended_ce_chrome_")), False
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    return Path(base) / "SurfaceOnboarding" / target.profile_dir_name, True


@dataclass
class _AutomationTab:
    """The one tab an attended operation opened in the automation browser.

    ``target_id`` is the CDP target this run created. ``preexisting`` holds the
    page target ids that existed before it was opened, so if a cross-origin
    SSO redirect replaces the target (new id) the single new, not-preexisting
    target is adopted as ours; zero or several such candidates select nothing
    (fail closed) so another tab is never mistaken for this run's page.
    ``chrome_proc`` is set only when this operation launched the browser.
    """
    port: int
    target_id: str
    preexisting: frozenset[str]
    profile_dir: Path
    persist: bool
    chrome_proc: Any | None
    reused: bool

    def select(self, targets: list[dict[str, str]]) -> list[dict[str, str]]:
        """Return the entries of targets that are this run's tab (0 or 1)."""
        for target in targets:
            if target.get("id") == self.target_id:
                return [target]
        replacements = [target for target in targets
                        if target.get("id") and target.get("id") not in self.preexisting]
        if len(replacements) == 1:
            self.target_id = replacements[0]["id"]
            return replacements
        return []

    def current_target_id(self) -> str | None:
        """Resolve this run's live target id now (None when gone/ambiguous)."""
        selected = self.select(_cdp_page_targets(self.port))
        return selected[0]["id"] if selected else None


def _stop_chrome_process(chrome_proc: Any) -> None:
    """Terminate a Chrome process this operation launched (best effort)."""
    if chrome_proc is None:
        return
    try:
        chrome_proc.terminate()
        chrome_proc.wait(timeout=10)
    except Exception:
        try:
            chrome_proc.kill()
        except Exception:
            pass


QUIET_CHROME_FLAGS = ("--window-position=-2400,-2400", "--disable-renderer-backgrounding",
                      "--disable-background-timer-throttling", "--disable-backgrounding-occluded-windows")


# Owner report 2026-12-18 (CO-0906, VM start): a brand-new temporary profile has no saved window size, so Chrome opened a small
# window where the tenant table needed a horizontal scrollbar, and the operator edit stopped at its first row click. A fresh
# (non-persisted) window now opens at about the size the persisted production window keeps (about 1240 x 780) or larger.
FRESH_WINDOW_FLAGS = ("--window-size=1440,960",)


def automation_chrome_args(executable: str, profile_dir: Path, quiet: bool = False, fresh: bool = False) -> list[str]:
    """The automation Chrome command line (pure); ``quiet`` adds the off-screen, no-throttling flags; ``fresh`` (a temporary
    profile with no saved window size) adds a fixed window size."""
    return [executable, f"--user-data-dir={profile_dir}", "--remote-debugging-port=0",
            "--no-first-run", "--no-default-browser-check", *(FRESH_WINDOW_FLAGS if fresh else ()),
            *(QUIET_CHROME_FLAGS if quiet else ()), ANCHOR_TAB_URL]


def _launch_automation_chrome(executable: str, profile_dir: Path, persist: bool) -> tuple[Any, int | None]:
    """Launch the automation Chrome with an OS-chosen loopback CDP port.

    --remote-debugging-port=0 lets Chrome bind a free loopback port itself
    (no _free_port() probe-then-bind race and no fixed, predictable port) and
    record it in DevToolsActivePort, which is also how later runs discover and
    verify this same instance for reuse. The window opens on a neutral anchor
    tab; each operation opens its own tab next to it. A persisted launch is
    placed in its own process group so it outlives the runner process (the
    window is reused by the next run). Returns (chrome_proc, port) where port
    is None when the endpoint was not verified in time.

    Opt-in quiet mode: with the environment variable SURFACE_AUTOMATION_QUIET=1 the window opens off-screen and
    keeps running at full speed in the background (the operator then follows the dashboard progress bar instead
    of the browser; sign-in or MFA needs the window, so run without it for a first sign-in). Default unchanged.
    """
    kwargs: dict[str, Any] = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
                              "stdin": subprocess.DEVNULL}
    if persist and os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    chrome_proc = subprocess.Popen(
        automation_chrome_args(executable, profile_dir, os.environ.get("SURFACE_AUTOMATION_QUIET") == "1", fresh=not persist),
        **kwargs,
    )
    deadline = monotonic() + BROWSER_LAUNCH_SECONDS
    while monotonic() < deadline:
        port = _verified_automation_port(profile_dir)
        if port is not None:
            return chrome_proc, port
        sleep(0.5)
    return chrome_proc, None


def _open_automation_tab(playwright: Any, url: str, target: RunTarget | None = None) -> _AutomationTab:
    """Open a new tab at url in the (reused or freshly launched) automation browser.

    With the persisted desktop profile an already-running automation Chrome
    (verified via DevToolsActivePort + /json/version) is reused: only a new
    tab is opened, so the Leonardo session stays warm and no new window
    appears. Otherwise the browser is launched. A temporary (non-persisted)
    profile is never reused: it is always a fresh launch that
    _release_automation_tab tears down completely.

    Security: while the reused automation window stays open its loopback CDP
    port lets any local process on this desktop drive that Leonardo
    Development session. The operator closes the automation window (or uses
    --close-browser / close_automation_browser) at the end of the day.
    Raises RuntimeError with leonardo_profile_unavailable,
    browser_cdp_unavailable, or browser_tab_unavailable.
    """
    profile_dir, persist = leonardo_profile() if target is None else leonardo_profile(target)
    try:
        profile_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise RuntimeError("leonardo_profile_unavailable") from exc
    chrome_proc = None
    port = _verified_automation_port(profile_dir) if persist else None
    reused = port is not None
    try:
        if port is None:
            executable = _chrome_executable() or playwright.chromium.executable_path
            chrome_proc, port = _launch_automation_chrome(executable, profile_dir, persist)
            if port is None:
                raise RuntimeError("browser_cdp_unavailable")
        preexisting = frozenset(target["id"] for target in _cdp_page_targets(port) if target["id"])
        target_id = _cdp_open_tab(port, url) if target is None else _cdp_open_tab(port, url, target.origin)
        if target_id is None:
            raise RuntimeError("browser_tab_unavailable")
        return _AutomationTab(port=port, target_id=target_id, preexisting=preexisting,
                              profile_dir=profile_dir, persist=persist,
                              chrome_proc=chrome_proc, reused=reused)
    except BaseException:
        # A browser this operation launched but could not use is not left
        # behind; a reused browser is never terminated here.
        _stop_chrome_process(chrome_proc)
        if not persist:
            shutil.rmtree(profile_dir, ignore_errors=True)
        raise


def _release_automation_tab(tab: _AutomationTab) -> None:
    """Tear down what this operation opened.

    Persisted profile: close ONLY this run's tab (resolved by target id, so a
    replaced SSO target is still found) and leave the automation window and
    its session running for the next run. A persisted profile is never
    removed here. Temporary profile: terminate the launched Chrome and delete
    the temporary profile, exactly as before.
    """
    if tab.persist:
        target_id = tab.current_target_id()
        if target_id is not None:
            _cdp_close_tab(tab.port, target_id)
        return
    _stop_chrome_process(tab.chrome_proc)
    shutil.rmtree(tab.profile_dir, ignore_errors=True)


def _page_target_id(context: Any, page: Any) -> str | None:
    """Return the CDP target id of a Playwright page, or None."""
    session = None
    try:
        session = context.new_cdp_session(page)
        info = session.send("Target.getTargetInfo")
        target_id = info["targetInfo"]["targetId"]
        return target_id if isinstance(target_id, str) else None
    except Exception:
        return None
    finally:
        if session is not None:
            try:
                session.detach()
            except Exception:
                pass


def _attach_attended_browser(playwright: Any) -> tuple[Any, Any, Any, _AutomationTab]:
    """Open this run's tab in the automation browser, wait for the operator's
    SSO/MFA (skipped when the session is still valid), then attach over CDP.

    Returns (browser, context, page, tab); the caller must pass tab to
    _release_automation_tab. Playwright's own launch() is avoided because its
    flag set terminates the browser process when it reaches the Leonardo
    Development host over the RND (Fortinet) VPN; a normally-launched Chrome
    with a loopback CDP port reaches the host reliably while keeping the
    session isolated in the dedicated automation profile.

    The login wait polls the CDP /json endpoint (which always reflects the
    live target list) restricted to this run's tab, rather than a held
    Playwright page reference: a cross-origin SSO redirect can replace the
    underlying CDP target, so a reference taken before login can go stale.
    Attaching only after this tab reaches tenant-management yields a fresh,
    valid page object, matched to this run's target id so another tab in the
    reused window is never used. Raises LoginTimeout if tenant-management is
    not reached in time.
    """
    tab = _open_automation_tab(playwright, TENANT_MANAGEMENT)
    try:
        if not _wait_for_tenant_management(tab.port, MAX_WAIT_SECONDS, tab=tab):
            raise LoginTimeout()
        browser = playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{tab.port}")
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        page = _find_live_page(context, tab)
        if page is None:
            try:
                browser.close()
            except Exception:
                pass
            raise RuntimeError("login_page_schema_unavailable")
        return browser, context, page, tab
    except BaseException:
        _release_automation_tab(tab)
        raise


@contextmanager
def _attended_page(playwright: Any):
    """Attach the attended browser and guarantee teardown; yield the page.

    _attach_attended_browser already releases its tab on its own failure, so
    teardown here only handles the attached (success) path. browser.close() on
    a connect_over_cdp browser only disconnects Playwright; it does not close
    the automation browser. A persisted automation profile keeps its window
    and session (only this run's tab is closed); a temporary profile is torn
    down completely.
    """
    browser, _context, page, tab = _attach_attended_browser(playwright)
    try:
        yield page
    finally:
        try:
            browser.close()
        except Exception:
            pass
        _release_automation_tab(tab)


def _find_live_page(context: Any, tab: _AutomationTab | None = None) -> Any:
    """Return the live page at the tenant-management URL, or None.

    A cross-origin SSO redirect can replace the underlying CDP target, leaving
    any previously-held page reference stale (its .url never advances past the
    login page). Re-scanning context.pages adopts the current live page. With
    ``tab`` only the page whose CDP target id is this run's tab is accepted,
    and anything other than exactly one such page returns None (fail closed).
    """
    if tab is None:
        for candidate in context.pages:
            try:
                url = candidate.url
            except Exception:
                continue
            if _is_tenant_management_url(url):
                return candidate
        return None
    target_id = tab.current_target_id()
    if target_id is None:
        return None
    matches = []
    for candidate in context.pages:
        try:
            url = candidate.url
        except Exception:
            continue
        if _is_tenant_management_url(url) and _page_target_id(context, candidate) == target_id:
            matches.append(candidate)
    return matches[0] if len(matches) == 1 else None


def check_leonardo_session() -> str:
    """Read-only Leonardo Development session check (the §10 bridge).

    Opens a new tab at tenant-management in the automation browser (reusing
    the running automation window, or launching it with the dedicated
    persisted profile) and classifies only that tab via CDP page targets.
    Returns "leonardo_session_active", "leonardo_session_expired", or
    "leonardo_session_unavailable" (plus fail-closed codes). It never fills,
    submits, or creates; it closes only its own tab and never deletes the
    persisted profile, so a valid session is reused by the next attended run.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError:
        return "playwright_runtime_unavailable"
    with sync_playwright() as playwright:
        try:
            tab = _open_automation_tab(playwright, TENANT_MANAGEMENT)
        except RuntimeError as error:
            return str(error)
        try:
            classification = _classify_leonardo_session(tab.port, SESSION_CHECK_SECONDS, tab=tab)
            if classification == "active" and SESSION_API_CHECK_ENABLED:
                return _api_session_check(playwright, tab)
            return {
                "active": "leonardo_session_active",
                "expired": "leonardo_session_expired",
                "unavailable": "leonardo_session_unavailable",
            }[classification]
        finally:
            _release_automation_tab(tab)


def bootstrap_leonardo_session(wait_seconds: float = MAX_WAIT_SECONDS) -> str:
    """Open the attended browser so the operator can complete SSO/MFA once.

    Opens a new tab at tenant-management in the automation browser (reused
    or launched with the dedicated persisted profile) and waits (bounded)
    until that tab is stably there: with a valid session this returns almost
    immediately; with an expired session the operator completes SSO/MFA in
    that tab and the wait then succeeds. It never fills, submits, or creates;
    it only establishes or refreshes the persisted session, then closes its
    own tab and leaves the automation window running.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError:
        return "playwright_runtime_unavailable"
    with sync_playwright() as playwright:
        try:
            tab = _open_automation_tab(playwright, TENANT_MANAGEMENT)
        except RuntimeError as error:
            return str(error)
        try:
            if not _wait_for_tenant_management(tab.port, wait_seconds, tab=tab):
                return "development_login_timeout"
            return "leonardo_session_bootstrapped"
        finally:
            _release_automation_tab(tab)


def _send_browser_close(port: int) -> None:
    """Ask the automation browser to exit via CDP Browser.close (best effort)."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
        try:
            browser.new_browser_cdp_session().send("Browser.close")
        except Exception:
            # The connection drops as the browser exits; the caller verifies.
            pass
        try:
            browser.close()
        except Exception:
            pass


def _close_automation_browser_at(profile_dir: Path, timeout_seconds: float = BROWSER_CLOSE_SECONDS) -> str:
    """Close the running automation browser for profile_dir, if any.

    Returns "automation_browser_not_running" (no verified instance),
    "automation_browser_closed" (Browser.close sent and the loopback endpoint
    verified gone), or "automation_browser_close_unavailable" (fail closed:
    the browser could not be closed or is still answering).
    """
    port = _verified_automation_port(profile_dir)
    if port is None:
        return "automation_browser_not_running"
    try:
        _send_browser_close(port)
    except Exception:
        return "automation_browser_close_unavailable"
    deadline = monotonic() + timeout_seconds
    while monotonic() < deadline:
        if _cdp_request(port, "/json/version") is None:
            return "automation_browser_closed"
        sleep(0.5)
    return "automation_browser_close_unavailable"


def close_automation_browser() -> str:
    """Close the reused automation Chrome window (ends the warm CDP exposure).

    The persisted profile (and therefore the Leonardo session) is retained;
    only the running browser exits. A temporary (non-persisted) profile never
    outlives a run, so there is nothing to close.
    """
    profile_dir, persist = leonardo_profile()
    if not persist:
        shutil.rmtree(profile_dir, ignore_errors=True)
        return "automation_browser_not_running"
    return _close_automation_browser_at(profile_dir)


def reset_leonardo_profile() -> bool:
    """Wipe the dedicated persisted Leonardo automation profile.

    Forces a fresh SSO/MFA on the next attended run. A running automation
    browser is closed first (CDP Browser.close) so the profile is not wiped
    underneath a live session; if it cannot be closed the reset fails closed
    and nothing is removed. Only removes the dedicated automation profile
    (never the operator's main Chrome profile). Returns True when the profile
    was removed (or was already absent).
    """
    profile_dir, persist = leonardo_profile()
    if not profile_dir.exists():
        return True
    if persist and _close_automation_browser_at(profile_dir) == "automation_browser_close_unavailable":
        return False
    for attempt in range(PROFILE_REMOVE_ATTEMPTS):
        shutil.rmtree(profile_dir, ignore_errors=True)
        if not profile_dir.exists():
            return True
        if attempt + 1 < PROFILE_REMOVE_ATTEMPTS:
            # Chrome can hold profile files briefly after its endpoint closes.
            sleep(1)
    return not profile_dir.exists()


def reset_runner_record(reference: str) -> bool:
    """Re-arm one completed, non-successful attended run for the same revision.

    Refuses to reset an in-flight run (no result yet) or a run that verified a
    created tenant (readback_verified), so a successful creation can never be
    re-run. Any other recorded result (a blocked or no-create outcome) removes
    the record so the operator may start again; the duplicate check still
    guards against an existing tenant.
    """
    if not REFERENCE.fullmatch(reference):
        raise ValueError("invalid_runner_state_record")
    state = load_runner_state()
    record = state.get(reference)
    if record is None:
        return True
    if "result" not in record:
        raise ValueError("runner_in_progress_cannot_be_reset")
    if record["result"] == "readback_verified":
        raise ValueError("runner_result_cannot_be_reset")
    if create_uncertain(record):
        raise ValueError("create_uncertain_cannot_be_reset")
    if renewal_uncertain(record):
        raise ValueError("renewal_uncertain_cannot_be_reset")
    del state[reference]
    _write_json_atomic(RUNNER_STATE_PATH, state)
    return True


def _locate_confirm_button(page: Any) -> Any | None:
    """Locate the single Add Account Confirm control, failing closed on ambiguity.

    The Confirm control is located by its exact accessible name. The exact
    label is confirmed on the first attended run; any zero or multiple match
    stops the runner before the form is submitted so an uncertain mutation
    never occurs. Diagnostics capture the live button names for diagnosis.
    """
    control = page.get_by_role("button", name="Confirm", exact=True)
    try:
        count = control.count()
    except Exception:
        return None
    if count == 1:
        return control
    return None


class RunLog:
    """Redacted, step-by-step local log of one attended run.

    Records each runner step and field outcome, plus browser-side signals
    (console errors/warnings, uncaught page errors, failed requests, and the
    method/path/status of Leonardo API calls) so a failed run can be diagnosed
    without re-running it. It never records cookies, headers, request or
    response bodies, or query strings, and every known source value (tenant
    name, domains, email) is replaced with a placeholder before it is stored.
    Failures are swallowed: logging must never change the runner's outcome.
    """

    def __init__(self, reference: str, mode: str, route: str = CE_ENGINE) -> None:
        self.reference = reference
        self.mode = mode
        # Recorded only for non-CE runs so the CE-only log format is unchanged.
        self.route = route
        self.started_on = datetime.now().isoformat(timespec="seconds")
        self.events: list[dict[str, str]] = []
        self.diagnostics: list[dict[str, Any]] = []
        self._redact: list[str] = []
        # Diagnose timeline (--diagnose-confirm): after each form step, record
        # Confirm's state and the form component's boolean hooks (no values),
        # and log every Leonardo API request as it starts.
        self.timeline = False
        self.timeline_page: Any = None
        self._in_timeline = False

    def _timeline_snapshot(self, step: str) -> None:
        if (not self.timeline or self.timeline_page is None or self._in_timeline
                or not step.startswith(TIMELINE_STEP_PREFIXES)):
            return
        self._in_timeline = True
        try:
            snapshot = self.timeline_page.evaluate(TIMELINE_SNAPSHOT_JS)
            self.event("timeline", "snapshot", step, snapshot if isinstance(snapshot, str) else "unreadable")
        except Exception:
            pass
        finally:
            self._in_timeline = False

    def add_redactions(self, *values: str) -> None:
        for value in values:
            if isinstance(value, str) and len(value.strip()) >= 3:
                self._redact.append(value.strip())
        self._redact.sort(key=len, reverse=True)

    def _clean(self, text: object) -> str:
        cleaned = " ".join(str(text).split())
        for value in self._redact:
            cleaned = re.sub(re.escape(value), "<value>", cleaned, flags=re.IGNORECASE)
        return cleaned[:RUN_LOG_DETAIL_CHARS]

    def event(self, step: str, outcome: str, field: str = "", detail: object = "") -> None:
        try:
            if len(self.events) >= RUN_LOG_MAX_EVENTS:
                return
            entry = {"t": datetime.now().isoformat(timespec="seconds"), "step": step, "outcome": outcome}
            if field:
                entry["field"] = field
            if detail:
                entry["detail"] = self._clean(detail)
            self.events.append(entry)
            if step in run_progress.MILESTONE_STEPS and self.reference != "-":
                run_progress.record_milestone(PROGRESS_PATH, self.reference, entry)
        except Exception:
            pass
        self._timeline_snapshot(step)

    def error(self, step: str, field: str, exc: BaseException) -> None:
        message = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
        self.event(step, "error", field, f"{type(exc).__name__}: {message}")

    def attach(self, page: Any) -> None:
        """Subscribe to browser-side signals on the attended page."""
        def _path(url: str) -> str:
            return _url_path(url) if url.startswith(DEVELOPMENT_ORIGIN) else "<other-origin>"

        def on_console(message: Any) -> None:
            try:
                if message.type in ("error", "warning"):
                    self.event("browser_console", message.type, detail=message.text)
            except Exception:
                pass

        def on_page_error(error: Any) -> None:
            self.event("browser_page_error", "error", detail=error)

        def on_request_failed(request: Any) -> None:
            try:
                self.event("browser_request_failed", "error", _path(request.url),
                           f"{request.method} {request.failure or ''}")
            except Exception:
                pass

        def on_response(response: Any) -> None:
            try:
                url = response.url
                if "/api/" in url or response.status >= 400:
                    self.event("browser_response", str(response.status), _path(url), response.request.method)
            except Exception:
                pass

        def on_request(request: Any) -> None:
            try:
                if "/api/" in request.url:
                    self.event("browser_request", "started", _path(request.url), request.method)
            except Exception:
                pass

        handlers = [("console", on_console), ("pageerror", on_page_error),
                    ("requestfailed", on_request_failed), ("response", on_response)]
        if self.timeline:
            handlers.append(("request", on_request))
        for name, handler in handlers:
            try:
                page.on(name, handler)
            except Exception:
                pass

    def write(self, result: str) -> None:
        """Append this run to the local log file (keeps the newest runs only)."""
        try:
            try:
                existing = json.loads(RUN_LOG_PATH.read_text(encoding="utf-8"))
                runs = existing.get("runs", []) if isinstance(existing, dict) else []
                if not isinstance(runs, list):
                    runs = []
            except (OSError, ValueError):
                runs = []
            entry: dict[str, Any] = {
                "reference": self.reference, "mode": self.mode, "started_on": self.started_on,
                "completed_on": datetime.now().isoformat(timespec="seconds"),
                "result": result, "events": self.events,
                "diagnostics": self.diagnostics[-RUN_LOG_MAX_DIAGNOSTICS:],
            }
            if self.route != CE_ENGINE:
                entry["route"] = str(self.route)[:64]
            runs.append(entry)
            _write_json_atomic(RUN_LOG_PATH, {
                "note": "Redacted attended-runner step log. No cookies, headers, bodies, query strings, or source values.",
                "runs": runs[-RUN_LOG_MAX_RUNS:],
            })
        except Exception:
            pass


_ACTIVE_RUN_LOG: RunLog | None = None
# Licence (start, end) as entered just before Confirm in the current create run.
_ENTERED_LICENSE: tuple[date, date] | None = None


def _log() -> RunLog:
    """The active run's log, or a throwaway log outside a run."""
    return _ACTIVE_RUN_LOG if _ACTIVE_RUN_LOG is not None else RunLog("-", "none")


def _locate_select(page: Any, label: str) -> Any | None:
    """Locate one Add Account <select> by its stable name attribute.

    The live form's selects carry no associated <label> (2026-09-29
    diagnostics), so a label lookup finds nothing; the name attribute is the
    stable contract. The label lookup remains as a fallback.
    """
    name = SELECT_NAMES.get(label)
    if name:
        try:
            control = page.locator(f'select[name="{name}"]')
            if control.count() == 1:
                return control
        except Exception:
            pass
    return _locate_form_field(page, label, "")


def _selected_option_text(control: Any) -> str:
    selected = control.evaluate(
        "el => el.options && el.selectedIndex >= 0 ? el.options[el.selectedIndex].textContent : ''")
    return " ".join(str(selected or "").split())


def _fill_text_control(page: Any, label: str, expected: str, step: str = "fill_text") -> tuple[str | None, Any]:
    """Fill one labelled text control and verify it kept the value."""
    log = _log()
    control = _locate_form_field(page, label, "")
    if control is None:
        log.event(step, "not_found", label)
        return "fill_form_schema_unavailable", None
    try:
        if not control.first.is_enabled():
            log.event(step, "disabled", label)
            return "fill_form_schema_unavailable", None
        control.first.fill(expected, timeout=FIELD_TIMEOUT_MS)
        actual = control.first.input_value()
    except Exception as exc:
        log.error(step, label, exc)
        return "fill_form_schema_unavailable", None
    if actual != expected:
        log.event(step, "mismatch", label)
        return "fill_value_mismatch", None
    log.event(step, "ok", label)
    return None, control


def _text_control_value(page: Any, label: str) -> str | None:
    """Re-read one labelled text control; None when missing or unreadable."""
    control = _locate_form_field(page, label, "")
    if control is None:
        return None
    try:
        value = control.first.input_value()
    except Exception:
        return None
    return value if isinstance(value, str) else None


def _verify_blank_text(page: Any, label: str) -> str | None:
    """Verify a control the plan leaves empty is present and empty."""
    control = _locate_form_field(page, label, "")
    if control is None:
        _log().event("verify_blank", "not_found", label)
        return "fill_form_schema_unavailable"
    value = _text_control_value(page, label)
    if value is None:
        _log().event("verify_blank", "unreadable", label)
        return "fill_form_schema_unavailable"
    if value.strip():
        _log().event("verify_blank", "not_empty", label)
        return "fill_value_mismatch"
    _log().event("verify_blank", "ok", label)
    return None


def _verify_operator_account_empty(page: Any) -> str | None:
    """Verify the Operator Account react-select has no selection (Dev skip).

    The control must resolve to exactly one input, its typed value must be
    empty, and its select container must hold no selected-value element.
    Anything unreadable fails closed; no value is ever entered.
    """
    log = _log()
    try:
        control = page.locator(OPERATOR_ACCOUNT_INPUT_SELECTOR)
        if control.count() != 1:
            log.event("verify_operator_account", "not_found", detail=f"count={control.count()}")
            return "fill_form_schema_unavailable"
        typed = control.first.input_value()
        selected = control.first.evaluate(
            """el => {
                const box = el.closest('[class*="container"]') || el.parentElement;
                if (!box) return -1;
                return box.querySelectorAll('[class*="multiValue"], [class*="multi-value"], '
                    + '[class*="singleValue"], [class*="single-value"]').length;
            }""")
    except Exception as exc:
        log.error("verify_operator_account", "Operator Account", exc)
        return "fill_form_schema_unavailable"
    if not isinstance(selected, int) or selected < 0:
        log.event("verify_operator_account", "unreadable")
        return "fill_form_schema_unavailable"
    if (typed or "").strip() or selected:
        log.event("verify_operator_account", "not_empty", detail=f"selected={selected}")
        return "fill_value_mismatch"
    log.event("verify_operator_account", "ok")
    return None


def _locate_advanced_text(page: Any, label: str) -> Any | None:
    """Locate one Advanced options input by its label, failing closed.

    Live probe 2026-09-29: "Maximum scan Duration (hours)" is a type=number
    input with no name, id, or data-am; its label is the <label> of the
    enclosing .MuiFormControl-root. The accessible-label lookups are tried
    first, then that enclosing form-control label (exactly one input).
    """
    control = _locate_form_field(page, label, "")
    if control is not None:
        return control
    try:
        escaped = label.replace("\\", "\\\\").replace('"', '\\"')
        control = page.locator(
            f'.MuiFormControl-root:has(> label:text-is("{escaped}")) input:not([type=hidden])')
        if control.count() == 1:
            return control
    except Exception:
        return None
    return None


def _fill_advanced_texts(page: Any, advanced_texts: dict[str, str]) -> str | None:
    """Fill the Advanced options text controls (Maximum scan Duration).

    The section is already expanded (the advanced toggles resolved). The live
    default (24) is overwritten and re-read. A missing or ambiguous control
    stops the run with max_scan_duration_schema_unavailable and a log event.
    """
    log = _log()
    for label, expected in advanced_texts.items():
        control = _locate_advanced_text(page, label)
        if control is None:
            log.event("max_scan_duration", "not_found", label)
            return "max_scan_duration_schema_unavailable"
        try:
            if not control.first.is_enabled():
                log.event("max_scan_duration", "disabled", label)
                return "max_scan_duration_schema_unavailable"
            control.first.fill(expected, timeout=FIELD_TIMEOUT_MS)
            actual = control.first.input_value()
        except Exception as exc:
            log.error("max_scan_duration", label, exc)
            return "max_scan_duration_schema_unavailable"
        if actual != expected:
            log.event("max_scan_duration", "mismatch", label)
            return "fill_value_mismatch"
        log.event("max_scan_duration", "ok", label)
    return None


def _advanced_text_value(page: Any, label: str) -> str | None:
    control = _locate_advanced_text(page, label)
    try:
        value = control.first.input_value() if control is not None else None
    except Exception:
        return None
    return value if isinstance(value, str) else None


def _fill_add_account_form(page: Any, plan: dict[str, Any]) -> tuple[str | None, Any]:
    """Fill the Add Account form for any route plan, logging every field outcome.

    Order: early selects (they can reset dependent controls), expand Advanced
    options, toggles (dependent controls such as the Leaked Credentials
    interval and domains may only be enabled once their toggle is on), the
    optional Advanced options texts, the remaining selects, text fields, the
    optional blank-control and Operator Account checks, license dates, then a
    final re-read of every toggle, select, date, and optional control before
    Confirm. Each control must resolve to exactly one enabled element and keep
    the value set. The optional keys (advanced_texts, blank_texts,
    operator_account_empty) are absent from the CE-only plan, whose fill is
    unchanged. Returns (failure_code, company_name_control); failure_code is
    None on success.
    """
    log = _log()
    early = {label: option for label, option in plan["selects"].items() if label in EARLY_SELECTS}
    late = {label: option for label, option in plan["selects"].items() if label not in EARLY_SELECTS}
    for label, option in early.items():
        failure = _fill_select(page, label, option)
        if failure:
            return failure, None
    # Controls the plan expects the form to have removed (e.g. Scan now once a
    # scanning schedule is set) must really be gone.
    for key in plan.get("absent_checkboxes") or ():
        if _checkbox_count(page, key) != 0:
            log.event("absent_toggle", "present", key)
            return "fill_form_schema_unavailable", None
        log.event("absent_toggle", "ok", key)
    if not _expand_advanced_options(page, plan["checkboxes"]):
        return "fill_form_schema_unavailable", None
    for key, target in plan["checkboxes"].items():
        if not _set_checkbox(page, key, target):
            log.event("fill_toggle", "failed", key, f"target={'on' if target else 'off'}")
            return "fill_form_schema_unavailable", None
        log.event("fill_toggle", "ok", key)
    advanced_texts = plan.get("advanced_texts") or {}
    if advanced_texts:
        failure = _fill_advanced_texts(page, advanced_texts)
        if failure:
            return failure, None
    for label, option in late.items():
        failure = _fill_select(page, label, option)
        if failure:
            return failure, None
    company_control = None
    for label, expected in plan["texts"].items():
        failure, control = _fill_text_control(page, label, expected)
        if failure:
            return failure, None
        if label == "Company name":
            company_control = control
    for label in plan.get("blank_texts") or ():
        failure = _verify_blank_text(page, label)
        if failure:
            return failure, None
    if plan.get("operator_account_empty"):
        failure = _verify_operator_account_empty(page)
        if failure:
            return failure, None
    for key in ("license_start", "license_end"):
        if not _fill_license_date(page, key, plan[key]):
            log.event("fill_date", "failed", key)
            return "fill_form_schema_unavailable", None
        log.event("fill_date", "ok", key)
    # Final re-read before Confirm: a later change must not have flipped an
    # earlier toggle or select (e.g. a dependent control resetting another).
    for key, target in plan["checkboxes"].items():
        control = _locate_checkbox(page, key)
        try:
            ok = control is not None and control.first.is_checked() == target
        except Exception:
            ok = False
        if not ok:
            log.event("verify_toggle", "mismatch", key)
            return "fill_value_mismatch", None
    for label, option in plan["selects"].items():
        control = _locate_select(page, label)
        try:
            ok = control is not None and _selected_option_text(control.first) == option
            if not ok and control is not None and label == "Country":
                # Same alias rule as _fill_select ("United States" is listed as e.g. "United States of America").
                labels = [t for t in control.first.locator("option").all_text_contents() if isinstance(t, str)]
                ok = _selected_option_text(control.first) == country_option_label(labels, option)
        except Exception:
            ok = False
        if not ok:
            log.event("verify_select", "mismatch", label)
            return "fill_value_mismatch", None
    for key in ("license_start", "license_end"):
        if not _license_date_kept(page, key, plan[key]):
            log.event("verify_date", "mismatch", key)
            return "fill_value_mismatch", None
    for label, expected in advanced_texts.items():
        if _advanced_text_value(page, label) != expected:
            log.event("verify_text", "mismatch", label)
            return "fill_value_mismatch", None
    for label in plan.get("blank_texts") or ():
        value = _text_control_value(page, label)
        if value is None or value.strip():
            log.event("verify_blank", "mismatch", label)
            return "fill_value_mismatch", None
    if plan.get("operator_account_empty") and _verify_operator_account_empty(page) is not None:
        return "fill_value_mismatch", None
    for key in plan.get("absent_checkboxes") or ():
        if _checkbox_count(page, key) != 0:
            log.event("verify_absent", "present", key)
            return "fill_value_mismatch", None
    log.event("verify_form", "ok")
    return None, company_control


def _checkbox_count(page: Any, key: str) -> int:
    """How many controls match one checkbox key (-1 when the lookup fails)."""
    try:
        if key == "scan_now":
            return page.get_by_role("checkbox", name="primary checkbox", exact=True).count()
        return page.locator(f'input[type=checkbox][name="{key}"]').count()
    except Exception:
        return -1


# The CE-only name is kept for callers and tests; the CE plan has none of the
# optional keys, so its fill order and events are unchanged.
_fill_ce_form = _fill_add_account_form


def _expand_advanced_options(page: Any, checkboxes: dict[str, bool]) -> bool:
    """Expand the collapsed "Advanced options" section when the plan needs it.

    Idempotent: the section is opened only while an advanced toggle cannot be
    found, so a section the form already shows open is never collapsed. Fails
    closed (False) when the button is missing or the toggles never appear.
    """
    needed = [key for key in checkboxes if key in ADVANCED_TOGGLES_OFF]
    if not needed:
        return True
    log = _log()
    probe = needed[0]
    if _locate_checkbox(page, probe) is not None:
        log.event("advanced_options", "already_open")
        return True
    try:
        button = page.locator(ADD_ACCOUNT_MODAL_SELECTOR).get_by_text(ADVANCED_OPTIONS_TEXT, exact=True)
        if button.count() < 1:
            log.event("advanced_options", "button_not_found")
            return False
        button.first.click(timeout=FIELD_TIMEOUT_MS)
    except Exception as exc:
        log.error("advanced_options", "click", exc)
        return False
    for _poll in range(ADVANCED_EXPAND_POLLS):
        if all(_locate_checkbox(page, key) is not None for key in needed):
            log.event("advanced_options", "expanded")
            return True
        page.wait_for_timeout(100)
    missing = [key for key in needed if _locate_checkbox(page, key) is None]
    log.event("advanced_options", "toggles_missing", detail=",".join(missing))
    return False


def _confirm_enabled(page: Any, confirm: Any) -> bool:
    """Wait briefly for Confirm to enable; on failure log which fields are invalid.

    Only field identifiers (name, id, data-am, associated label) of controls
    marked invalid are logged — never their values.
    """
    for _poll in range(CONFIRM_ENABLE_POLLS):
        try:
            if confirm.first.is_enabled():
                return True
        except Exception:
            pass
        page.wait_for_timeout(250)
    try:
        invalid = page.evaluate(
            """() => Array.from(document.querySelectorAll('[aria-invalid="true"], .Mui-error input, .Mui-error select'))
                .slice(0, 20).map(el => {
                    const label = el.id ? document.querySelector('label[for="' + CSS.escape(el.id) + '"]') : null;
                    return [el.getAttribute('name'), el.getAttribute('data-am'), label ? label.textContent : '']
                        .filter(Boolean).join('/').slice(0, 80);
                })""")
    except Exception:
        invalid = []
    _log().event("confirm_enable", "disabled", detail="invalid=" + ",".join(str(i) for i in (invalid or [])))
    _log_form_validation(page)
    _log_form_field_errors(page)
    return False


LICENSE_START_FALLBACK_DAYS = 1


def _license_date_value(page: Any, key: str) -> date | None:
    control = _locate_license_date(page, key)
    try:
        return _parse_display_date(control.first.input_value()) if control is not None else None
    except Exception:
        return None


def _ensure_confirm_enabled(page: Any, confirm: Any, plan: dict[str, Any], *, allow_start_fallback: bool = True) -> bool:
    """Wait for Confirm; if it stays disabled, retry once with the start one day earlier.

    Live 2026-09-30 (CO-0649, operator-verified by hand): Leonardo Development
    accepted the run day (Sep 30) in the start-date picker but kept Confirm
    disabled with no field error; Sep 29 enabled it. Owner decision
    2026-09-30 (option D): use the latest day Leonardo accepts, at most
    LICENSE_START_FALLBACK_DAYS before the run day. The start is re-picked,
    both dates are re-read (the expiration must be unchanged), and the runner
    continues only if Confirm then enables. The plan's license_start is
    updated to the date actually entered. Confirm is never clicked here.
    """
    if _confirm_enabled(page, confirm):
        return True
    if not allow_start_fallback:
        # Edit mode (renewals): the tenant's start date is never changed, so there is no fallback.
        _log().event("license_start_fallback", "disabled_in_edit_mode")
        return False
    log = _log()
    start, end = plan.get("license_start"), plan.get("license_end")
    if not isinstance(start, date) or not isinstance(end, date):
        return False
    for back in range(1, LICENSE_START_FALLBACK_DAYS + 1):
        earlier = start - timedelta(days=back)
        log.event("license_start_fallback", "retry", detail=f"start={earlier.isoformat()}")
        if not _fill_license_date(page, "license_start", earlier):
            log.event("license_start_fallback", "pick_failed", detail=f"start={earlier.isoformat()}")
            return False
        shown_start, shown_end = _license_date_value(page, "license_start"), _license_date_value(page, "license_end")
        if shown_start != earlier or shown_end != end:
            log.event("license_start_fallback", "dates_mismatch",
                      detail=f"start_ok={shown_start == earlier} end_ok={shown_end == end}")
            return False
        if _confirm_enabled(page, confirm):
            plan["license_start"] = earlier
            log.event("license_start_fallback", "confirm_enabled",
                      detail=f"start={earlier.isoformat()} end={end.isoformat()}")
            return True
    log.event("license_start_fallback", "still_disabled")
    return False


# Domains and email addresses in form messages are redacted before logging,
# on top of the run log's own redaction of every known source value.
_DOMAIN_TOKEN = re.compile(r"(?i)[\w.+-]+@[\w-]+(?:\.[\w-]+)+|\b(?:[a-z0-9-]+\.)+[a-z]{2,}\b")


def _redact_domains(text: object) -> str:
    return _DOMAIN_TOKEN.sub("<domain>", str(text))


def _log_form_validation(page: Any, stage: str = "") -> None:
    """Log the open form's validation state without any field value.

    For each visible control that is flagged (required and empty,
    aria-invalid, inside .Mui-error, failing the browser's constraint
    validation, or disabled) its label/name and flags are logged; number
    inputs always report their min/max/step. Visible error/helper texts and
    the Confirm control's disabled/title attributes are logged too. Values are
    only tested for emptiness in the page and never returned. Best effort:
    diagnostics never change the runner's outcome.
    """
    log = _log()
    try:
        report = page.evaluate(
            """(modalSelector) => {
                const root = document.querySelector(modalSelector) || document;
                const safe = (fn) => { try { return fn(); } catch (e) { return ''; } };
                const labelOf = (el) => {
                    let t = el.id ? safe(() => {
                        const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
                        return l ? l.textContent : '';
                    }) : '';
                    if (!t) t = safe(() => { const w = el.closest('label'); return w ? w.textContent : ''; });
                    if (!t) t = safe(() => {
                        const box = el.closest('.MuiFormControl-root');
                        const l = box ? box.querySelector('label') : null;
                        return l ? l.textContent : '';
                    });
                    return (t || '').replace(/\\s+/g, ' ').trim();
                };
                const controls = [];
                for (const el of root.querySelectorAll('input, select, textarea')) {
                    if (el.type === 'hidden') continue;
                    const name = (labelOf(el) || el.getAttribute('name') || el.getAttribute('placeholder')
                        || el.getAttribute('data-am') || el.tagName.toLowerCase()).slice(0, 80);
                    const flags = [];
                    const empty = el.type !== 'checkbox' && !String(el.value || '').trim();
                    if (el.required && empty) flags.push('required-empty');
                    if (el.getAttribute('aria-invalid') === 'true') flags.push('aria-invalid');
                    if (el.closest('.Mui-error')) flags.push('mui-error');
                    if (typeof el.checkValidity === 'function' && !el.checkValidity())
                        flags.push('invalid:' + String(el.validationMessage || '').slice(0, 100));
                    if (el.disabled) flags.push('disabled');
                    if (el.type === 'number') flags.push('min=' + el.min, 'max=' + el.max, 'step=' + el.step);
                    if (flags.length) controls.push(name + ' [' + flags.join(';') + ']');
                }
                // Settings dropdowns: the selected option text (never Country,
                // which is source data) and whether the control is disabled.
                const selects = [];
                for (const el of root.querySelectorAll('select')) {
                    const name = el.getAttribute('name') || labelOf(el) || 'select';
                    if (name === 'accountCountry') continue;
                    const opt = el.selectedIndex >= 0 ? el.options[el.selectedIndex] : null;
                    selects.push(name.slice(0, 60) + '=' + (opt ? String(opt.textContent || '').trim().slice(0, 60) || '<blank>' : '<none>')
                        + (el.disabled ? ' (disabled)' : '') + ' options=' + el.options.length);
                }
                const messages = [];
                const selector = '.Mui-error, .MuiFormHelperText-root, [role="alert"], [class*="error" i], '
                    + '[class*="invalid" i], [class*="warning" i]';
                for (const el of root.querySelectorAll(selector)) {
                    if (el.offsetParent === null) continue;
                    const text = (el.textContent || '').replace(/\\s+/g, ' ').trim();
                    if (text && text.length <= 200 && !messages.includes(text)) messages.push(text.slice(0, 120));
                    if (messages.length >= 20) break;
                }
                let buttons = Array.from(root.querySelectorAll('button'))
                    .filter(b => (b.textContent || '').trim() === 'Confirm');
                if (!buttons.length) buttons = Array.from(document.querySelectorAll('button'))
                    .filter(b => (b.textContent || '').trim() === 'Confirm');
                const confirm = buttons.slice(0, 3).map(b => 'disabled=' + b.disabled
                    + ' aria-disabled=' + b.getAttribute('aria-disabled')
                    + ' title=' + String(b.getAttribute('title')
                        || (b.parentElement && b.parentElement.getAttribute('title')) || '').slice(0, 100));
                return {controls: controls.slice(0, 60), selects: selects.slice(0, 20), messages: messages, confirm: confirm};
            }""",
            ADD_ACCOUNT_MODAL_SELECTOR)
    except Exception as exc:
        log.error("form_validation", stage or "report", exc)
        return
    if not isinstance(report, dict):
        log.event("form_validation", "unreadable", stage)
        return
    for kind in ("controls", "selects", "messages", "confirm"):
        items = report.get(kind)
        for item in (items if isinstance(items, list) else [])[:60]:
            log.event("form_validation", kind.rstrip("s"), stage, _redact_domains(item))
    log.event("form_validation", "reported", stage,
              "controls={} messages={}".format(len(report.get("controls") or []), len(report.get("messages") or [])))


def _log_react_form_state(page: Any, stage: str = "") -> None:
    """Log the React form library's own validation state, without values.

    Walks the React fiber tree up from the Confirm button (bounded) and
    reports (a) any ``errors`` object found in component props, hook state,
    or context (Formik / react-hook-form style) as field paths with their
    messages, (b) scalar form flags such as isValid/dirty, and (c) boolean
    props named like valid/disabled/error on the Confirm button's ancestors.
    ``values`` are never read. Messages are domain-redacted and the run log
    also redacts every known source value. Best effort only.
    """
    log = _log()
    try:
        state = page.evaluate(
            """(modalSelector) => {
                const out = {errors: [], flags: [], props: [], sources: []};
                const button = Array.from(document.querySelectorAll('button'))
                    .find(b => (b.textContent || '').trim() === 'Confirm');
                const start = button || document.querySelector(modalSelector);
                if (!start) { out.flags.push('no-start-element'); return out; }
                const key = Object.keys(start).find(k => k.startsWith('__reactFiber$')
                    || k.startsWith('__reactInternalInstance$'));
                if (!key) { out.flags.push('no-react-fiber'); return out; }
                const seen = new WeakSet();
                const flatten = (obj, path, depth) => {
                    if (out.errors.length >= 40 || depth > 5 || obj === null || obj === undefined) return;
                    if (typeof obj === 'string') { out.errors.push(path + ': ' + obj.slice(0, 100)); return; }
                    if (typeof obj !== 'object') { out.errors.push(path + ': ' + String(obj).slice(0, 40)); return; }
                    if (typeof obj.message === 'string') { out.errors.push(path + ': ' + obj.message.slice(0, 100)); return; }
                    for (const k of Object.keys(obj).slice(0, 60)) {
                        if (k === 'ref' || k.startsWith('_')) continue;
                        flatten(obj[k], path ? path + '.' + k : k, depth + 1);
                    }
                };
                const flagKeys = ['isValid', 'dirty', 'isDirty', 'isSubmitting', 'isValidating', 'submitCount', 'valid'];
                const inspect = (obj, where, depth) => {
                    if (!obj || typeof obj !== 'object' || depth > 2) return;
                    if (seen.has(obj)) return;
                    seen.add(obj);
                    if (obj.errors && typeof obj.errors === 'object' && !Array.isArray(obj.errors)) {
                        out.sources.push(where + '.errors keys=' + Object.keys(obj.errors).length);
                        flatten(obj.errors, '', 0);
                    }
                    for (const k of flagKeys) {
                        if (k in obj && ['boolean', 'number'].includes(typeof obj[k])) out.flags.push(where + '.' + k + '=' + obj[k]);
                    }
                    for (const k of ['formik', 'formState', '_formState', 'form', 'control']) {
                        if (obj[k] && typeof obj[k] === 'object') inspect(obj[k], where + '.' + k, depth + 1);
                    }
                };
                const typeName = (f) => (f.type && (f.type.displayName || f.type.name))
                    || (typeof f.type === 'string' ? f.type : '?');
                let fiber = start[key];
                for (let depth = 0; fiber && depth < 60; depth++, fiber = fiber.return) {
                    const name = depth + ':' + typeName(fiber);
                    const props = fiber.memoizedProps;
                    inspect(props, name + '.props', 0);
                    if (depth < 12 && props && typeof props === 'object') {
                        for (const k of Object.keys(props)) {
                            if (typeof props[k] === 'boolean'
                                    && /valid|disabl|error|dirty|submit|ready|complete|missing|required|allow/i.test(k))
                                out.props.push(name + '.' + k + '=' + props[k]);
                        }
                    }
                    let hook = fiber.memoizedState;
                    inspect(hook, name + '.state', 0);
                    for (let i = 0; hook && typeof hook === 'object' && 'next' in hook && i < 40; i++, hook = hook.next) {
                        inspect(hook.memoizedState, name + '.hook' + i, 0);
                    }
                    let context = fiber.dependencies && fiber.dependencies.firstContext;
                    for (let j = 0; context && j < 10; j++, context = context.next) {
                        inspect(context.memoizedValue, name + '.context' + j, 0);
                    }
                }
                const unique = (list, n) => Array.from(new Set(list)).slice(0, n);
                return {errors: unique(out.errors, 40), flags: unique(out.flags, 30),
                        props: unique(out.props, 30), sources: unique(out.sources, 10)};
            }""",
            ADD_ACCOUNT_MODAL_SELECTOR)
    except Exception as exc:
        log.error("react_form_state", stage or "report", exc)
        return
    if not isinstance(state, dict):
        log.event("react_form_state", "unreadable", stage)
        return
    for kind in ("sources", "errors", "flags", "props"):
        items = state.get(kind)
        for item in (items if isinstance(items, list) else [])[:40]:
            text = str(item)
            if kind == "errors" and ": " in text:
                # "field.path: message" - only the message can carry data.
                path, message = text.split(": ", 1)
                text = path + ": " + _redact_domains(message)
            # sources/flags/props are code identifiers (component.prop=bool).
            log.event("react_form_state", kind.rstrip("s"), stage, text)
    log.event("react_form_state", "reported", stage,
              "errors={} flags={}".format(len(state.get("errors") or []), len(state.get("flags") or [])))


def _log_react_component_keys(page: Any, stage: str = "") -> None:
    """Log the shape of the components above Confirm: names and booleans only.

    For the first ancestors of the Confirm button: each component's prop
    names (booleans with their value, other types as their type name) and
    each hook state's keys (booleans with value). Strings, numbers, and
    nested values are never returned. Used to spot an internal validity flag
    when the form library keeps no errors object.
    """
    log = _log()
    try:
        shapes = page.evaluate(
            """() => {
                const button = Array.from(document.querySelectorAll('button'))
                    .find(b => (b.textContent || '').trim() === 'Confirm');
                if (!button) return ['no-confirm-button'];
                const key = Object.keys(button).find(k => k.startsWith('__reactFiber$')
                    || k.startsWith('__reactInternalInstance$'));
                if (!key) return ['no-react-fiber'];
                const describe = (v) => typeof v === 'boolean' ? String(v)
                    : v === null ? 'null' : Array.isArray(v) ? 'array' : typeof v;
                const shape = (obj, limit) => Object.keys(obj).slice(0, limit)
                    .map(k => k + ':' + describe(obj[k])).join(',');
                const out = [];
                let fiber = button[key];
                for (let depth = 0; fiber && depth < 18; depth++, fiber = fiber.return) {
                    if (typeof fiber.type === 'string') continue;  // host elements
                    const name = (fiber.type && (fiber.type.displayName || fiber.type.name)) || '?';
                    const props = fiber.memoizedProps;
                    if (props && typeof props === 'object')
                        out.push(depth + ':' + name + ' props{' + shape(props, 40) + '}');
                    let hook = fiber.memoizedState;
                    for (let i = 0; hook && typeof hook === 'object' && 'next' in hook && i < 40; i++, hook = hook.next) {
                        const v = hook.memoizedState;
                        if (typeof v === 'boolean') out.push(depth + ':' + name + ' hook' + i + '=' + v);
                        else if (v && typeof v === 'object' && !Array.isArray(v) && !('current' in v)
                                 && !('deps' in v) && Object.keys(v).length <= 60)
                            out.push(depth + ':' + name + ' hook' + i + '{' + shape(v, 60) + '}');
                    }
                    if (out.length >= 60) break;
                }
                return out.slice(0, 60);
            }""")
    except Exception as exc:
        log.error("react_component_keys", stage or "report", exc)
        return
    for item in (shapes if isinstance(shapes, list) else [])[:60]:
        log.event("react_component_keys", "shape", stage, str(item))


def _log_form_field_errors(page: Any, stage: str = "") -> None:
    """Log the Add Account component's own per-field error slots, without values.

    Live 2026-09-30: the Add Account component keeps the whole form in one
    hook state object with a "<field>Error" key beside each field. For every
    such object above the Confirm button this logs (a) each error slot that
    is set, with its message (domain-redacted), and (b) the names of fields
    whose value is empty (never the values themselves). One event per item
    so nothing is truncated.
    """
    log = _log()
    try:
        found = page.evaluate(
            """() => {
                const button = Array.from(document.querySelectorAll('button'))
                    .find(b => (b.textContent || '').trim() === 'Confirm');
                if (!button) return {note: 'no-confirm-button'};
                const key = Object.keys(button).find(k => k.startsWith('__reactFiber$')
                    || k.startsWith('__reactInternalInstance$'));
                if (!key) return {note: 'no-react-fiber'};
                const isEmpty = (v) => v === undefined || v === null || v === ''
                    || (Array.isArray(v) && v.length === 0);
                const states = [];
                let fiber = button[key];
                for (let depth = 0; fiber && depth < 30; depth++, fiber = fiber.return) {
                    let hook = fiber.memoizedState;
                    for (let i = 0; hook && typeof hook === 'object' && 'next' in hook && i < 60; i++, hook = hook.next) {
                        const v = hook.memoizedState;
                        if (!v || typeof v !== 'object' || Array.isArray(v)) continue;
                        const keys = Object.keys(v);
                        const errorKeys = keys.filter(k => /Error$/.test(k));
                        if (!errorKeys.length) continue;
                        const set = errorKeys.filter(k => !isEmpty(v[k]) && v[k] !== false).map(k => {
                            const e = v[k];
                            const msg = typeof e === 'string' ? e
                                : (e && typeof e.message === 'string') ? e.message
                                : (typeof e === 'boolean' ? String(e) : typeof e);
                            return k + ': ' + String(msg).slice(0, 120);
                        });
                        const empty = keys.filter(k => !/Error$/.test(k) && isEmpty(v[k]));
                        states.push({where: depth + ':hook' + i, fields: keys.length - errorKeys.length,
                                     errorSlots: errorKeys.length, set: set, empty: empty.slice(0, 80)});
                    }
                }
                return {states: states.slice(0, 5)};
            }""")
    except Exception as exc:
        log.error("form_field_errors", stage or "report", exc)
        return
    if not isinstance(found, dict):
        log.event("form_field_errors", "unreadable", stage)
        return
    if found.get("note"):
        log.event("form_field_errors", "unavailable", stage, str(found["note"]))
        return
    states = found.get("states") if isinstance(found.get("states"), list) else []
    if not states:
        log.event("form_field_errors", "no_error_state", stage)
    for state in states:
        if not isinstance(state, dict):
            continue
        where = str(state.get("where", ""))
        log.event("form_field_errors", "state", stage,
                  f"{where} fields={state.get('fields')} error_slots={state.get('errorSlots')} "
                  f"set={len(state.get('set') or [])} empty={len(state.get('empty') or [])}")
        for item in state.get("set") or []:
            text = str(item)
            name, _sep, message = text.partition(": ")
            log.event("form_field_errors", "error_set", stage, f"{where} {name}: {_redact_domains(message)}")
        for name in state.get("empty") or []:
            log.event("form_field_errors", "empty_field", stage, f"{where} {name}")


def _diagnose_alternate_domain_searches(page: Any, search: Any, source: Any, tenant_name: str) -> None:
    """Read-only tenant search for each alternate domain (diagnose only).

    Logs, per alternate domain by position (never the value), the server's
    row count and whether a row matches that domain exactly. It never blocks
    the run: the main duplicate check is unchanged.
    """
    log = _log()
    for index, domain in enumerate(getattr(source, "alternate_domains", ()) or (), start=1):
        name = f"alternate_{index}"
        searched = _search_tenants(page, search, domain)
        if searched is None:
            log.event("diagnose_alt_domain_search", "unavailable", name)
            continue
        verdict = _api_duplicate(searched, tenant_name, domain)
        log.event("diagnose_alt_domain_search", verdict, name, f"rows={len(searched.rows)} total={searched.total_count}")


def _diagnose_cumulative(page: Any, confirm: Any, plan: dict[str, Any]) -> list[str]:
    """Apply CE-like changes in cumulative groups (never Leaked Credentials or
    Phishing), checking Confirm after each group. Not undone: the form is
    cancelled right after. Returns the group names that left Confirm enabled."""
    log = _log()
    texts = plan.get("texts", {})
    enabled_after: list[str] = []

    def group(name: str, steps: list[Any]) -> None:
        applied = 0
        for step in steps:
            try:
                applied += 1 if step() else 0
            except Exception as exc:
                log.error("diagnose_group", name, exc)
        enabled = _confirm_is_enabled_now(page, confirm)
        log.event("diagnose_group", "enables_confirm" if enabled else "no_change", name, f"applied={applied}/{len(steps)}")
        if enabled:
            enabled_after.append(name)

    numbers = [lambda label=label: _set_text_value(page, label, "1")
               for label in ("Number of assets", "Number of domains", "Number of subdomains") if label in texts]
    if SURFACE_MAX_SCAN_DURATION_LABEL in plan.get("advanced_texts", {}):
        numbers.append(lambda: _set_text_value(page, SURFACE_MAX_SCAN_DURATION_LABEL, "24", advanced=True))
    group("numbers_ce_like", numbers)
    keep_on = {"mfaRequired", "provisioningEnabled", "subDomainsNumberAllowed"}  # ON in the CE plan too
    group("surface_toggles_off", [lambda key=key: _set_checkbox(page, key, False)
                                  for key, target in plan.get("checkboxes", {}).items()
                                  if target is True and key not in keep_on and key not in DIAGNOSE_NEVER_ENABLE])
    if ALTERNATE_DOMAINS_LABEL in texts:
        group("alternate_domains_blank", [lambda: _set_text_value(page, ALTERNATE_DOMAINS_LABEL, "")])
    if plan.get("selects", {}).get("Scanning interval") not in (None, "None"):
        group("interval_none_scan_now_off", [lambda: _fill_select(page, "Scanning interval", "None") is None,
                                             lambda: _set_checkbox(page, "scan_now", False)])
    log.event("diagnose_cumulative", "enabled" if enabled_after else "still_disabled", detail=",".join(enabled_after))
    return enabled_after


def _confirm_is_enabled_now(page: Any, confirm: Any) -> bool:
    page.wait_for_timeout(DIAGNOSE_SETTLE_MS)
    try:
        return bool(confirm.first.is_enabled())
    except Exception:
        return False


def _set_text_value(page: Any, label: str, value: str, *, advanced: bool = False) -> bool:
    control = _locate_advanced_text(page, label) if advanced else _locate_form_field(page, label, "")
    if control is None:
        return False
    try:
        control.first.fill(value, timeout=FIELD_TIMEOUT_MS)
        return control.first.input_value() == value
    except Exception:
        return False


def _touch_form_fields(page: Any) -> bool:
    """Focus and blur each editable control once (the form's own touched validation).

    Read-only date inputs are skipped so no picker opens; nothing is typed.
    """
    try:
        page.evaluate(
            """(modalSelector) => {
                const root = document.querySelector(modalSelector) || document;
                for (const el of root.querySelectorAll('input:not([type=hidden]):not([readonly]), select, textarea')) {
                    try { el.focus(); el.blur(); } catch (e) {}
                }
            }""",
            ADD_ACCOUNT_MODAL_SELECTOR)
        return True
    except Exception:
        return False


LC_SCANNED_DOMAINS_LABEL = "Leaked Credentials scanned domains (Comma Separated Values)"


def _prefill_dormant_lc_domains(page: Any, domain: str, step: str = "lc_domains_prefill") -> bool:
    """Set the dormant Leaked Credentials domain while keeping LC OFF.

    Live 2026-09-30 (CO-0649): Leonardo's Confirm check requires
    leakedCredentialsScannedDomains even with Leaked Credentials OFF, and the
    field is disabled while LC is OFF. The toggle is switched ON only inside
    the unsaved form to make the field editable, the primary domain is
    entered, and the toggle is switched back OFF and re-verified OFF. Returns
    True only when LC is OFF again and the field kept the domain; whatever
    happens, it tries to leave LC OFF.
    """
    log = _log()
    ok = False
    try:
        if not _set_checkbox(page, "leakedCredentialsAllowed", True):
            log.event(step, "lc_toggle_unavailable")
            return False
        filled = _set_text_value(page, LC_SCANNED_DOMAINS_LABEL, domain)
        log.event(step, "domain_set" if filled else "domain_not_set")
        ok = filled
    except Exception as exc:
        log.error(step, "fill", exc)
    finally:
        off = _set_checkbox(page, "leakedCredentialsAllowed", False)
        control = _locate_checkbox(page, "leakedCredentialsAllowed")
        try:
            off = off and control is not None and not control.first.is_checked()
        except Exception:
            off = False
        log.event(step, "lc_off_verified" if off else "lc_off_failed")
    kept = _text_control_value(page, LC_SCANNED_DOMAINS_LABEL) == domain
    log.event(step, "domain_kept" if kept else "domain_lost")
    return ok and off and kept


def _diagnose_confirm(page: Any, confirm: Any, plan: dict[str, Any], lc_prefill_probe: bool = False) -> str:
    """No-submit probes for a disabled Confirm: try one change at a time.

    Each probe changes one control, checks whether Confirm enables, and puts
    the planned value back before the next probe; the runner then cancels the
    form. Confirm is never clicked. Probe names and outcomes are logged (no
    values). Returns diagnose_confirm_blocker_found when some single change
    enabled Confirm, else diagnose_confirm_blocker_unknown.
    """
    log = _log()
    texts = plan.get("texts", {})
    advanced = plan.get("advanced_texts", {})
    selects = plan.get("selects", {})
    found: list[str] = []

    def probe(name: str, apply: Any, undo: Any) -> None:
        try:
            applied = apply()
        except Exception as exc:
            log.error("diagnose_probe", name, exc)
            applied = False
        if not applied:
            log.event("diagnose_probe", "skipped", name)
            return
        enabled = _confirm_is_enabled_now(page, confirm)
        log.event("diagnose_probe", "enables_confirm" if enabled else "no_change", name)
        if enabled:
            found.append(name)
        try:
            restored = undo()
        except Exception as exc:
            log.error("diagnose_probe", name + ":undo", exc)
            restored = False
        if not restored:
            log.event("diagnose_probe", "undo_failed", name)

    _log_form_field_errors(page)
    _log_react_form_state(page)
    _log_react_component_keys(page)
    if lc_prefill_probe:
        # Owner-approved (2026-09-30, option A) single no-submit probe: the
        # dormant LC domain is set while LC ends OFF; nothing is submitted.
        primary = texts.get("Company primary domain", "")
        prefilled = bool(primary) and _prefill_dormant_lc_domains(page, primary, "diagnose_lc_prefill")
        enabled = prefilled and _confirm_is_enabled_now(page, confirm)
        log.event("diagnose_probe", "enables_confirm" if enabled else ("no_change" if prefilled else "skipped"),
                  "lc_domains_prefill_lc_off")
        _log_form_field_errors(page, "after_lc_prefill")
        if enabled:
            log.event("diagnose_confirm", "found", detail="lc_domains_prefill_lc_off")
            return "diagnose_confirm_blocker_found"
    # 1. Touch every field: surfaces the form's own per-field errors, if any.
    touched = _touch_form_fields(page)
    enabled = touched and _confirm_is_enabled_now(page, confirm)
    log.event("diagnose_probe", "enables_confirm" if enabled else ("no_change" if touched else "skipped"), "touch_fields")
    if enabled:
        found.append("touch_fields")
    _log_form_validation(page, "after_touch")
    duration_label = SURFACE_MAX_SCAN_DURATION_LABEL
    if duration_label in advanced:
        probe("max_scan_duration_24",
              lambda: _set_text_value(page, duration_label, "24", advanced=True),
              lambda: _set_text_value(page, duration_label, advanced[duration_label], advanced=True))
    alternates = texts.get(ALTERNATE_DOMAINS_LABEL)
    if alternates:
        compact = ",".join(part.strip() for part in alternates.split(","))
        if compact != alternates:
            probe("alternate_domains_no_spaces",
                  lambda: _set_text_value(page, ALTERNATE_DOMAINS_LABEL, compact),
                  lambda: _set_text_value(page, ALTERNATE_DOMAINS_LABEL, alternates))
        probe("alternate_domains_blank",
              lambda: _set_text_value(page, ALTERNATE_DOMAINS_LABEL, ""),
              lambda: _set_text_value(page, ALTERNATE_DOMAINS_LABEL, alternates))
    subdomains = texts.get("Number of subdomains")
    if subdomains and subdomains != "50000":
        probe("number_of_subdomains_50000",
              lambda: _set_text_value(page, "Number of subdomains", "50000"),
              lambda: _set_text_value(page, "Number of subdomains", subdomains))
    domains = texts.get("Number of domains")
    if domains and domains != "1":
        probe("number_of_domains_1",
              lambda: _set_text_value(page, "Number of domains", "1"),
              lambda: _set_text_value(page, "Number of domains", domains))
    assets = texts.get("Number of assets")
    if assets and assets != "1":
        probe("number_of_assets_1",
              lambda: _set_text_value(page, "Number of assets", "1"),
              lambda: _set_text_value(page, "Number of assets", assets))
    company = texts.get("Company name")
    if company:
        probe("company_name_plain",
              lambda: _set_text_value(page, "Company name", "Diagnostic Probe Company"),
              lambda: _set_text_value(page, "Company name", company))
    email = texts.get("Organization Email")
    plain_email = f"{CE_PRIMARY_USER_EMAIL_LOCAL}@{CE_USER_EMAIL_DOMAIN}"
    if email and email != plain_email:
        probe("organization_email_plain",
              lambda: _set_text_value(page, "Organization Email", plain_email),
              lambda: _set_text_value(page, "Organization Email", email))
    # Each planned-ON toggle turned OFF, one at a time. Leaked Credentials and
    # Phishing are never turned ON (owner decision: no CE on a Surface-only tenant).
    for key, target in plan.get("checkboxes", {}).items():
        if target is True and key not in DIAGNOSE_NEVER_ENABLE:
            probe(f"toggle_off:{key}",
                  lambda key=key: _set_checkbox(page, key, False),
                  lambda key=key: _set_checkbox(page, key, True))
    # Last: switching the interval can reset dependent controls; the form is
    # cancelled right after, so no later probe depends on it.
    interval = selects.get("Scanning interval")
    if interval and interval != "None":
        probe("scanning_interval_none",
              lambda: _fill_select(page, "Scanning interval", "None") is None,
              lambda: _fill_select(page, "Scanning interval", interval) is None)
    log.event("diagnose_confirm", "found" if found else "unknown", detail=",".join(found))
    _log_form_field_errors(page, "after_probes")
    if found:
        return "diagnose_confirm_blocker_found"
    # No single change helped: try cumulative CE-like groups (last; the form
    # is cancelled right after, so nothing is undone).
    if _diagnose_cumulative(page, confirm, plan):
        return "diagnose_confirm_blocker_combined"
    return "diagnose_confirm_blocker_unknown"


COUNTRY_ALIASES = {
    "united states": ("united states of america", "usa", "u.s.a.", "us", "u.s."),
    "united states of america": ("united states", "usa", "u.s.a.", "us", "u.s."),
    "uk": ("united kingdom", "great britain"),
    "united kingdom": ("uk", "great britain", "united kingdom of great britain and northern ireland"),
    "south korea": ("korea, republic of", "republic of korea", "korea (south)", "korea"),
    "czech republic": ("czechia",),
    "czechia": ("czech republic",),
    "netherlands": ("the netherlands",),
    "uae": ("united arab emirates",),
    "united arab emirates": ("uae",),
}


def country_option_label(options: list[str], wanted: str) -> str | None:
    """The one dropdown label for ``wanted``: exact (case-insensitive) first, else exactly one alias; else None."""
    norm = {" ".join(o.split()).casefold(): " ".join(o.split()) for o in options if o and o.strip()}
    key = " ".join(wanted.split()).casefold()
    if key in norm:
        return norm[key]
    hits = {norm[a] for a in COUNTRY_ALIASES.get(key, ()) if a in norm}
    return next(iter(hits)) if len(hits) == 1 else None


def _fill_select(page: Any, label: str, option: str) -> str | None:
    """Select one option by its visible label; return a failure code or None."""
    log = _log()
    control = _locate_select(page, label)
    if control is None:
        log.event("fill_select", "not_found", label)
        return "fill_form_schema_unavailable"
    try:
        if not control.first.is_enabled():
            log.event("fill_select", "disabled", label)
            return "fill_form_schema_unavailable"
        if label == "Country":
            # Salesforce and Leonardo can name a country differently ("United States" vs "United States of
            # America"): exact label first, then the alias table; exactly one option or the run fails closed.
            try:
                labels = [t for t in control.first.locator("option").all_text_contents() if isinstance(t, str)]
            except Exception:
                labels = []  # options unreadable: keep the exact-label behaviour
            option = (country_option_label(labels, option) if labels else None) or option
        control.first.select_option(label=option, timeout=FIELD_TIMEOUT_MS)
        selected = _selected_option_text(control.first)
    except Exception as exc:
        log.error("fill_select", label, exc)
        return "fill_form_schema_unavailable"
    if selected != option:
        log.event("fill_select", "mismatch", label)
        return "fill_value_mismatch"
    log.event("fill_select", "ok", label)
    return None


SEARCH_RELOAD_RETRIES = 1  # one read-only retry after a reload timeout (2026-10-06)
SEARCH_IN_APP_TIMEOUT_MS = 10_000
# 2026-10-06: every reload re-downloads Leonardo's ~5 MB bundle (request interception disables the HTTP cache)
# and Leonardo Development reset such downloads. The app's own table request is first triggered in place by a
# column-header sort click (read-only; it only re-sorts the table); reload and navigation remain the fallbacks.
SEARCH_IN_APP_TRIGGER = True
SEARCH_SORT_HEADER_SELECTOR = "thead th button"


def _search_triggers() -> list[tuple[str, int]]:
    triggers = [("in_app", SEARCH_IN_APP_TIMEOUT_MS)] if SEARCH_IN_APP_TRIGGER else []
    triggers.append(("reload", SEARCH_RESPONSE_TIMEOUT_MS))
    triggers.extend(("navigate", SEARCH_RESPONSE_TIMEOUT_MS) for _ in range(SEARCH_RELOAD_RETRIES))
    return triggers


# Review fix 2026-10-18: the sort trigger must only ever touch the tenant table, never a button inside an open dialog or the
# Add Account form (a click there could change what the Confirm click submits).
SEARCH_DIALOG_SELECTOR = ("[role=dialog],[role=alertdialog],[aria-modal=true],dialog,.modal,.MuiDialog-root,.MuiModal-root")
SEARCH_OUTSIDE_DIALOG_JS = "(el) => !el.closest('" + SEARCH_DIALOG_SELECTOR + "')"
SEARCH_SORT_HEADER_CANDIDATES = 50


def _in_app_sort_header(page: Any) -> Any | None:
    """The first sortable column header of the tenant table OUTSIDE any dialog, or None (then the reload is used).

    Each candidate is resolved ONCE to an element handle and asked in the DOM whether it sits inside a dialog; one that is,
    or cannot be classified, is never used. The SAME handle is returned, so the click lands on the element that was
    classified (``_sort_header_still_outside`` re-asks right before the click). With the Add Account form open and no
    other candidate the read fails closed (the caller never reloads then).
    """
    try:
        headers = page.locator(SEARCH_SORT_HEADER_SELECTOR)
        for index in range(min(headers.count(), SEARCH_SORT_HEADER_CANDIDATES)):
            try:
                handle = headers.nth(index).element_handle(timeout=FIELD_TIMEOUT_MS)
                if handle is not None and handle.evaluate(SEARCH_OUTSIDE_DIALOG_JS) is True:
                    return handle
            except Exception:
                continue
    except Exception:
        return None
    return None


def _sort_header_still_outside(handle: Any) -> bool:
    """Right before the click: the pinned header is still attached and still outside every dialog (else no click)."""
    try:
        return handle.evaluate(SEARCH_OUTSIDE_DIALOG_JS) is True
    except Exception:
        return False


def _search_tenants(page: Any, search: Any, lookup: str) -> "TenantSearchResult | None":
    """One invisible, server-side tenant search (owner decision 2026-10-04, Development).

    Nothing is typed in the UI. The page is reloaded and the app's own table
    request is sent with only its body changed: offset 0, API_SEARCH_PAGE_SIZE
    rows, and a search filter for ``lookup``. The app's own headers (its
    session token) go out unchanged and are never read here, so no token is
    handled. ``search`` is unused (kept for callers). Returns the parsed rows,
    or None (the caller fails closed) when the rewrite did not happen, no
    reply arrives in time, or the reply's schema is unexpected. A server that
    ignored the filter answers with more matches than rows, which every
    caller treats as ambiguous.
    """
    rewritten: list[Any] = []

    def rewrite(route: Any) -> None:
        try:
            if route.request.method != "POST":
                route.continue_()
                return
            body = json.loads(route.request.post_data or "")
            body["tableServerData"].update(offset=0, items_per_page=API_SEARCH_PAGE_SIZE,
                                           filters={"and": [{"method": "search", "value": lookup}]})
            rewritten.append(route.request)
            route.continue_(post_data=json.dumps(body))
        except Exception:
            route.continue_()  # unchanged: the missing rewrite fails the search closed

    try:
        page.route(INVENTORY_ROUTE_PATTERN, rewrite)
    except Exception as exc:
        _log().error("tenant_search", "route", exc)
        return None
    try:
        status = None
        for kind, timeout in _search_triggers():
            if kind == "in_app":
                header = _in_app_sort_header(page)
                if header is None:
                    _log().event("tenant_search", "in_app_unavailable")
                    continue
            elif kind == "navigate":
                # Retire the hung document first (2026-10-06 live: its late table reply matched during the
                # retry and its body was gone after the navigation).
                try:
                    page.goto("about:blank", wait_until="domcontentloaded", timeout=FIELD_TIMEOUT_MS)
                except Exception as exc:
                    _log().error("tenant_search", "retire_document", exc)
            # Only this attempt's request counts: an earlier attempt's late reply may belong to a document that
            # is about to be replaced (its body is then gone), and an app refresh in flight carries no filter.
            rewritten.clear()
            try:
                with page.expect_response(lambda r: _is_inventory_response(r)
                                          and any(r.request is q for q in rewritten), timeout=timeout) as info:
                    if kind == "in_app":
                        if not _sort_header_still_outside(header):
                            raise RuntimeError("sort_header_changed")  # fail closed: no click, then the reload fallback
                        header.click(timeout=FIELD_TIMEOUT_MS)
                    elif kind == "reload":
                        page.reload(wait_until="domcontentloaded")
                    else:
                        document = page.goto(TENANT_MANAGEMENT, wait_until="domcontentloaded", timeout=timeout)
                        _log().event("tenant_search", "retry_document",
                                     detail=str(getattr(document, "status", "none")))
                status = info.value.status
                _log().event("tenant_search", "trigger", detail=kind)
                break
            except Exception as exc:
                _log().error("tenant_search", "response", exc)
                if kind == "in_app":
                    continue  # no table request from the sort click: fall back to the reload
                if kind == "reload" and "Timeout" in type(exc).__name__ + str(exc)[:80]:
                    _log().event("tenant_search", "retry", detail="reload timed out; navigating once more")
                    continue
                break
        if status is None:
            _log().event("tenant_search", "page_unresponsive",
                         detail="Leonardo did not answer: close the automation browser, then Prepare sessions")
            return None
    finally:
        try:
            page.unroute(INVENTORY_ROUTE_PATTERN, rewrite)
        except Exception:
            pass
    if not rewritten:
        _log().event("tenant_search", "not_rewritten")
        return None
    if status in (401, 403):
        # The tab can still show Tenant Management while its API token has
        # expired; say so instead of reporting a table/schema problem.
        _log().event("tenant_search", str(status), detail="leonardo session expired")
        raise LeonardoSessionExpired()
    if not 200 <= status < 300:
        _log().event("tenant_search", str(status))
        return None
    try:
        body = info.value.json()
        paged = body.get("pagination_response") if isinstance(body, dict) else None
        rows = paged.get("table_data") if isinstance(paged, dict) else None
        total = paged.get("total_count") if isinstance(paged, dict) else None
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("table_data")
        if not isinstance(total, int):
            raise ValueError("total_count")
    except Exception as exc:
        _log().error("tenant_search", "response_schema", exc)
        return None
    _log().event("tenant_search", str(status), detail=f"rows={len(rows)} total={total}")
    return TenantSearchResult(rows, total)


class LeonardoSessionExpired(RuntimeError):
    """The Leonardo API rejected the session (401/403); nothing was changed.

    A RuntimeError so every runner mode reports it as its result code.
    """

    def __init__(self) -> None:
        super().__init__("leonardo_session_expired")


@dataclass(frozen=True, slots=True)
class TenantSearchResult:
    """The server's rows for one tenant search (in memory only; never persisted)."""
    rows: list[dict[str, Any]]
    total_count: int


def _api_duplicate(result: TenantSearchResult, expected_name: str, expected_domain: str) -> str:
    """Classify the server search response (second, independent duplicate check).

    Any exact company-name or primary-domain match is a duplicate. A response
    that reports more matches than it returned cannot be fully checked and is
    ambiguous.
    """
    if result.total_count > len(result.rows):
        return "duplicate_ambiguous"
    name = " ".join(expected_name.casefold().split())
    for row in result.rows:
        row_name = row.get("accountName")
        row_domain = row.get("accountDomain")
        if isinstance(row_name, str) and " ".join(row_name.casefold().split()) == name:
            return "duplicate_found"
        if isinstance(row_domain, str) and row_domain.casefold().strip().rstrip(".") == expected_domain:
            return "duplicate_found"
    return "duplicate_clear"


def _api_readback(result: TenantSearchResult, tenant_name: str,
                  expected_domain: str | None, *, allow_scan_started: bool = False) -> tuple[str, str, str] | None:
    """Read Surface Account ID, Account UUID and scan state from the search response.

    Requires exactly one row whose accountName equals the tenant name (and,
    when given, whose accountDomain equals the expected domain), with a
    well-formed id and accountUuid. A tenant that has never scanned
    (lastReconScan null) is "No scan started". A tenant with a scan state
    returns None so the caller falls back to the details view, unless
    ``allow_scan_started`` (the Surface route, whose contract turns Scan now
    ON, so the tenant can be scanning right after Confirm): then any set
    lastReconScan is "Account Scanning".
    """
    name = " ".join(tenant_name.casefold().split())
    exact = [row for row in result.rows
             if isinstance(row.get("accountName"), str)
             and " ".join(row["accountName"].casefold().split()) == name]
    if len(exact) != 1:
        return None
    row = exact[0]
    if expected_domain is not None:
        domain = row.get("accountDomain")
        if not isinstance(domain, str) or domain.casefold().strip().rstrip(".") != expected_domain:
            return None
    surface_account_id, account_uuid = row.get("id"), row.get("accountUuid")
    if not (isinstance(surface_account_id, str) and re.fullmatch(SURFACE_ACCOUNT_ID_PATTERN, surface_account_id)
            and isinstance(account_uuid, str) and re.fullmatch(ACCOUNT_UUID_PATTERN, account_uuid)):
        return None
    if row.get("lastReconScan") is not None:
        if allow_scan_started:
            return surface_account_id, account_uuid, "Account Scanning"
        return None
    return surface_account_id, account_uuid, "No scan started"


def run(reference: str, acknowledged_revision: str, *, review_wait_seconds: float = MAX_WAIT_SECONDS,
        dry_run: bool = False, route: str = CE_ENGINE, diagnose: bool = False,
        lc_prefill_probe: bool = False) -> str:
    """Run one attended auto-confirm session.  Never writes back to Salesforce.

    ``route`` selects the route contract (ROUTES); the default is the CE-only
    route so existing launches are unchanged. An unknown route fails closed
    before any read. ``dry_run`` runs every check and fills and re-verifies
    the full form, requires Confirm to be enabled (never clicking it), then
    cancels. It creates nothing and never records to the one-time create gate
    (only the run log is written). ``diagnose`` implies ``dry_run`` and, when
    Confirm stays disabled, runs the no-submit probes (_diagnose_confirm).
    """
    global _ACTIVE_RUN_LOG, _ENTERED_LICENSE
    dry_run = dry_run or diagnose
    _ENTERED_LICENSE = None
    _ACTIVE_RUN_LOG = RunLog(reference, DRY_RUN_MODE if dry_run else "create", route=route)
    _ACTIVE_RUN_LOG.timeline = diagnose
    try:
        contract = ROUTES.get(route)
        if contract is None or contract.mode != "create":
            return _finish(reference, acknowledged_revision, "route_unsupported")
        try:
            return _run(reference, acknowledged_revision, review_wait_seconds=review_wait_seconds, dry_run=dry_run,
                        contract=contract, diagnose=diagnose, lc_prefill_probe=diagnose and lc_prefill_probe)
        except Exception as error:  # noqa: BLE001 - the record must never stay "Running"
            try:
                _ACTIVE_RUN_LOG.error("run", "crashed", error)
            except Exception:  # noqa: BLE001
                pass
            return _finish(reference, acknowledged_revision, "runner_crashed")
    finally:
        _ACTIVE_RUN_LOG = None


def _cancel_add_account(page: Any) -> bool:
    """Cancel the open Add Account form (its own Cancel, never a picker's)."""
    try:
        cancel = page.locator(ADD_ACCOUNT_MODAL_SELECTOR).get_by_role("button", name="Cancel", exact=True)
        if cancel.count() != 1:
            _log().event("dry_run_cancel", "cancel_unavailable", detail=f"count={cancel.count()}")
            return False
        cancel.first.click(timeout=FIELD_TIMEOUT_MS)
        for _poll in range(20):
            if page.get_by_label("Company name", exact=True).count() == 0:
                return True
            page.wait_for_timeout(100)
    except Exception as exc:
        _log().error("dry_run_cancel", "Cancel", exc)
    return False


def _run(reference: str, acknowledged_revision: str, *, review_wait_seconds: float, dry_run: bool = False,
         contract: RouteContract = CE_ROUTE, diagnose: bool = False, lc_prefill_probe: bool = False) -> str:
    global _ENTERED_LICENSE
    log = _log()
    log.event("source_read", "start")
    try:
        source = contract.load_source(reference)
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError:
        return _finish(reference, acknowledged_revision, "playwright_runtime_unavailable")
    except RuntimeError as error:
        return _finish(reference, acknowledged_revision, str(error))
    log.add_redactions(*contract.redactions(source))
    log.event("source_read", "ok")
    # Owner decision 2026-10-01: a CO whose mapped Salesforce ID field is already
    # set was onboarded before (usually in production). Never create or dry-run it.
    if source.salesforce_id_present:
        return _finish(reference, acknowledged_revision, "salesforce_id_already_present")
    if source.source_revision != acknowledged_revision:
        return _finish(reference, acknowledged_revision, "source_revision_drift")
    try:
        # Validate the license dates before any browser work.
        license_start, license_end = contract.license_dates(source)
    except ValueError as error:
        return _finish(reference, acknowledged_revision, str(error))
    log.event("license_dates", "ok", detail=f"start={license_start.isoformat()} end={license_end.isoformat()}")
    # Owner decision 2026-10-05: the production duplicate gate runs FIRST, automatically, on every Start (create and
    # dry run; all three new-tenant routes -- renewal routes are not in ROUTES and never reach here). A CO already in
    # production, or a production clone that cannot answer, stops the run before any browser work (fail closed).
    gate = _production_gate(contract, source, log)
    _record_check(reference, "production_duplicate", gate["result"], _production_check_detail(gate))
    if gate["blocks"]:
        return _finish(reference, acknowledged_revision, "duplicate_production_match"
                       if gate["result"] == "duplicate_production_clone_match" else "production_clone_unavailable")
    # TODO(owner 2026-10-05): When onboarding moves to production, remove the Leonardo Development duplicate
    # validation (this DEV inventory pre-check and the live Leonardo check below).
    # Duplicate pre-check against the latest DEV tenant inventory, before any browser
    # work (owner decision 2026-10-04). It can only stop a run; the live check below
    # still decides every run it lets through.
    if _inventory_precheck(contract, source, log)["result"] == "inventory_match":
        return _finish(reference, acknowledged_revision, "duplicate_inventory_match")
    tenant_name, main_domain = source.tenant_name, contract.primary_domain(source)
    with sync_playwright() as playwright:
        try:
            # The login wait happens inside _attach_attended_browser (CDP /json
            # polling) and attaches only after the operator reaches
            # tenant-management, so `page` is a fresh, valid reference. When the
            # persisted session is still valid this skips SSO/MFA entirely.
            log.event("browser_attach", "start")
            with _attended_page(playwright) as page:
                log.attach(page)
                if log.timeline:
                    log.timeline_page = page
                log.event("browser_attach", "ok")
                search = _open_search(page)
                if search is None:
                    _capture_search_diagnostics(page)
                    return _finish(reference, acknowledged_revision, "duplicate_search_schema_unavailable")
                if diagnose:
                    _diagnose_alternate_domain_searches(page, search, source, tenant_name)
                for lookup_name, lookup in contract.duplicate_lookups(source):
                    lookup_domain = contract.lookup_domain(source, lookup_name)
                    searched = _search_tenants(page, search, lookup)
                    if searched is None:
                        duplicate = "duplicate_schema_unavailable"
                    else:
                        duplicate = _settled_tenant_rows(page, tenant_name, lookup_domain)
                        if duplicate == "duplicate_clear":
                            # Independent check against the server's own rows.
                            duplicate = _api_duplicate(searched, tenant_name, lookup_domain)
                    log.event("duplicate_check", duplicate, lookup_name)
                    if duplicate != "duplicate_clear":
                        if duplicate in ("duplicate_schema_unavailable", "duplicate_ambiguous"):
                            _capture_search_diagnostics(page)
                        return _finish(reference, acknowledged_revision, duplicate)
                if contract.load_source(reference) != source:
                    return _finish(reference, acknowledged_revision, "source_revision_drift")
                add_account = page.get_by_role("button", name="Add Account", exact=True)
                if add_account.count() != 1:
                    _capture_search_diagnostics(page)
                    return _finish(reference, acknowledged_revision, "add_account_schema_unavailable")
                add_account.click()
                log.event("add_account_open", "clicked")
                # Give the Add Account form a bounded moment to render before the
                # first field lookup. This is defensive only: the lookup below
                # still fails closed if the form (or a field) is not present.
                try:
                    page.get_by_label("Company name", exact=True).first.wait_for(state="attached", timeout=5_000)
                except Exception:
                    pass
                # Fill the full CE-only contract. Every control must resolve to
                # exactly one element and keep the value the runner set
                # (re-read verification); any ambiguity or mismatch stops the
                # runner before the form is submitted.
                plan = contract.build_fill(source, license_start)
                failure, account_name_control = _fill_add_account_form(page, plan)
                if failure is not None:
                    _capture_search_diagnostics(page)
                    if dry_run:
                        _cancel_add_account(page)
                    return _finish(reference, acknowledged_revision, failure)
                if dry_run:
                    # Everything up to Confirm passed. A dry run also requires
                    # Confirm to be enabled (it is never clicked), then cancels.
                    # With diagnose, a disabled Confirm runs the no-submit probes.
                    confirm = _locate_confirm_button(page)
                    if confirm is None:
                        _capture_search_diagnostics(page)
                        result = "confirm_button_schema_unavailable"
                    elif _ensure_confirm_enabled(page, confirm, plan):
                        log.event("confirm_enable", "enabled")
                        result = "dry_run_fill_verified"
                    elif diagnose:
                        result = _diagnose_confirm(page, confirm, plan, lc_prefill_probe=lc_prefill_probe)
                    else:
                        _capture_search_diagnostics(page)
                        result = "dry_run_confirm_not_enabled"
                    cancelled = _cancel_add_account(page)
                    return _finish(reference, acknowledged_revision,
                                   result if cancelled else "dry_run_cancel_unavailable")
                # Auto-confirm: the operator triggered this attended run and the
                # source passed a clear duplicate check and a validated fill, so
                # the runner submits the form by clicking the single Confirm
                # control. It clicks exactly once and never retries an uncertain
                # submit; if the form does not close it fails closed without
                # re-clicking.
                confirm = _locate_confirm_button(page)
                if confirm is None:
                    _capture_search_diagnostics(page)
                    return _finish(reference, acknowledged_revision, "confirm_button_schema_unavailable")
                if not _ensure_confirm_enabled(page, confirm, plan):
                    _capture_search_diagnostics(page)
                    return _finish(reference, acknowledged_revision, "confirm_button_not_enabled")
                _ENTERED_LICENSE = (plan["license_start"], plan["license_end"])
                create_status = None
                try:
                    with page.expect_response(lambda r: ACCOUNT_ADD_API in r.url, timeout=30_000) as created:
                        confirm.first.click(timeout=5_000)
                    create_status = created.value.status
                except Exception as exc:
                    # Uncertain: the click may or may not have submitted. Never
                    # re-click; the read-only form-close/search below reconciles.
                    log.error("confirm_click", "Confirm", exc)
                log.event("confirm_click", "clicked", detail=f"account_add_status={create_status}")
                # Wait for the Add Account form to close (submission) within a
                # bounded window. A lookup error is "unknown", not "closed".
                deadline = monotonic() + min(review_wait_seconds, 60.0)
                form_closed = False
                while monotonic() < deadline:
                    try:
                        if account_name_control.count() == 0:
                            form_closed = True
                            break
                    except Exception:
                        pass
                    sleep(FORM_CLOSE_POLL_SECONDS)
                log.event("form_close_wait", "closed" if form_closed else "still_open")
                created_ok = isinstance(create_status, int) and 200 <= create_status < 300
                if not form_closed and not created_ok:
                    _capture_search_diagnostics(page)
                    return _finish(reference, acknowledged_revision, "confirm_no_create")
                # Re-search (read-only) for the created tenant. A short bounded
                # retry lets an in-progress creation settle; it never re-clicks
                # Confirm, so an uncertain mutation is never repeated.
                search = _open_search(page)
                if search is None:
                    return _finish(reference, acknowledged_revision, "duplicate_search_schema_unavailable")
                duplicate = "duplicate_clear"
                for attempt in range(3):
                    if attempt:
                        page.wait_for_timeout(2_000)
                    # Clear-and-refill so each retry issues a fresh server search.
                    searched = _search_tenants(page, search, tenant_name)
                    if searched is None:
                        duplicate = "duplicate_schema_unavailable"
                        continue
                    duplicate = _settled_tenant_rows(page, tenant_name, main_domain)
                    log.event("post_create_search", duplicate, f"attempt={attempt + 1}")
                    if duplicate == "duplicate_found":
                        break
                if duplicate != "duplicate_found":
                    if duplicate == "duplicate_schema_unavailable":
                        _capture_search_diagnostics(page)
                    return _finish(reference, acknowledged_revision,
                                   "confirm_no_create" if duplicate == "duplicate_clear" else duplicate)
                # The CE-only contract disables scanning and "Scan now", so a
                # freshly created tenant has no scan state yet; record it as
                # "No scan started" (same rule as the readback-only mode). The
                # Surface contract turns Scan now ON, so its tenant may already
                # be "Account Scanning" (allow_scan_started).
                # Primary: the server's own search row; fallback: details view.
                details = (_api_readback(searched, tenant_name, main_domain,
                                         allow_scan_started=contract.allow_scan_started)
                           if searched is not None else None)
                log.event("readback", "api" if details else "api_unavailable")
                if details is None:
                    details, failure = _details_fallback(page, searched, tenant_name, main_domain)
                    if failure is not None:
                        return _finish(reference, acknowledged_revision, failure)
                surface_account_id, account_uuid, state = details
                observed_state = state if state else "No scan started"
                if not (re.fullmatch(SURFACE_ACCOUNT_ID_PATTERN, surface_account_id)
                        and re.fullmatch(ACCOUNT_UUID_PATTERN, account_uuid)
                        and observed_state in READBACK_STATES):
                    return _finish(reference, acknowledged_revision, "readback_value_mismatch")
                try:
                    write_readback_evidence(reference, surface_account_id, account_uuid,
                                            date.today().isoformat(), observed_state)
                except ReadbackConflict:
                    return _finish(reference, acknowledged_revision, "readback_id_conflict")
                except (OSError, ValueError):
                    return _finish(reference, acknowledged_revision, "readback_write_unavailable")
                # No automatic SpyCloud step (owner 2026-10-08: Leonardo's default ON stays); the hook is a
                # no-op while SPYCLOUD_AFTER_CREATE_ENABLED is False and never changes this create result.
                _spycloud_after_create(page, reference, contract.engine, tenant_name, surface_account_id, account_uuid)
                return _finish(reference, acknowledged_revision, "readback_verified")
        except LoginTimeout:
            return _finish(reference, acknowledged_revision, "development_login_timeout")
        except RuntimeError as error:
            # Preserve the specific browser/profile/CDP failure codes raised by
            # _attach_attended_browser instead of collapsing them.
            return _finish(reference, acknowledged_revision, str(error))
        except Exception as exc:
            log.error("runner", "unexpected", exc)
            return _finish(reference, acknowledged_revision, "attended_ce_runner_unavailable")


def run_readback(reference: str, tenant_name_override: str | None = None, route: str = CE_ENGINE) -> str:
    """Read-only verification of an existing Leonardo Development tenant.

    Searches for the exact tenant name, requires exactly one exact row, reads
    the Surface Account ID, Account UUID, and observed Account Scanning state
    from the details page, and records the readback evidence (an empty state
    is recorded as "No scan started"). It never fills, confirms, creates, or
    updates anything, and it does not consume the attended create gate or
    touch the runner state file.

    ``tenant_name_override`` targets a live tenant whose name intentionally
    deviates from the contract name (for example a dev tenant created with a
    " test" suffix). It replaces the computed tenant name for the search, the
    row classification, and the details lookup; the email domain is still
    taken from the Salesforce source. ``route`` selects the route contract
    (default CE-only); the Surface route accepts a tenant that is scanning.
    """
    contract = ROUTES.get(route)
    if contract is None:
        return "route_unsupported"
    try:
        source = contract.load_source(reference)
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError:
        return "playwright_runtime_unavailable"
    except RuntimeError as error:
        return str(error)
    primary_domain = contract.primary_domain(source)
    tenant_name = tenant_name_override.strip() if tenant_name_override and tenant_name_override.strip() else source.tenant_name
    with sync_playwright() as playwright:
        try:
            with _attended_page(playwright) as page:
                # Owner 2026-10-07 (reverses the 2026-10-05 "declined"): read-only paths use the same invisible
                # search as the SpyCloud and renewal paths (_search_tenants ignores its search handle).
                searched = _search_tenants(page, None, tenant_name)
                if searched is not None:
                    classification = _settled_tenant_rows(page, tenant_name, primary_domain)
                else:
                    classification = "duplicate_schema_unavailable"
                if classification == "duplicate_clear":
                    return "readback_only_tenant_not_found"
                if classification != "duplicate_found":
                    _capture_search_diagnostics(page)
                    return classification
                # Primary: the server's own search row. An overridden (deviating)
                # tenant name may carry a deviating domain too, so the domain is
                # only enforced for the contract name. Fallback: details view.
                expected_domain = None if tenant_name != source.tenant_name else primary_domain
                details = _api_readback(searched, tenant_name, expected_domain,
                                        allow_scan_started=contract.allow_scan_started)
                if details is None:
                    details, failure = _details_fallback(page, searched, tenant_name, expected_domain)
                    if failure is not None:
                        return failure
                surface_account_id, account_uuid, state = details
                if not (re.fullmatch(SURFACE_ACCOUNT_ID_PATTERN, surface_account_id)
                        and re.fullmatch(ACCOUNT_UUID_PATTERN, account_uuid)):
                    return "readback_value_mismatch"
                observed_state = state if state else "No scan started"
                if observed_state not in READBACK_STATES:
                    return "readback_only_state_unrecognized"
                try:
                    write_readback_evidence(reference, surface_account_id, account_uuid,
                                            date.today().isoformat(), state=observed_state)
                except ReadbackConflict:
                    return "readback_id_conflict"
                except (OSError, ValueError):
                    return "readback_write_unavailable"
                return "readback_only_verified"
        except LoginTimeout:
            return "development_login_timeout"
        except RuntimeError as error:
            return str(error)
        except Exception:
            return "attended_ce_runner_unavailable"


def _scan_time(value: Any) -> str | None:
    """Normalize lastReconScan (ISO text or epoch milliseconds) to ISO seconds, else None."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value / 1000, tz=timezone.utc).isoformat(timespec="seconds")
        if isinstance(value, str) and value.strip():
            return datetime.fromisoformat(value.strip().replace("Z", "+00:00")).isoformat(timespec="seconds")
    except (ValueError, OverflowError, OSError):
        return None
    return None


def scan_status_from_row(row: dict[str, Any]) -> dict[str, Any]:
    """Derive a minimal, value-checked scan observation from one tenant search row.

    state is "no_scan", "scan_started", "scan_completed", "scan_failed", or
    "unrecognized". Only statuses in SCAN_STATUS_COMPLETED/FAILED (confirmed
    from a live read) are interpreted; any other set status is "scan_started"
    with the raw value kept for review. A malformed value is "unrecognized".
    """
    raw_last, raw_status = row.get("lastReconScan"), row.get("lastScanStatusEnum")
    raw_duration = row.get("lastReconScanDurationMilliseconds")
    last = _scan_time(raw_last)
    status = raw_status if isinstance(raw_status, str) and re.fullmatch(SCAN_STATUS_ENUM_PATTERN, raw_status) else None
    duration = (raw_duration if isinstance(raw_duration, int) and not isinstance(raw_duration, bool)
                and raw_duration >= 0 else None)
    observation: dict[str, Any] = {"last_recon_scan": last, "status_enum": status, "duration_ms": duration}
    if (raw_last is not None and last is None) or (raw_status is not None and status is None):
        observation["state"] = "unrecognized"
    elif status in SCAN_STATUS_COMPLETED:
        observation["state"] = "scan_completed"
    elif status in SCAN_STATUS_FAILED:
        observation["state"] = "scan_failed"
    elif last is None and status is None:
        observation["state"] = "no_scan"
    else:
        observation["state"] = "scan_started"
    return observation


# --- Scan executions (Details > "Duration Per Scan", probe 2026-10-04) ------------
# Read-only. The runner drives Leonardo's own UI (select the tenant row, open the
# row menu, Details, "Duration Per Scan") and passively captures the app's OWN
# POST /api/v1/backoffice/account/{id}/campaign/executions reply. It never builds
# that request. Only the stable Details item is clicked; the hazard items
# (Grid_Access, _Scan_Now, _Stop_Scan, _Delete) are never touched.
SCAN_EXEC_ROW_MENU_SELECTOR = ".rowMenuActionsContainer .list-trigger"
ROW_MENU_ITEMS_SELECTOR = '[data-am^="Button-Grid_"]'  # the row-menu items (read only to name them when a click fails)
SCAN_EXEC_DETAILS_SELECTOR = '[data-am="Button-Grid_Details"]'
SCAN_EXEC_DURATION_TEXT = "Duration Per Scan"
SCAN_EXEC_PATH = re.compile(r"/api/v1/backoffice/account/([A-Za-z0-9_-]{1,64})/campaign/executions")
SCAN_EXEC_TIMEOUT_MS = 20_000
SCAN_EXEC_MAX_ROWS = 200
# Owner 2026-10-07: DONE_WITH_ERRORS (live on CO-0767, 07:27:27) is a finished scan; the dashboard adds a warning.
SCAN_EXEC_DONE = frozenset({"DONE", "DONE_WITH_ERRORS"})
SCAN_EXEC_WITH_ERRORS = frozenset({"DONE_WITH_ERRORS"})
SCAN_EXEC_RUNNING = frozenset({"PENDING"})


def _exec_time(value: Any) -> datetime | None:
    """Strict start/end parser (ISO text or epoch milliseconds) to an aware UTC datetime, else None."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
        if isinstance(value, str) and value.strip():
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None
    return None


def _exec_enum(value: Any) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(SCAN_STATUS_ENUM_PATTERN, value) else None


def parse_scan_executions(body: Any) -> dict[str, Any] | None:
    """Parse the executions reply to {"executions": [...], "execution_state": ...}, or None (fail closed).

    Accepted envelopes: the table-server shape {"pagination_response": {"table_data": [...]}} (as
    getAllDetailedAccounts), {"table_data": [...]}, or a bare list; anything else is None (envelope
    still unverified live). Only campaign_type, execution_type, status, start, end and duration_ms
    are kept per execution. execution_state: "no_executions", "running" (any PENDING; the earliest
    start is "running_since"), "done" (at least one execution, all DONE), else "unrecognized".
    """
    rows = body
    if isinstance(body, dict):
        paged = body.get("pagination_response")
        rows = paged.get("table_data") if isinstance(paged, dict) else body.get("table_data")
    if not isinstance(rows, list) or len(rows) > SCAN_EXEC_MAX_ROWS or not all(isinstance(r, dict) for r in rows):
        return None
    executions: list[dict[str, Any]] = []
    for row in rows:
        start, end = _exec_time(row.get("startDate")), _exec_time(row.get("endDate"))
        duration = int((end - start).total_seconds() * 1000) if start and end and end >= start else None
        executions.append({
            "campaign_type": _exec_enum(row.get("campaignTypeEnum")),
            "execution_type": _exec_enum(row.get("campaignExecutionTypeEnum")),
            "status": _exec_enum(row.get("status")),
            "start": start.isoformat(timespec="seconds") if start else None,
            "end": end.isoformat(timespec="seconds") if end else None,
            "duration_ms": duration})
    statuses = [e["status"] for e in executions]
    result: dict[str, Any] = {"executions": executions}
    if not executions:
        result["execution_state"] = "no_executions"
    elif any(s not in SCAN_EXEC_DONE | SCAN_EXEC_RUNNING for s in statuses):
        result["execution_state"] = "unrecognized"
    elif any(s in SCAN_EXEC_RUNNING for s in statuses):
        starts = sorted(e["start"] for e in executions if e["status"] in SCAN_EXEC_RUNNING and e["start"])
        result["execution_state"] = "running"
        result["running_since"] = starts[0] if starts else None
    else:
        result["execution_state"] = "done"
    return result


def _is_scan_exec_response(response: Any, origin: str = DEVELOPMENT_ORIGIN) -> bool:
    """Exactly the app's executions POST on ``origin`` (Development by default; any tenant id; the caller compares it)."""
    try:
        return (response.request.method == "POST" and _url_origin(response.url) == origin
                and SCAN_EXEC_PATH.fullmatch(_url_path(response.url)) is not None)
    except Exception:
        return False


def _scan_details_snapshot(page: Any) -> None:
    """One diagnostic event when the Details panel shows no Duration tab: tab labels (as the probe records them),
    the page path with ids masked, the number of open pages, and whether a dialog is visible. No values."""
    try:
        tabs = page.get_by_role("tab")
        labels = [" ".join((tabs.nth(i).inner_text(timeout=1000) or "").split())[:40] for i in range(min(tabs.count(), 12))]
        dialogs = page.get_by_role("dialog").count()
        pages = len(page.context.pages)
        path = _ID_SEGMENT.sub("/{id}", _url_path(page.url)) if _url_origin(page.url) == DEVELOPMENT_ORIGIN else "<other-origin>"
        _log().event("scan_executions", "details_snapshot",
                     detail=f"tabs={labels} dialogs={dialogs} pages={pages} path={path}"[:RUN_LOG_DETAIL_CHARS])
    except Exception as exc:  # noqa: BLE001 - diagnostics only
        _log().error("scan_executions", "details_snapshot", exc)


def read_scan_executions(page: Any, tenant_name: str, expected_id: str, origin: str = DEVELOPMENT_ORIGIN) -> dict[str, Any]:
    """Open the tenant's Details > Duration Per Scan and return the parsed executions reply.

    Raises LeonardoSessionExpired (401/403) or RuntimeError with scan_status_executions_unavailable /
    scan_status_executions_id_mismatch. Nothing is saved; the details view is closed with Escape.
    """
    # Listen BEFORE opening Details: the app may load the executions as Details opens (2026-10-07 live: waiting only
    # around the tab click timed out). Details is opened with the same helper the live-verified probe uses.
    seen: list[Any] = []

    def on_response(candidate: Any) -> None:
        if _is_scan_exec_response(candidate, origin):
            seen.append(candidate)

    page.on("response", on_response)
    step = "details_open"
    try:
        _open_row_action(page, tenant_name, SCAN_EXEC_DETAILS_SELECTOR)
        _log().event("scan_executions", "details_opened", detail=f"replies={len(seen)}")
        if not seen:
            # Live 2026-10-07: the tab lookup ran in the same second as the Details click and found 0 tabs (the
            # panel had not rendered); wait for the reply or the tab, as the live-verified probe waits.
            step = "tab_wait"
            # Any tab whose text contains "Duration" (case-insensitive): the accessible name may differ from the
            # label the probe read (2026-10-07 live: no exact-name tab within 20 s).
            tab = page.get_by_role("tab").filter(has_text=re.compile(r"duration", re.IGNORECASE))
            waited, tabs = 0, 0
            while not seen and waited < SCAN_EXEC_TIMEOUT_MS:
                tabs = tab.count()
                if tabs:
                    break
                page.wait_for_timeout(250)
                waited += 250
            _log().event("scan_executions", "tab_lookup", detail=f"role_tabs={tabs} waited_ms={waited} replies={len(seen)}")
            if not seen and not tabs:
                _scan_details_snapshot(page)
            if not seen:
                step = "tab_click"
                target = tab.first if tabs else page.get_by_text(SCAN_EXEC_DURATION_TEXT, exact=True).first
                target.click(timeout=FIELD_TIMEOUT_MS)
                _log().event("scan_executions", "tab_clicked", detail=f"replies={len(seen)}")
        step = "reply_wait"
        waited = 0
        while not seen and waited < SCAN_EXEC_TIMEOUT_MS:
            page.wait_for_timeout(250)
            waited += 250
        if not seen:
            raise TimeoutError("no executions reply")
        response = seen[-1]
        _log().event("scan_executions", "reply", detail=f"replies={len(seen)}")
    except Exception as exc:
        _log().error("scan_executions", step, exc)
        problem = RuntimeError("scan_status_executions_unavailable")
        problem.step = step if step in ("details_open", "tab_wait", "tab_click", "reply_wait") else "other"  # type: ignore[attr-defined]
        problem.stage = getattr(exc, "row_action_stage", None)  # type: ignore[attr-defined]
        problem.counts = getattr(exc, "row_action_counts", None) or {}  # type: ignore[attr-defined]
        problem.menu_items = getattr(exc, "row_action_menu_items", None) or []  # type: ignore[attr-defined]
        raise problem from exc
    finally:
        try:
            page.remove_listener("response", on_response)
        except Exception:
            pass
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
    match = SCAN_EXEC_PATH.fullmatch(_url_path(response.url))
    if match is None or match.group(1) != expected_id:
        _log().event("scan_executions", "id_mismatch")
        problem = RuntimeError("scan_status_executions_id_mismatch")
        problem.step = "id_mismatch"  # type: ignore[attr-defined]
        raise problem
    if response.status in (401, 403):
        raise LeonardoSessionExpired()
    if not 200 <= response.status < 300:
        _log().event("scan_executions", "reply_status", detail=str(response.status))
        problem = RuntimeError("scan_status_executions_unavailable")
        problem.step = "reply_status"  # type: ignore[attr-defined]
        raise problem
    try:
        body = response.json()
        parsed = parse_scan_executions(body)
    except Exception as exc:
        _log().error("scan_executions", "reply_json", exc)
        body, parsed = None, None
    if parsed is None:
        # Shape only (key names / row count), never values: tells an envelope change from too many rows.
        keys = sorted(body)[:8] if isinstance(body, dict) else type(body).__name__
        _log().event("scan_executions", "parse_failed", detail=f"keys={keys}")
        problem = RuntimeError("scan_status_executions_unavailable")
        problem.step = "parse_failed"  # type: ignore[attr-defined]
        raise problem
    _log().event("scan_executions", "parsed", detail=f"executions={len(parsed['executions'])} "
                                                       f"state={parsed['execution_state']}")
    return parsed


def write_scan_status(reference: str, observation: dict[str, Any], observed_at: datetime) -> None:
    """Store one CO's latest observation with observed_at/expires_at (replaces its previous one)."""
    if not REFERENCE.fullmatch(reference):
        raise ValueError("invalid_scan_status_reference")
    try:
        state = json.loads(SCAN_STATUS_PATH.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            state = {}
    except (OSError, json.JSONDecodeError):
        state = {}
    state[reference] = {**observation, "observed_at": observed_at.isoformat(timespec="seconds"),
                        "expires_at": (observed_at + SCAN_STATUS_TTL).isoformat(timespec="seconds")}
    _write_json_atomic(SCAN_STATUS_PATH, state)


def _verified_mirror_for(reference: str, readback: dict[str, Any]) -> bool:
    """True only when this CO has a verified Dev mirror record whose tenant id equals the readback id.

    The record store keeps ids only (no tenant name), so a renewal's search names come from Salesforce; the
    id (and accountUuid, when the record carries one) must still match the readback exactly. An unreadable store,
    a missing or unverified record, or any mismatch is False (fail closed).
    """
    from integration.onboarding.renewal_mirror import mirror_tenant_ids

    try:
        records = _mirror_records()
    except ValueError:
        return False
    record = records.get(reference)
    if not isinstance(record, dict) or record.get("surface_account_id") != readback.get("surface_account_id"):
        return False
    if record.get("surface_account_id") not in mirror_tenant_ids({reference: record}):
        return False
    uuid = record.get("account_uuid")
    return uuid is None or (isinstance(uuid, str) and isinstance(readback.get("account_uuid"), str)
                            and uuid.casefold() == readback["account_uuid"].casefold())


def existing_tenant_names(account_name: str, reference: str) -> tuple[str, ...]:
    """The names to search for a Surface / Case 3 tenant that may already exist: the owner-confirmed short name (docs/60) first,
    then the full account name. An unreadable decision file falls back to the full name only."""
    full = surface_names(account_name).tenant_name
    try:
        confirmed = tenant_name_decision.confirmed_name(TENANT_NAMES_PATH, reference, full)
    except tenant_name_decision.TenantNameUnavailable:
        confirmed = None
    return (confirmed, full) if confirmed and confirmed != full else (full,)


def _scan_status_tenant_names(reference: str, surface_only: bool = False,
                              readback: dict[str, Any] | None = None) -> tuple[str, ...]:
    """Tenant name(s) to search, from one fixed, minimal Salesforce read (values stay in memory).

    Surface / Case 3 / CE-only: one name. A Case 4-6 renewal CO (owner 2026-10-07) is supported ONLY when a
    verified Dev mirror record exists for it and its tenant id equals the readback id, else
    scan_status_renewal_mirror_missing; the mirror carries the production tenant name, which is one of the CO's
    Surface / "- CE Only" names, so both are searched (the id + accountUuid row match stays mandatory).
    """
    rows = _sf_records(
        "SELECT Name, Account_Name__c, Onboarding_Product__c, Onboarding_Type__c "
        "FROM Customer_Onboarding__c WHERE Name = '" + reference + "' LIMIT 2")
    if len(rows) != 1 or not isinstance(rows[0], dict) or rows[0].get("Name") != reference:
        raise ValueError()
    row = rows[0]
    account_name = row.get("Account_Name__c")
    if not isinstance(account_name, str) or not " ".join(account_name.split()):
        raise ValueError()
    product, onboarding_type = row.get("Onboarding_Product__c"), row.get("Onboarding_Type__c")
    if product == SURFACE_ROUTE_PRODUCT and onboarding_type == SURFACE_ROUTE_TYPE:
        return existing_tenant_names(account_name, reference)
    if product == CASE3_ROUTE_PRODUCT and onboarding_type == CASE3_ROUTE_TYPE:
        return existing_tenant_names(account_name, reference)
    if product == CE_ROUTE_PRODUCT and onboarding_type == CE_ROUTE_TYPE:
        if surface_only:
            raise SurfaceSourceError("scan_status_not_applicable")  # CE-only tenants never scan
        return (ce_only_names(account_name).tenant_name,)
    case = renewal_case(product, onboarding_type)
    if case is not None and case[0] in RENEWAL_ENGINES:
        if not _verified_mirror_for(reference, readback or {}):
            raise SurfaceSourceError("scan_status_renewal_mirror_missing")
        return tuple(dict.fromkeys((surface_names(account_name).tenant_name, ce_only_names(account_name).tenant_name)))
    raise SurfaceSourceError("scan_status_route_unsupported")


def _scan_status_tenant_name(reference: str, surface_only: bool = False) -> str:
    """The first (primary) search name of ``_scan_status_tenant_names`` (non-renewal COs have exactly one)."""
    return _scan_status_tenant_names(reference, surface_only)[0]


def run_scan_status(reference: str, surface_only: bool = False) -> str:
    """Read-only scan-status sweep for one onboarded CO; every outcome is recorded as its latest scan_status check.

    The result code (success or failure) is stored with a timestamp through the check-state mechanism so the
    dashboard can show the latest one. ``scan_status_not_applicable`` (a skipped CE-only CO) is not recorded.
    """
    global _ACTIVE_RUN_LOG
    # Its own run log (2026-10-07): outside a run _log() was a throwaway, so the executions failure left no trace.
    # Step names, counts, response paths and exception types only (RunLog's redaction rules).
    _ACTIVE_RUN_LOG = RunLog(reference, "scan_status")
    log = _ACTIVE_RUN_LOG
    result = "attended_ce_runner_unavailable"
    try:
        result = _run_scan_status(reference, surface_only)
    finally:
        log.event("finish", result)
        log.write(result)
        _ACTIVE_RUN_LOG = None
    if result != "scan_status_not_applicable":
        _record_check(reference, "scan_status", result)
    return result


def _run_scan_status(reference: str, surface_only: bool = False) -> str:
    """Read-only scan-status sweep for one onboarded CO (never fills, submits, or creates).

    Requires a local readback (the captured Surface Account ID and Account
    UUID). Searches Leonardo Development (invisible search, owner 2026-10-07) for the tenant name and accepts
    exactly one row whose id AND accountUuid equal the captured values, then
    stores a minimal scan observation. It does not touch the create gate,
    the runner state, the readback evidence, or Salesforce.
    """
    if not REFERENCE.fullmatch(reference):
        return "invalid_co_reference"
    try:
        readback = json.loads(READBACK_PATH.read_text(encoding="utf-8")).get(reference)
    except (OSError, ValueError, AttributeError):
        readback = None
    if (not isinstance(readback, dict) or not isinstance(readback.get("surface_account_id"), str)
            or not isinstance(readback.get("account_uuid"), str)):
        return "scan_status_not_onboarded"
    try:
        tenant_names = _scan_status_tenant_names(reference, surface_only, readback)
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError:
        return "playwright_runtime_unavailable"
    except SurfaceSourceError as error:
        return str(error)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, json.JSONDecodeError):
        return "scan_status_source_unavailable"
    with sync_playwright() as playwright:
        try:
            with _attended_page(playwright) as page:
                _log().attach(page)
                # _search_one_row leaves exactly the expected tenant in the table (narrowed by its own domain when
                # other tenants share the name; live 2026-10-07: "A2A" returned 4 rows and the Details click below
                # then could not reach the right row), so the executions read opens that tenant only.
                tenant_name, match_row = tenant_names[0], None
                for tenant_name in tenant_names:
                    found, row = _search_one_row(page, tenant_name, readback["surface_account_id"], readback["account_uuid"])
                    if found == "unavailable":
                        return "scan_status_schema_unavailable"
                    if found == "ambiguous":
                        return "scan_status_tenant_ambiguous"
                    if found == "ok":
                        match_row = row
                        break
                if match_row is None:
                    return "scan_status_tenant_not_found"
                observation = scan_status_from_row(match_row)
                # The row-based status is always kept; the executions add to it, or leave a reason code.
                outcome = "scan_status_recorded"
                try:
                    observation.update(read_scan_executions(page, tenant_name, readback["surface_account_id"]))
                except LeonardoSessionExpired:
                    raise
                except RuntimeError as error:
                    outcome = str(error)
                try:
                    write_scan_status(reference, observation, datetime.now())
                except (OSError, ValueError):
                    return "scan_status_write_unavailable"
                return outcome
        except LoginTimeout:
            return "development_login_timeout"
        except RuntimeError as error:
            return str(error)
        except Exception:
            return "attended_ce_runner_unavailable"


def run_scan_status_all() -> dict[str, str]:
    """Read-only scan-status read for every onboarded Surface / Case 3 CO, one at a time.

    CE-only tenants are skipped (scan_status_not_applicable). A Leonardo
    session problem stops the sweep, since every later CO would fail the
    same way. Returns {CO: result}; each CO's result is also recorded as its
    latest read-only check.
    """
    try:
        references = sorted(reference for reference in json.loads(READBACK_PATH.read_text(encoding="utf-8"))
                            if isinstance(reference, str) and REFERENCE.fullmatch(reference))
    except (OSError, ValueError, AttributeError, TypeError):
        return {}
    results: dict[str, str] = {}
    for reference in references:
        result = run_scan_status(reference, surface_only=True)
        results[reference] = result
        if result != "scan_status_not_applicable":
            _record_check(reference, "scan_status", result)
        if result in ("leonardo_session_expired", "development_login_timeout", "playwright_runtime_unavailable"):
            break
    return results


# Plan control -> path in the tenant search row (schema probe 2026-10-02, CO-0649).
VALIDATION_TOGGLE_PATHS = {
    "mfaRequired": "primaryUser.isMfaRequired",
    "automatedDiscoveryEnabled": "accountSettings.reconSettings.automatedDiscoveryEnabled",
    "subDomainsReconEnabled": "subDomainsReconEnabled",
    "webDictionaryBruteForceEnabled": "webDictionaryBruteForceEnabled",
    "webDorkingEnabled": "webDorkingEnabled",
    "fullNucleiScanEnabled": "fullNucleiScanEnabled",
    "authenticatedTestingEnabled": "authenticatedTestingEnabled",
    "staticOutboundIpEnabled": "staticOutboundIpEnabled",
    "aiEnabled": "aiEnabled",
    "multipleAttackStacksEnabled": "campaignExecutionSettings.domainsMultiAttackStackSettings.enabled",
    "notificationsAllowed": "accountLicense.notificationsAllowed",
    "multipleUsersAllowed": "accountLicense.multipleUsersAllowed",
    "apiAccessAllowed": "accountLicense.apiAccessAllowed",
    "phishingEnabled": "accountLicense.phishingEnabled",
    "leakedCredentialsAllowed": "accountLicense.leakedCredentialsAllowed",
    "provisioningEnabled": "accountLicense.provisioningEnabled",
}
VALIDATION_TOGGLE_LABELS = {
    "mfaRequired": "MFA required", "automatedDiscoveryEnabled": "Automated discovery",
    "subDomainsReconEnabled": "Recon Subdomains", "webDictionaryBruteForceEnabled": "Web dictionary brute force",
    "webDorkingEnabled": "Web dorking", "fullNucleiScanEnabled": "Nuclei",
    "authenticatedTestingEnabled": "Authenticated testing", "staticOutboundIpEnabled": "Static outbound IP",
    "aiEnabled": "AI", "multipleAttackStacksEnabled": "Multiple attack stacks",
    "notificationsAllowed": "Notifications", "multipleUsersAllowed": "Multiple users", "apiAccessAllowed": "API access",
    "phishingEnabled": "Phishing", "leakedCredentialsAllowed": "Leaked Credentials", "provisioningEnabled": "Provisioning",
}
VALIDATION_SELECT_PATHS = {
    "Account Type": "accountType", "Scanning interval": "scanningInterval",
    "Leaked Credentials scanning interval": "leakedCredentialsScanningInterval", "Type": "accountLicense.licenseType",
}
VALIDATION_NUMBER_PATHS = {
    "Number of assets": "accountLicense.assetsNumber", "Number of domains": "accountLicense.domainsNumber",
    "Number of subdomains": "accountLicense.subDomainsNumber",
}
VALIDATION_LIST_PATHS = {
    "Alternate Domains (Comma Separated Values)": ("alternateDomains", "Alternate domains"),
    "SubDomains (Comma Separated Values)": ("subDomains", "Subdomains"),
    "Leaked Credentials scanned domains (Comma Separated Values)": ("leakedCredentialsScannedDomains",
                                                                   "Leaked Credentials domains"),
    "Networks (Comma Separated Values)": ("additionalNetworks", "Networks"),
}
VALIDATION_IDENTITY_PATHS = {
    "Company name": ("accountName", "Company name"), "Company primary domain": ("accountDomain", "Primary domain"),
    "First name": ("primaryUser.firstName", "Primary user first name"),
    "Last name": ("primaryUser.lastName", "Primary user last name"),
    "Organization Email": ("primaryUser.email", "Primary user email"),
}
VALIDATION_BLANK_PATHS = {"Phone number": "primaryUser.phoneNumber", "Job title": "primaryUser.jobTitle"}


def _row_value(row: dict[str, Any], path: str) -> Any:
    value: Any = row
    for part in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


# Leonardo's stored spelling of a form option, where it differs beyond case and
# separators (validate-all 2026-10-02: the form's "None" interval is NO_SCHEDULE).
_ENUM_ALIASES = {"noschedule": "none"}


def _norm_enum(value: Any) -> str:
    """'Prepaid annual subscription' == 'PREPAID_ANNUAL_SUBSCRIPTION'; None/''/'NO_SCHEDULE' == 'none'."""
    text = re.sub(r"[^a-z0-9]", "", str(value).casefold()) if value not in (None, "") else ""
    text = text or "none"
    return _ENUM_ALIASES.get(text, text)


def _norm_text(value: Any) -> str:
    return " ".join(str(value).casefold().split()).rstrip(".") if value is not None else ""


def _epoch_dates(value: Any) -> set[str]:
    """An epoch-ms licence date as ISO dates in UTC and local time (a day boundary may fall between)."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return set()
    try:
        return {datetime.fromtimestamp(value / 1000, tz=timezone.utc).date().isoformat(),
                datetime.fromtimestamp(value / 1000).date().isoformat()}
    except (OverflowError, OSError, ValueError):
        return set()


def primary_user_match(row: dict[str, Any], salesforce: dict[str, Any] | None) -> tuple[bool | None, str]:
    """Pure: does the tenant's Leonardo primaryUser equal the CO's Salesforce primary user?

    Returns (True | False | None, reason code); never the values. The Add Account form is
    filled with the fixed attended user, so the match only becomes true once the customer's
    primary user exists on the tenant. Salesforce supplies one full name (Primary_User_Name__c)
    and optionally an email; first + last name are compared as one case/space-insensitive name
    and the email, when Salesforce has one, case-insensitively. Missing data never matches.
    """
    want_name = _norm_text((salesforce or {}).get("name"))
    if not want_name:
        return None, "salesforce_primary_user_missing"
    user = row.get("primaryUser") if isinstance(row, dict) else None
    if not isinstance(user, dict):
        return False, "primary_user_missing_on_tenant"
    found_name = _norm_text(" ".join(str(user.get(key) or "") for key in ("firstName", "lastName")))
    if found_name != want_name:
        return False, "primary_user_name_differs"
    want_email = _norm_text((salesforce or {}).get("email"))
    if want_email and _norm_text(user.get("email")) != want_email:
        return False, "primary_user_email_differs"
    return True, "primary_user_matches"


def validate_row(row: dict[str, Any], plan: dict[str, Any] | None,
                 entered: tuple[str, str] | None = None, route: str | None = None,
                 primary_user: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Compare one tenant search row with the route's fill plan (read-only, pure).

    Each check is {"check", "group", "status"} with status ok / drift /
    unknown / info / warn, plus "expected"/"found" for booleans, enums, numbers and
    dates only. Without a plan (source unavailable) only the account status,
    scan, and people checks run.
    """
    checks: list[dict[str, Any]] = []

    def add(group: str, name: str, status: str, expected: Any = None, found: Any = None, safe: bool = True) -> None:
        item: dict[str, Any] = {"group": group, "check": name, "status": status}
        if safe and (expected is not None or found is not None):
            item["expected"], item["found"] = expected, found
        checks.append(item)

    # Account status.
    for name, path, want in (("Account enabled", "enabled", True), ("Not deleted", "isDeleted", False),
                             ("Licence enabled", "accountLicense.enabled", True)):
        found = _row_value(row, path)
        add("Account", name, "ok" if found is want else "drift", want, found)
    if plan is not None:
        for label, key in VALIDATION_SELECT_PATHS.items():
            if label not in plan.get("selects", {}):
                continue
            want, found = plan["selects"][label], _row_value(row, key)
            add("Licence" if label == "Type" else "Settings", label if label != "Type" else "Licence type",
                "ok" if _norm_enum(want) == _norm_enum(found) else "drift", want, found)
        for label, key in VALIDATION_NUMBER_PATHS.items():
            if label not in plan.get("texts", {}):
                continue
            want, found = int(plan["texts"][label]), _row_value(row, key)
            add("Licence", label, "ok" if found == want else "drift", want, found)
        start, end = plan.get("license_start"), plan.get("license_end")
        if end is not None:
            found = sorted(_epoch_dates(_row_value(row, "accountLicense.expirationDate")))
            add("Licence", "Expiration date", "ok" if end.isoformat() in found else "drift",
                end.isoformat(), found[0] if found else None)
        found_start = sorted(_epoch_dates(_row_value(row, "accountLicense.startDate")))
        if entered is not None:
            add("Licence", "Start date", "ok" if entered[0] in found_start else "drift",
                entered[0], found_start[0] if found_start else None)
        else:
            add("Licence", "Start date", "info", None, found_start[0] if found_start else None)
        for key, target in plan.get("checkboxes", {}).items():
            path = VALIDATION_TOGGLE_PATHS.get(key)
            if path is None:
                continue  # not exposed in the search row (e.g. Scan now, Include subdomains)
            found = _row_value(row, path)
            add("People" if key == "mfaRequired" else "Settings", VALIDATION_TOGGLE_LABELS[key],
                "ok" if found is target else "drift", target, found)
        for label, (key, name) in VALIDATION_IDENTITY_PATHS.items():
            if label not in plan.get("texts", {}):
                continue
            same = _norm_text(plan["texts"][label]) == _norm_text(_row_value(row, key))
            add("People" if key.startswith("primaryUser") else "Account", name, "ok" if same else "drift", safe=False)
        for label, (key, name) in VALIDATION_LIST_PATHS.items():
            if label in plan.get("texts", {}):
                want = {_norm_text(v) for v in str(plan["texts"][label]).split(",") if v.strip()}
            elif label in (plan.get("blank_texts") or ()):
                want = set()
            else:
                continue
            found_list = _row_value(row, key)
            found_set = {_norm_text(v) for v in found_list} if isinstance(found_list, list) else None
            add("Domains", name, "ok" if found_set == want else "drift",
                f"{len(want)} item(s)", f"{len(found_set)} item(s)" if found_set is not None else None)
        if "User email domains  (Comma Separated Values)" in plan.get("texts", {}):
            want = {_norm_text(v) for v in plan["texts"]["User email domains  (Comma Separated Values)"].split(",")}
            found_list = _row_value(row, "userEmailDomains")
            found_set = {_norm_text(v) for v in found_list} if isinstance(found_list, list) else set()
            # The customer's domain is added later with the customer user, so "includes" is enough.
            add("People", "User email domains include the plan", "ok" if want <= found_set else "drift",
                f"{len(want)} required", f"{len(found_set)} present")
        for label, key in VALIDATION_BLANK_PATHS.items():
            if label in (plan.get("blank_texts") or ()):
                add("People", f"{label} empty", "ok" if _row_value(row, key) in (None, "") else "drift", safe=False)
        if plan.get("advanced_texts", {}).get("Maximum scan Duration (hours)"):
            want, found = int(plan["advanced_texts"]["Maximum scan Duration (hours)"]), _row_value(row, "campaignsTimeoutInHours")
            if found is None:
                # Not in the search data: CO-0649's row has campaignsTimeoutInHours = null while the
                # Edit form shows 90 h (operator-confirmed 2026-10-02), so it is reported, not judged.
                add("Settings", "Maximum scan duration (h)", "info", None, "not in search data (check the Edit form)")
            else:
                add("Settings", "Maximum scan duration (h)", "ok" if found == want else "drift", want, found)
    if route in SPYCLOUD_ROUTES:
        # Informational only (owner decision 2026-10-08): SpyCloud ON is Leonardo's default and the expected
        # state; OFF is only a note (someone changed it by hand), never a drift.
        from integration.onboarding.leonardo_inventory import spycloud_enabled
        spy = spycloud_enabled(row)
        if spy is True:
            add("Settings", "SpyCloud is ON (default)", "ok", True, True)
        elif spy is False:
            add("Settings", "SpyCloud is OFF (default is ON)", "warn")
        else:
            add("Settings", "SpyCloud state not readable", "unknown")
    if primary_user is not None:
        matches, _reason = primary_user_match(row, primary_user)
        add("People", "Primary user is the Salesforce primary user", "unknown" if matches is None else "ok" if matches else "info",
            None, None if matches is None else "yes" if matches else "not yet")
    operators = _row_value(row, "operatorAccounts")
    add("People", "Operator Account", "info", None, "assigned" if operators else "not assigned")
    add("People", "Customer accepted terms of use", "info", None,
        "yes" if _row_value(row, "termsOfUseApproval") else "not yet")
    scan = scan_status_from_row(row)
    add("Scan", "Scan status", "info", None, scan["state"])
    timed_out = _row_value(row, "lastReconExecutionData.timedOutActions")
    if isinstance(timed_out, list):
        add("Scan", "Timed-out scan actions", "ok" if not timed_out else "drift", 0, len(timed_out))
    pending = _row_value(row, "pendingValidationAssets")
    if isinstance(pending, int) and not isinstance(pending, bool):
        add("Scan", "Pending validation assets", "info", None, pending)
    return checks


def write_validation(reference: str, route: str, checks: list[dict[str, Any]], observed_at: datetime,
                     plan_note: str = "", primary_user_matches: bool | None = None,
                     primary_user_reason: str = "") -> None:
    if not REFERENCE.fullmatch(reference):
        raise ValueError("invalid_validation_reference")
    try:
        state = json.loads(VALIDATION_PATH.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            state = {}
    except (OSError, json.JSONDecodeError):
        state = {}
    state[reference] = {"route": route, "checks": checks, "plan_note": plan_note,
                        "observed_at": observed_at.isoformat(timespec="seconds"),
                        "expires_at": (observed_at + VALIDATION_TTL).isoformat(timespec="seconds")}
    if primary_user_reason:
        # Booleans, a reason code and a date only; never the names or emails compared.
        state[reference].update({"primary_user_matches": primary_user_matches,
                                 "primary_user_reason": primary_user_reason,
                                 "primary_user_checked_on": observed_at.date().isoformat()})
    _write_json_atomic(VALIDATION_PATH, state)


def _validation_route(reference: str) -> tuple[str, str]:
    """(route engine, tenant name) from one fixed, minimal Salesforce read."""
    rows = _sf_records(
        "SELECT Name, Account_Name__c, Onboarding_Product__c, Onboarding_Type__c "
        "FROM Customer_Onboarding__c WHERE Name = '" + reference + "' LIMIT 2")
    if len(rows) != 1 or not isinstance(rows[0], dict) or rows[0].get("Name") != reference:
        raise ValueError()
    row = rows[0]
    account_name = row.get("Account_Name__c")
    if not isinstance(account_name, str) or not " ".join(account_name.split()):
        raise ValueError()
    pair = (row.get("Onboarding_Product__c"), row.get("Onboarding_Type__c"))
    if pair == (SURFACE_ROUTE_PRODUCT, SURFACE_ROUTE_TYPE):
        return SURFACE_ENGINE, existing_tenant_names(account_name, reference)[0]
    if pair == (CASE3_ROUTE_PRODUCT, CASE3_ROUTE_TYPE):
        return CASE3_ENGINE, existing_tenant_names(account_name, reference)[0]
    if pair == (CE_ROUTE_PRODUCT, CE_ROUTE_TYPE):
        return CE_ENGINE, ce_only_names(account_name).tenant_name
    raise SurfaceSourceError("validation_route_unsupported")


def _salesforce_primary_user(reference: str) -> dict[str, str] | None:
    """The CO's Salesforce primary user (name, optional email), in memory only; None when unreadable."""
    for fields in ("Primary_User_Name__c, Primary_User_Email__c", "Primary_User_Name__c"):
        try:
            rows = _sf_records("SELECT " + fields + " FROM Customer_Onboarding__c WHERE Name = '" + reference + "' LIMIT 2")
        except Exception:  # noqa: BLE001 - fall back to the name-only read, then to "not checked"
            continue
        if len(rows) == 1 and isinstance(rows[0], dict):
            name, email = rows[0].get("Primary_User_Name__c"), rows[0].get("Primary_User_Email__c")
            return {"name": name if isinstance(name, str) else "", "email": email if isinstance(email, str) else ""}
    return None


def run_validate(reference: str) -> str:
    """Read-only Surface validation of one onboarded CO (never fills, submits, or creates).

    Matches the tenant by the captured id AND accountUuid, recomputes the
    route plan from a fresh Salesforce read, compares them with validate_row,
    and also refreshes the scan observation. A plan that cannot be rebuilt
    (source changed or unavailable) still records the account/scan checks.
    """
    prepared = _validation_inputs(reference)
    if isinstance(prepared, str):
        return prepared
    route, tenant_name, ids, plan, plan_note, entered = prepared
    try:
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError:
        return "playwright_runtime_unavailable"
    with sync_playwright() as playwright:
        try:
            with _attended_page(playwright) as page:
                searched = _search_tenants(page, None, tenant_name)  # invisible search (owner 2026-10-07)
                if searched is None:
                    return "validation_schema_unavailable"
                matches = _match_captured_row(searched.rows, ids)
                if len(matches) != 1:
                    return "validation_tenant_not_found"
                return _record_validation(reference, route, matches[0], plan, plan_note, entered)
        except LoginTimeout:
            return "development_login_timeout"
        except RuntimeError as error:
            return str(error)
        except Exception:
            return "attended_ce_runner_unavailable"


def _validation_inputs(reference: str) -> "str | tuple[str, str, tuple[str, str], dict[str, Any] | None, str, tuple[str, str] | None]":
    """(route, tenant name, captured IDs, plan, plan note, entered licence dates), or a result code."""
    if not REFERENCE.fullmatch(reference):
        return "invalid_co_reference"
    ids = _readback_ids(reference)
    if ids is None:
        return "validation_not_onboarded"
    if is_dev_mirror_tenant(ids[0]):  # owner 2026-10-06: a renewal mirror is labelled and not drift-validated
        return DEV_MIRROR_SKIP_REASON
    try:
        route, tenant_name = _validation_route(reference)
    except SurfaceSourceError as error:
        return str(error)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError, json.JSONDecodeError):
        return "validation_source_unavailable"
    plan: dict[str, Any] | None = None
    plan_note = ""
    entered: tuple[str, str] | None = None
    try:
        record = load_runner_state().get(reference) or {}
        if record.get("license_start_entered") and record.get("license_end_entered"):
            entered = (record["license_start_entered"], record["license_end_entered"])
    except RunnerStateUnavailable:
        record = {}
    try:
        contract = ROUTES[route]
        source = contract.load_source(reference)
        run_day = date.fromisoformat(entered[0]) if entered else None
        plan = contract.build_fill(source, run_day)
        if entered is None:
            plan["license_start"] = None  # the creation day is not recorded for older runs
    except (RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        plan, plan_note = None, str(error) or "plan_unavailable"
    return route, tenant_name, ids, plan, plan_note, entered


def _record_validation(reference: str, route: str, row: dict[str, Any], plan: dict[str, Any] | None,
                       plan_note: str, entered: tuple[str, str] | None) -> str:
    """Compare one matched tenant row with its plan; store the checks and the scan observation."""
    salesforce_user = _salesforce_primary_user(reference)
    checks = validate_row(row, plan, entered, route, salesforce_user)
    matches, reason = primary_user_match(row, salesforce_user) if salesforce_user is not None else (None, "salesforce_primary_user_unreadable")
    try:
        now = datetime.now()
        write_validation(reference, route, checks, now, plan_note, matches, reason)
        write_scan_status(reference, scan_status_from_row(row), now)
    except (OSError, ValueError):
        return "validation_write_unavailable"
    drift = sum(1 for check in checks if check["status"] == "drift")
    return "validation_recorded" if not drift else "validation_drift_found"


def run_validate_all() -> dict[str, str]:
    """Read-only validation of every onboarded CO, one at a time; stops on a session problem."""
    try:
        references = sorted(reference for reference in json.loads(READBACK_PATH.read_text(encoding="utf-8"))
                            if isinstance(reference, str) and REFERENCE.fullmatch(reference))
    except (OSError, ValueError, AttributeError, TypeError):
        return {}
    results: dict[str, str] = {}
    for reference in references:
        results[reference] = result = run_validate(reference)
        _record_check(reference, "validation", result)
        if result in SESSION_STOP_RESULTS:
            break
    return results


# --- Manual SpyCloud tool for Credential Exposure tenants (owner decision 2026-10-08) -------
# Leonardo's Add Account creates tenants with leakedCredentialsSettings.spyCloudSettings.enabled = true and
# the owner wants it LEFT ON (2026-10-08; this supersedes the 2026-10-05 "OFF on LC tenants" rule). Nothing
# in the create or renewal runs touches it any more. What stays is this standalone, write-gated tool
# (CLI --spycloud-off, plus the read-only dashboard check) for the rare case of turning it OFF by hand.
# The tenant's Edit form (row menu > Edit > both "Advanced options" sections) carries the
# checkbox input[name="spyCloudEnabled"]; Confirm posts /api/v1/backoffice/account/{id}/edit.
# This is a Leonardo WRITE: it needs an explicit confirm_write (CLI: --spycloud-off --co CO-XXXX
# --confirm-write), Development only. Without it the run is a dry run (open Edit, report, Cancel).
# The runner touches only that one checkbox, then Confirm, and passively observes the app's own
# reply; it never builds the request. Hazard row actions (Access, Scan now, Stop scan, Delete) are
# never clicked.
SPYCLOUD_EDIT_SELECTOR = '[data-am="Button-Grid_Edit"]'
SPYCLOUD_CHECKBOX_NAME = "spyCloudEnabled"
SPYCLOUD_CHECKBOX_SELECTOR = f'input[type=checkbox][name="{SPYCLOUD_CHECKBOX_NAME}"]'
SPYCLOUD_ADVANCED_TEXT = "Advanced options"
SPYCLOUD_EDIT_PATH = re.compile(r"/api/v1/backoffice/account/([A-Za-z0-9_-]{1,64})/edit")
SPYCLOUD_EDIT_TIMEOUT_MS = 30_000
SPYCLOUD_ROUTES = frozenset({CE_ENGINE, CASE3_ENGINE})  # Credential Exposure routes; the Surface-only route never
SPYCLOUD_STATE_PATH = state_file(Path(__file__).resolve().parents[1] / "integration" / "attended_spycloud.json")
# Outcomes that verified the flag (2026-10-08): ON is the expected default, OFF is informational only.
# spycloud_on_verified / spycloud_already_on = ON (manual --spycloud-on); spycloud_dry_run_off = OFF (informational).
SPYCLOUD_ON_OUTCOMES = frozenset({"spycloud_dry_run_on", "spycloud_on_verified", "spycloud_already_on"})
SPYCLOUD_OFF_OUTCOMES = frozenset({"spycloud_off_verified", "spycloud_already_off", "spycloud_dry_run_off"})
SPYCLOUD_OK_OUTCOMES = SPYCLOUD_ON_OUTCOMES | SPYCLOUD_OFF_OUTCOMES  # the flag was read: not a failure


def spycloud_state_of(outcome: str) -> str:
    """Return on (expected default), off (informational) or unknown (the run did not verify the flag)."""
    return "on" if outcome in SPYCLOUD_ON_OUTCOMES else "off" if outcome in SPYCLOUD_OFF_OUTCOMES else "unknown"


# The only row-menu items this runner may click (Details: scan status; Edit: SpyCloud). Everything else
# in that menu (_Access, _Scan_Now, _Stop_Scan, _Delete) is a hazard.
ROW_ACTIONS_ALLOWED = frozenset({SCAN_EXEC_DETAILS_SELECTOR, SPYCLOUD_EDIT_SELECTOR})
# After-create hook (CE and Case 3, after readback_verified). DISABLED by the owner on 2026-10-08: SpyCloud
# stays ON as Leonardo creates it, so no automatic Leonardo write follows a create. (It was enabled on 2026-10-05
# after CO-0679 verified spycloud_off_verified.) The standalone --spycloud-off stays available as a manual tool.
SPYCLOUD_AFTER_CREATE_ENABLED = False


def _is_spycloud_edit_response(response: Any) -> bool:
    """Exactly the app's own edit POST on the Development origin (any tenant id; the caller compares it)."""
    try:
        return (response.request.method == "POST" and _url_origin(response.url) == DEVELOPMENT_ORIGIN
                and SPYCLOUD_EDIT_PATH.fullmatch(_url_path(response.url)) is not None)
    except Exception:
        return False


def _open_row_action(page: Any, tenant_name: str, item_selector: str) -> None:
    """Select the tenant row, open its row menu, click one allow-listed item (never a hazard item)."""
    if item_selector not in ROW_ACTIONS_ALLOWED:
        raise ValueError("row_action_not_allowed")
    stage = "row"
    try:
        page.locator("tr, [role='row']").filter(has_text=tenant_name).first.click(timeout=FIELD_TIMEOUT_MS)
        stage = "menu"
        page.locator(SCAN_EXEC_ROW_MENU_SELECTOR).first.click(timeout=FIELD_TIMEOUT_MS)
        stage = "item"
        page.locator(item_selector).first.click(timeout=FIELD_TIMEOUT_MS)
    except Exception as exc:
        exc.row_action_stage = stage  # type: ignore[attr-defined]  # which click failed (live 2026-10-21: details_open for CO-0800)
        try:  # integers only: how many rows, matching rows and row-menu buttons the page shows; never a name or an id
            rows = page.locator("tr, [role='row']")
            exc.row_action_counts = {  # type: ignore[attr-defined]
                "rows": int(rows.count()), "matching_rows": int(rows.filter(has_text=tenant_name).count()),
                "menu_buttons": int(page.locator(SCAN_EXEC_ROW_MENU_SELECTOR).count())}
        except Exception:
            exc.row_action_counts = {}  # type: ignore[attr-defined]
        exc.row_action_menu_items = []  # type: ignore[attr-defined]
        if stage == "item":  # the menu was open: name its items (data-am tokens such as Button-Grid_Details), never row text
            try:
                items = page.locator(ROW_MENU_ITEMS_SELECTOR)
                names = [items.nth(index).get_attribute("data-am") for index in range(min(int(items.count()), 12))]
                exc.row_action_menu_items = [n for n in names  # type: ignore[attr-defined]
                                             if isinstance(n, str) and re.fullmatch(r"Button-Grid_[A-Za-z0-9_]{1,40}", n)]
            except Exception:
                pass
        raise


def _spycloud_cancel(page: Any) -> bool:
    """Close the Edit form without saving: its own Cancel when unique, else Escape. False = not confirmed closed."""
    try:
        cancel = page.get_by_role("button", name="Cancel", exact=True)
        if cancel.count() == 1:
            cancel.first.click(timeout=FIELD_TIMEOUT_MS)
            return True
    except Exception as exc:
        _log().error("spycloud", "cancel", exc)
    try:
        page.keyboard.press("Escape")
    except Exception:
        pass
    return False


def _search_one_row(page: Any, tenant_name: str, expected_id: str,
                    expected_uuid: str | None) -> tuple[str, dict[str, Any] | None]:
    """Invisible search that leaves exactly the expected tenant in the table: ("ok" | "unavailable" |
    "not_found" | "ambiguous", row).

    Searched by name first. When other tenants also contain that name (2026-10-06 live: "A2A" returned 4 rows),
    the search is repeated once with the expected row's own primary domain, read from the reply. Either way the
    result must be exactly one row with the expected id (and accountUuid), so the row clicked next is that tenant.
    """
    def expected(row: Any) -> bool:
        return (isinstance(row, dict) and row.get("id") == expected_id
                and (expected_uuid is None or (isinstance(row.get("accountUuid"), str)
                                               and row["accountUuid"].casefold() == expected_uuid.casefold())))

    searched = _search_tenants(page, None, tenant_name)
    if searched is None:
        return "unavailable", None
    matches = [row for row in searched.rows if expected(row)]
    if len(matches) != 1:
        return "not_found", None
    if len(searched.rows) == 1 and searched.total_count == 1:
        return "ok", matches[0]
    domain = matches[0].get("accountDomain")
    if not (isinstance(domain, str) and domain.strip()):
        return "ambiguous", None
    _log().event("tenant_search", "narrow_by_domain", detail=f"name rows={len(searched.rows)}")
    searched = _search_tenants(page, None, domain.strip())
    if searched is None:
        return "unavailable", None
    matches = [row for row in searched.rows if expected(row)]
    if len(matches) != 1:
        return "not_found", None
    if len(searched.rows) != 1 or searched.total_count != 1:
        return "ambiguous", None
    return "ok", matches[0]


def _spycloud_row(page: Any, tenant_name: str, expected_id: str, expected_uuid: str | None) -> tuple[str, bool | None]:
    """Search the tenant and return (result, spycloud_enabled): result "ok" or a reason code.

    The search must return exactly the one expected row (id, and accountUuid when given), so the
    row the runner clicks next is that tenant and no other (``_search_one_row``: narrowed by the row's own
    primary domain when the name also matches other tenants; still ambiguous → fail closed).
    """
    from integration.onboarding import leonardo_inventory as inventory

    found, row = _search_one_row(page, tenant_name, expected_id, expected_uuid)
    if found != "ok":
        return {"unavailable": "spycloud_readback_unavailable", "not_found": "spycloud_tenant_not_found",
                "ambiguous": "spycloud_row_ambiguous"}[found], None
    return "ok", inventory.spycloud_enabled(row)


# Outcome codes per target state of the one checkbox (False = --spycloud-off, True = --spycloud-on).
_SPYCLOUD_CODES = {
    False: {"already": "spycloud_already_off", "dry_run": "spycloud_dry_run_on", "toggle_failed": "spycloud_uncheck_failed",
            "verified": "spycloud_off_verified", "still": "spycloud_readback_still_on"},
    True: {"already": "spycloud_already_on", "dry_run": "spycloud_dry_run_off", "toggle_failed": "spycloud_check_failed",
           "verified": "spycloud_on_verified", "still": "spycloud_readback_still_off"},
}


def set_spycloud_off(page: Any, tenant_name: str, expected_id: str, *, expected_uuid: str | None = None,
                     confirm_write: bool = False) -> str:
    """Turn SpyCloud OFF on one Leonardo Development tenant, or (without confirm_write) report it.

    Outcomes: spycloud_off_verified (saved and the re-read row says false), spycloud_already_off (no save),
    spycloud_dry_run_on (no confirm_write: Edit opened, checkbox still ON, cancelled). Anything else is a
    reason code: spycloud_environment_not_supported, spycloud_readback_unavailable,
    spycloud_tenant_not_found, spycloud_row_ambiguous, spycloud_edit_unavailable,
    spycloud_advanced_options_unavailable, spycloud_checkbox_missing, spycloud_checkbox_ambiguous,
    spycloud_checkbox_unreadable, spycloud_uncheck_failed, spycloud_confirm_unavailable,
    spycloud_save_no_signal, spycloud_save_id_mismatch, spycloud_save_failed, spycloud_readback_still_on,
    spycloud_readback_missing, spycloud_saved_unverified (2xx save, re-read failed twice), spycloud_cancel_unavailable. A 401/403 raises LeonardoSessionExpired.
    The form is cancelled (or Escape pressed) wherever nothing was saved.
    """
    return _set_spycloud(page, tenant_name, expected_id, expected_uuid=expected_uuid, confirm_write=confirm_write,
                         target=False)


def set_spycloud_on(page: Any, tenant_name: str, expected_id: str, *, expected_uuid: str | None = None,
                    confirm_write: bool = False) -> str:
    """Turn SpyCloud back ON on one Leonardo Development tenant, or (without confirm_write) report it.

    Same steps and guards as ``set_spycloud_off`` (one implementation). Outcomes: spycloud_on_verified (saved and the
    re-read row says true), spycloud_already_on (no save), spycloud_dry_run_off (no confirm_write: Edit opened,
    checkbox OFF, cancelled). Failures: the codes of ``set_spycloud_off`` with spycloud_check_failed (the checkbox
    would not tick) and spycloud_readback_still_off (the re-read row still says false) in place of the uncheck and
    still-on codes. A 401/403 raises LeonardoSessionExpired.
    """
    return _set_spycloud(page, tenant_name, expected_id, expected_uuid=expected_uuid, confirm_write=confirm_write,
                         target=True)


def _set_spycloud(page: Any, tenant_name: str, expected_id: str, *, expected_uuid: str | None, confirm_write: bool,
                  target: bool) -> str:
    """Shared implementation: set the spyCloudEnabled checkbox of one tenant to ``target`` (write-gated)."""
    codes = _SPYCLOUD_CODES[target]
    if _url_origin(page.url) != DEVELOPMENT_ORIGIN or not re.fullmatch(SURFACE_ACCOUNT_ID_PATTERN, expected_id or ""):
        return "spycloud_environment_not_supported"
    found, _before = _spycloud_row(page, tenant_name, expected_id, expected_uuid)
    if found != "ok":
        return found
    try:
        _open_row_action(page, tenant_name, SPYCLOUD_EDIT_SELECTOR)
    except Exception as exc:
        _log().error("spycloud", "edit_open", exc)
        _spycloud_cancel(page)
        return "spycloud_edit_unavailable"

    def stop(reason: str) -> str:
        """Nothing was saved: close the form and report the reason (a form that stays open is reported)."""
        closed = _spycloud_cancel(page)
        if closed or reason not in (codes["already"], codes["dry_run"]):
            return reason
        return "spycloud_cancel_unavailable"

    try:
        expanders = page.get_by_text(SPYCLOUD_ADVANCED_TEXT, exact=True)
        expander_count = expanders.count()
        for index in range(expander_count):
            expanders.nth(index).click(timeout=FIELD_TIMEOUT_MS)
        checkbox = page.locator(SPYCLOUD_CHECKBOX_SELECTOR)
        found_count = checkbox.count()
    except Exception as exc:
        _log().error("spycloud", "advanced_options", exc)
        return stop("spycloud_advanced_options_unavailable")
    if found_count == 0:
        return stop("spycloud_advanced_options_unavailable" if expander_count == 0 else "spycloud_checkbox_missing")
    if found_count > 1:
        return stop("spycloud_checkbox_ambiguous")
    try:
        checked = checkbox.first.is_checked()
    except Exception as exc:
        _log().error("spycloud", "checkbox_read", exc)
        return stop("spycloud_checkbox_unreadable")
    if not isinstance(checked, bool):
        return stop("spycloud_checkbox_unreadable")
    if checked is target:
        return stop(codes["already"])
    if not confirm_write:
        return stop(codes["dry_run"])
    # Approved write: set this one checkbox (re-read), then Confirm.
    if not _set_checkbox(page, SPYCLOUD_CHECKBOX_NAME, target):
        return stop(codes["toggle_failed"])
    confirm = page.get_by_role("button", name="Confirm", exact=True)
    try:
        if confirm.count() != 1:
            return stop("spycloud_confirm_unavailable")
    except Exception as exc:
        _log().error("spycloud", "confirm_locate", exc)
        return stop("spycloud_confirm_unavailable")
    try:
        with page.expect_response(_is_spycloud_edit_response, timeout=SPYCLOUD_EDIT_TIMEOUT_MS) as info:
            confirm.first.click(timeout=FIELD_TIMEOUT_MS)
        response = info.value
    except Exception as exc:
        # Uncertain: the click may or may not have saved. Never re-click; a dry run shows the state.
        _log().error("spycloud", "save_response", exc)
        _spycloud_cancel(page)
        return "spycloud_save_no_signal"
    match = SPYCLOUD_EDIT_PATH.fullmatch(_url_path(response.url))
    if match is None or match.group(1) != expected_id:
        _log().event("spycloud", "wrong_tenant_edit_observed")
        _spycloud_cancel(page)
        return "spycloud_save_id_mismatch"
    if response.status in (401, 403):
        _log().event("spycloud", str(response.status), detail="leonardo session expired")
        raise LeonardoSessionExpired()
    if not 200 <= response.status < 300:
        _log().event("spycloud", "save_status", detail=str(response.status))
        _spycloud_cancel(page)
        return "spycloud_save_failed"
    # Read-after-write: the tenant row itself must now say the target value. The save returned 2xx, so a failed
    # re-read is "saved, unverified" (one retry), never a reason code that reads as "nothing written".
    found, after = _spycloud_row(page, tenant_name, expected_id, expected_uuid)
    if found != "ok":
        found, after = _spycloud_row(page, tenant_name, expected_id, expected_uuid)
    if found != "ok":
        _log().event("spycloud", "saved_readback", detail=found)
        return "spycloud_saved_unverified"
    if after is target:
        return codes["verified"]
    return codes["still"] if after is (not target) else "spycloud_readback_missing"


def write_spycloud_state(reference: str, outcome: str, mode: str, observed_at: datetime) -> None:
    """Store one CO's latest SpyCloud outcome (replaces the previous; atomic). mode: standalone, dry_run, after_create.

    ``warning`` (2026-10-08) means the flag was NOT verified (a failure or unknown outcome); ON and OFF are both
    verified states. Records written before that date (dry_run_on carried warning=True) stay loadable: readers
    derive the state from ``outcome`` (``spycloud_state_of``), never from the stored flag.
    """
    if not REFERENCE.fullmatch(reference) or mode not in ("standalone", "dry_run", "after_create"):
        raise ValueError("invalid_spycloud_record")
    if not re.fullmatch(r"[a-z_]{1,64}", outcome or ""):
        raise ValueError("invalid_spycloud_record")
    try:
        state = json.loads(SPYCLOUD_STATE_PATH.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            state = {}
    except (OSError, json.JSONDecodeError):
        state = {}
    state[reference] = {"outcome": outcome, "mode": mode, "observed_at": observed_at.isoformat(timespec="seconds"),
                        "warning": outcome not in SPYCLOUD_OK_OUTCOMES}
    _write_json_atomic(SPYCLOUD_STATE_PATH, state)


def _record_spycloud(reference: str, outcome: str, mode: str) -> None:
    """Best-effort state record (manual tool only) plus a run-log warning when the SpyCloud flag was not verified."""
    _log().event("spycloud", outcome, detail=mode)
    if outcome not in SPYCLOUD_OK_OUTCOMES:
        _log().event("spycloud_warning", "not_verified", detail="SpyCloud flag not read: re-run the SpyCloud check")
    elif outcome in SPYCLOUD_OFF_OUTCOMES:
        _log().event("spycloud_note", "off", detail="SpyCloud is OFF (Leonardo's default is ON); informational only")
    try:
        write_spycloud_state(reference, outcome, mode, datetime.now())
    except (OSError, ValueError):
        _log().event("spycloud", "state_write_unavailable")


def _spycloud_after_create(page: Any, reference: str, engine: str, tenant_name: str, account_id: str,
                           account_uuid: str) -> None:
    """Disabled hook (SPYCLOUD_AFTER_CREATE_ENABLED False, owner 2026-10-08): no automatic SpyCloud write.

    Kept as an explicit kill-switch seam; if ever re-enabled it never raises and never alters the create result."""
    if not SPYCLOUD_AFTER_CREATE_ENABLED or engine not in SPYCLOUD_ROUTES:
        return
    try:
        outcome = set_spycloud_off(page, tenant_name, account_id, expected_uuid=account_uuid, confirm_write=True)
    except LeonardoSessionExpired:
        outcome = "leonardo_session_expired"
    except Exception as exc:  # noqa: BLE001 - the create already succeeded; report, never undo
        _log().error("spycloud", "after_create", exc)
        outcome = "spycloud_hook_error"
    _record_spycloud(reference, outcome, "after_create")


# Outcomes reached only after Confirm was clicked: the save may have happened but is not verified.
SPYCLOUD_AFTER_CONFIRM_RESULTS = frozenset({
    "spycloud_save_no_signal", "spycloud_save_id_mismatch", "spycloud_save_failed",
    "spycloud_readback_still_on", "spycloud_readback_still_off", "spycloud_readback_missing",
    "spycloud_saved_unverified", "leonardo_session_expired"})


def spycloud_write_label(result: str, confirm_write: bool) -> str:
    """What the CLI may claim about the Leonardo write; never "attempted" for a run that stopped before Confirm."""
    if result in ("spycloud_off_verified", "spycloud_on_verified"):
        return "verified"
    if confirm_write and result in SPYCLOUD_AFTER_CONFIRM_RESULTS:
        return "attempted_unverified"
    return "not_performed"


# Renewal mirrors of Cases 4-6 carry Leaked Credentials too, so the manual SpyCloud tool/check may target them
# (the renewal runs themselves never touch SpyCloud; owner 2026-10-08).
SPYCLOUD_MIRROR_ROUTES = frozenset({"case_4_renew_surface_new_ce", RENEWAL_CASE5_ENGINE, "case_6_renew_both"})


def _spycloud_mirror_target(reference: str) -> tuple[str, str] | None:
    """(renewal engine, tenant name) for a renewal CO with a verified Dev mirror that renews CE, else None."""
    record = _mirror_records().get(reference)
    if not (isinstance(record, dict) and record.get("mirror_of_production") is True
            and record.get("status") == "verified"):
        return None
    rows = _sf_records(
        "SELECT Name, Account_Name__c, Onboarding_Product__c, Onboarding_Type__c "
        "FROM Customer_Onboarding__c WHERE Name = '" + reference + "' LIMIT 2")
    if len(rows) != 1 or not isinstance(rows[0], dict) or rows[0].get("Name") != reference:
        raise ValueError()
    case = renewal_case(rows[0].get("Onboarding_Product__c"), rows[0].get("Onboarding_Type__c"))
    account_name = rows[0].get("Account_Name__c")
    if case is None or not case[3] or not isinstance(account_name, str) or not " ".join(account_name.split()):
        return None
    return case[0], surface_names(account_name).tenant_name


def run_spycloud_off(reference: str, *, confirm_write: bool = False, env_name: str = "dev") -> str:
    """Manual standalone SpyCloud OFF for one onboarded CE / Case 3 CO in Leonardo Development.

    (``run_spycloud_on`` is the same run with the target ON; both share ``_run_spycloud``.)

    Not part of any create or renewal run (SpyCloud stays ON by default, owner 2026-10-08); a Leonardo write
    only with ``confirm_write``.

    Needs the CO's local readback (its id and accountUuid). Without ``confirm_write`` it is a dry run
    (Edit opened, checkbox state reported, Cancel). Any environment other than dev is refused before
    anything else. Salesforce is never written.
    """
    return _run_spycloud(reference, confirm_write=confirm_write, env_name=env_name, target=False)


def run_spycloud_on(reference: str, *, confirm_write: bool = False, env_name: str = "dev") -> str:
    """Manual standalone SpyCloud ON for one onboarded CE / Case 3 CO (or verified CE renewal mirror) in Development.

    For tenants turned OFF under the pre-2026-10-08 rule. Same applicability, dry-run default and write gate as
    ``run_spycloud_off``: a Leonardo write only with ``confirm_write``; Development only; Salesforce never written.
    """
    return _run_spycloud(reference, confirm_write=confirm_write, env_name=env_name, target=True)


def _run_spycloud(reference: str, *, confirm_write: bool, env_name: str, target: bool) -> str:
    global _ACTIVE_RUN_LOG
    if env_name != "dev":
        return "spycloud_environment_not_supported"
    if not REFERENCE.fullmatch(reference):
        return "invalid_co_reference"
    ids = _readback_ids(reference)
    if ids is None:
        return "spycloud_not_onboarded"
    try:
        try:
            route, tenant_name = _validation_route(reference)
        except SurfaceSourceError as error:
            # A renewal CO onboarded as a verified Dev mirror (2026-10-06): its mirror carries Leaked Credentials
            # when the renewal covers CE (Cases 4 and 6), so the manual tool may target it too.
            mirrored = _spycloud_mirror_target(reference)
            if mirrored is None:
                return str(error)
            route, tenant_name = mirrored
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError, json.JSONDecodeError):
        return "spycloud_source_unavailable"
    if route not in SPYCLOUD_ROUTES and route not in SPYCLOUD_MIRROR_ROUTES:
        return "spycloud_route_not_applicable"
    try:
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError:
        return "playwright_runtime_unavailable"
    _ACTIVE_RUN_LOG = RunLog(reference, ("spycloud_on" if target else "spycloud_off") if confirm_write else "spycloud_dry_run", route=route)
    log = _ACTIVE_RUN_LOG
    result = "attended_ce_runner_unavailable"
    try:
        with sync_playwright() as playwright:
            try:
                with _attended_page(playwright) as page:
                    log.attach(page)
                    setter = set_spycloud_on if target else set_spycloud_off
                    result = setter(page, tenant_name, ids[0], expected_uuid=ids[1], confirm_write=confirm_write)
            except LoginTimeout:
                result = "development_login_timeout"
            except RuntimeError as error:
                result = str(error)
            except Exception as exc:  # noqa: BLE001
                log.error("runner", "unexpected", exc)
                result = "attended_ce_runner_unavailable"
        if result not in SESSION_STOP_RESULTS:
            _record_spycloud(reference, result, "standalone" if confirm_write else "dry_run")
        return result
    finally:
        log.event("finish", result)
        log.write(result)
        _ACTIVE_RUN_LOG = None


# --- Renewal EDIT mode (Cases 4-6, owner decisions 2026-10-06) -----------------------------
# Edits ONE existing tenant of a renewing customer in Leonardo DEVELOPMENT (the edit target is a "mirror" tenant
# created for the test, Q9), guarded exactly like SpyCloud OFF: the default is a DRY RUN (search the tenant, open
# its Edit form, read current values, compute and report the planned diff, Cancel); only --confirm-write applies
# it (set the changed fields, Confirm once, the app's own POST /account/{id}/edit must be 2xx for the expected id,
# then re-read the tenant row and verify BOTH the changed and the preserved fields). The runner never builds the
# request. Row-menu allow-list: Details and Edit only (never Access, Scan now, Stop scan or Delete).
#
# Owner decisions (2026-10-06, binding): Q1 expiration = the new term's DealHub Subscription End Date exactly
# (revised the same day; was the annual cap); Q2 the tenant's existing start date is NEVER changed, even when the old licence
# has expired (no start-date fallback, the start control is never written); Q3 "Onboarding Approval Status =
# Approved" means a human validated the CO, BUT every domain or subdomain the renewal ADDS (not already on the
# tenant) must pass the production duplicate validation against the Redash prod-clone snapshot (the renewal's own
# target tenant excluded; fail closed); Q9 the target is identified by the CO's local Dev readback ids + tenant
# name + domain, never by production ids; Q10 only "Surface & Credential Exposure" renewals (Cases 4-6); the
# single-product renewals (surface_renewal, ce_renewal) are refused.
#
# Number of domains (owner 2026-10-07; replaces "domains = licensed subdomains" for RENEWALS only, creates are
# unchanged): the CO's root domains (Salesforce main + alternate roots) are compared, as sets, with the tenant's root
# domains (primary domain + alternateDomains; casefolded, deduplicated). Equal sets: the tenant's current Number of
# domains is kept (no spec, no change). Any difference stops BEFORE the Edit form opens with
# renewal_domains_mismatch_manual_review (report: counts only; the CLI prints the domains on the terminal only).
# A tenant domain list that cannot be read is renewal_row_schema_unexpected. Root domains are therefore never added
# by a renewal; subdomain add-only and the Q3 production gate are unchanged.
#
# Already-renewed tenants (owner 2026-10-07, "apply only missing parts"; replaces the former stop
# renewal_expiration_would_shorten): when the tenant's current expiration is at or beyond the DealHub term end the
# expiration is NOT changed (report "expiration": "kept_already_current_or_later" + current/target dates; the
# read-after-write verifies it unchanged) and the other specs are still planned. renewal_expiration_in_past,
# start-date protection, the domains check and the Q3 gate are unchanged; no differing spec = renewal_already_current.
#
# Apply window (owner 2026-10-07, Guide G8): ENFORCED FOR PRODUCTION ONLY (renewal_apply_window_blocks). A write to
# a production environment before apply_from (term start - RENEWAL_APPLY_WINDOW_DAYS) stops BEFORE Edit with
# renewal_not_yet_applicable; Dev mirrors may be renewed early for testing; dry runs are never blocked; an unknown
# environment blocks (fail closed). Every renewal today targets Leonardo Development.
#
# UNVERIFIED LIVE (nothing below has run against Leonardo yet; each failure is a fail-closed reason code):
#   1. The Edit form shows the same label/name/data-am controls as Add Account for: the "Type", "Scanning
#      interval" and "Leaked Credentials scanning interval" selects, "Number of assets/domains/subdomains",
#      "Alternate Domains"/"SubDomains"/"Leaked Credentials scanned domains" text controls, the
#      leakedCredentialsAllowed / phishingEnabled checkboxes, and data-am AddEditTenantModal-date-expirationDate
#      (the date control may be readonly: the Material-UI picker path is used then).
#   2. The Edit form is prefilled and its values can be read with the Add helpers (cross-checked with the row).
#   3. The Leaked Credentials interval and scanned-domain controls are present / editable once the Leaked
#      Credentials checkbox is ON (they are applied after it).
#   4. Edit's unique "Confirm" button, and the app posting /api/v1/backoffice/account/{id}/edit for this form.
#   5. The row paths used for the before/after read: the probed 2026-10-02 schema (VALIDATION_*_PATHS) for the
#      planned fields; for the preserved fields userEmailDomains, accountCountryCode, operatorAccounts,
#      additionalNetworks, primaryUser.*, campaignsTimeoutInHours and the SpyCloud flag are comparisons only.
#   6. A saved edit does not rewrite the preserved fields (start date, SpyCloud, toggles) on the server side.
#   7. Licence type "Prepaid annual subscription" for every renewal case (Case 6 "per Salesforce" has no source
#      field yet) and the production tenant name = the Surface name or the "- CE Only" name (gate target match).
#
# CASE 5 (owner decisions 2026-10-07 + Guru guide G12, T1-T7; Surface is ADDED to an existing CE tenant, edited in place
# like production practice, CO-0462). Only for engine case_5_renew_ce_new_surface (Cases 4 and 6 are unchanged):
#   * expiration = DealHub term end exactly (kept when already at/after it); start never changed; licence type
#     Prepaid annual subscription; Number of assets = 10,000 (owner: keep 10,000, not 50,000); Number of subdomains =
#     licensed subdomains (Surface Go/Prime baseline + same-term add-ons); Number of domains = licensed subdomains.
#   * Domains check (replaces the Cases 4/6 equal-sets rule for Case 5): the CE tenant carries the primary domain and
#     Surface adds alternates. Every tenant root domain (primary + alternateDomains) must be in Salesforce's root
#     domains, else renewal_domains_mismatch_manual_review (fail closed). Roots Salesforce has and the tenant lacks are
#     ADDED to Alternate Domains (add-only) and go through the Q3 production duplicate gate like subdomains.
#   * Scanning interval from the tier (Prime weekly, Go monthly). Scan now is never set and never required: a schedule
#     removes the control on create (Case 1); if the Edit form shows it, it is left untouched.
#   * Create-time Surface profile APPLIED and VERIFIED (Cases 4/6 stay report-only profile_drift): Maximum scan
#     duration 90 h; SURFACE_ADVANCED_TOGGLES (Recon ON, brute force ON, Nuclei ON, automated discovery / dorking / AI /
#     static IP / authenticated testing / multiple attack stacks OFF); Notifications, Multiple users, API ON; Phishing
#     OFF; Provisioning ON; Subdomains (subDomainsNumberAllowed) ON. Every control missing from the form fails closed
#     with renewal_field_unavailable; the read-after-write compares every profile control, not only the changed ones.
#   * Leaked Credentials kept per entitlement (ON, Weekly, scanned domains = the CE email domain); SpyCloud is left ON
#     (owner 2026-10-08; the orchestrator has no SpyCloud step); the Operator Account is a reminder only (dashboard), never automatic.
# UNVERIFIED LIVE for Case 5 (Edit form, nothing has run against Leonardo): (a) the "Advanced options" expander and the
#   nine advanced toggles + "Maximum scan Duration (hours)" exist in Edit with the Add Account names/labels;
#   (b) Notifications / Multiple users / API access / Provisioning / subDomainsNumberAllowed checkboxes exist in Edit;
#   (c) the search row reports campaignsTimeoutInHours (CO-0649's row had null) and the advanced toggle paths and
#   accountLicense.subDomainsNumberAllowed (path is a guess); a control whose row value is None is form-verified only
#   (read in the form, set if needed, re-read before Confirm); (d) the Number of domains control is editable in Edit.
RENEWAL_ENGINES = frozenset({"case_4_renew_surface_new_ce", "case_5_renew_ce_new_surface", "case_6_renew_both"})
RENEWAL_SCAN_DURATION_PATH = "campaignsTimeoutInHours"
RENEWAL_SUBDOMAINS_ALLOWED_PATH = "accountLicense.subDomainsNumberAllowed"  # UNVERIFIED LIVE path
RENEWAL_ADVANCED_KEYS = frozenset(ADVANCED_TOGGLES_OFF)
RENEWAL_LICENSE_TYPE = "Prepaid annual subscription"
RENEWAL_LC_INTERVAL = "Weekly"
RENEWAL_EDIT_SELECTOR = SPYCLOUD_EDIT_SELECTOR  # the only row-menu item the renewal edit clicks
RENEWAL_NEVER_SET = frozenset({"license_start"})  # Q2: the start date control is never written
# Row paths that must be identical before and after the save (besides the toggles not in the plan).
RENEWAL_PRESERVE_PATHS = (
    "accountName", "accountDomain", "accountType", "accountCountryCode", "enabled", "isDeleted",
    "accountLicense.enabled", "accountLicense.startDate", "accountLicense.domainsNumber", "userEmailDomains", "additionalNetworks",
    "operatorAccounts", "primaryUser.email", "primaryUser.firstName", "primaryUser.lastName",
    "primaryUser.isMfaRequired", "campaignsTimeoutInHours", "leakedCredentialsSettings.spyCloudSettings.enabled",
)
RENEWAL_AFTER_CONFIRM_RESULTS = frozenset({
    "renewal_save_no_signal", "renewal_save_id_mismatch", "renewal_save_failed", "renewal_saved_unverified",
    "renewal_readback_changed_mismatch", "renewal_readback_preserved_mismatch", "leonardo_session_expired"})


@dataclass(frozen=True, slots=True)
class FieldSpec:
    """One field of an edit plan (review item 19): what to set, where to read it back.

    kind: date | select | number | list | checkbox; key: the form control (label, checkbox name, or date key);
    path: the tenant search-row path used for the before/after read; target: a date, str, int, bool, or (list) the
    full desired item tuple; requires: key of a checkbox spec that must be applied first.
    """

    kind: str
    key: str
    path: str
    target: Any
    requires: str | None = None
    # Case 5 create-time Surface profile control (owner 2026-10-07). When the tenant search row does not report its
    # path (value None) the control is "form-verified": read and, if needed, set in the Edit form, re-read before
    # Confirm, and compared with the row only when the row reports it.
    profile: bool = False


@dataclass(frozen=True)
class RenewalSource:
    """One renewal CO's source values (in memory only). Production ids are expected on a renewal and unused."""

    reference: str
    source_revision: str
    engine: str
    label: str
    account_name: str
    tenant_name: str  # the Surface name
    ce_tenant_name: str  # the "- CE Only" name (a production CE tenant may carry it)
    main_domain: str
    alternate_domains: tuple[str, ...]
    subdomains: tuple[str, ...]
    ce_email_domain: str
    surface_term: dict[str, Any]
    ce_term: dict[str, Any]
    # Review item 20: informational only. On a renewal the PRODUCTION ids are present by definition, so the create
    # route's "salesforce_id_already_present" gate does not apply; the Dev target comes from the local readback.
    production_ids_present: bool = False

    @property
    def licensed_subdomains(self) -> int:
        return int(self.surface_term["subdomains"])


def renewal_fill_source(reference: str, run_day: date | None = None) -> RenewalSource:
    """Fresh, fixed-field renewal source read (one CO row, one DealHub read); fails closed with a SurfaceSourceError code.

    Codes: renewal_route_mismatch (not a renewal CO), renewal_route_not_supported (single-product renewal, Q10),
    renewal_not_approved (Q3), renewal_ce_email_domain_invalid, renewal_blocked_<blocker> (build_renewal_plan),
    surface_* domain codes, surface_domains_exceed_license, renewal_source_unavailable.
    """
    if not REFERENCE.fullmatch(reference):
        raise RuntimeError("invalid_co_reference")
    try:
        rows = _sf_records(
            "SELECT Name, LastModifiedDate, Account__c, Account_Name__c, Account_Country__c, "
            "Main_Domain__c, Alternate_Domains__c, Email_Domains__c, Onboarding_Product__c, Onboarding_Type__c, "
            "Surface_Account_ID__c, Account_UUID__c, Onboarding_Approval_Status__c "
            "FROM Customer_Onboarding__c WHERE Name = '" + reference + "' LIMIT 2")
        if len(rows) != 1 or not isinstance(rows[0], dict) or rows[0].get("Name") != reference:
            raise ValueError()
        row = rows[0]
        pair = (row.get("Onboarding_Product__c"), row.get("Onboarding_Type__c"))
        case = renewal_case(*pair)
        if case is None:
            raise SurfaceSourceError("renewal_route_mismatch")
        if case[0] not in RENEWAL_ENGINES:
            raise SurfaceSourceError("renewal_route_not_supported")
        if row.get("Onboarding_Approval_Status__c") != APPROVED_STATUS:
            raise SurfaceSourceError("renewal_not_approved")
        revision, account_id, account_name = row.get("LastModifiedDate"), row.get("Account__c"), row.get("Account_Name__c")
        if not isinstance(revision, str) or not revision:
            raise ValueError()
        if not isinstance(account_id, str) or not re.fullmatch(r"[A-Za-z0-9]{15,18}", account_id):
            raise ValueError()
        if not isinstance(account_name, str) or not " ".join(account_name.split()):
            raise ValueError()
        main, roots, subdomains = classify_surface_domains(row.get("Main_Domain__c"), row.get("Alternate_Domains__c"))
        ce_domain = one_email_domain(row.get("Email_Domains__c"))
        if ce_domain is None:
            raise SurfaceSourceError("renewal_ce_email_domain_invalid")
        subscription_rows = _sf_records(
            "SELECT Product_Full_Name__c, DealHub_Status__c, DealHub_Subscription_Start_Date__c, "
            "DealHub_Subscription_End_Date__c FROM DealHub_Subscription__c "
            "WHERE DealHub_Account__c = '" + account_id + "' LIMIT 100")
        plan = build_renewal_plan(*pair, subscription_rows, run_day)
        if plan is None:
            raise SurfaceSourceError("renewal_route_mismatch")
        if plan["blockers"]:
            raise SurfaceSourceError("renewal_blocked_" + str(plan["blockers"][0]))
        surface_term, ce_term = plan["surface_term"], plan["ce_term"]
        if not surface_term or not ce_term:
            raise SurfaceSourceError("renewal_blocked_term_missing")
        if 1 + len(roots) > int(surface_term["subdomains"]):
            raise SurfaceSourceError("surface_domains_exceed_license")
        names, ce_names = surface_names(account_name), ce_only_names(account_name)
        present = any((row.get(field) or "").strip() for field in ("Surface_Account_ID__c", "Account_UUID__c"))
        return RenewalSource(reference, revision, case[0], case[1], " ".join(account_name.split()), names.tenant_name,
                             ce_names.tenant_name, main, roots, subdomains, ce_domain, surface_term, ce_term,
                             production_ids_present=present)
    except SurfaceSourceError:
        raise
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise SurfaceSourceError("renewal_source_unavailable") from exc


def renewal_source_apply_from(source: RenewalSource) -> date | None:
    """The latest ``apply_from`` of the new terms (G8), or None when unreadable (blocks outside dev)."""
    found: list[date] = []
    for term in (getattr(source, "surface_term", None), getattr(source, "ce_term", None)):
        if not term:
            continue
        try:
            found.append(date.fromisoformat(str(term["apply_from"])))
        except (KeyError, ValueError):
            return None
    return max(found) if found else None


def renewal_expiration(source: RenewalSource) -> date:
    """Q1 (owner, 2026-10-06, revised): the new term's DealHub Subscription End Date exactly (full multi-year term).

    The tenant start is never used.
    """
    return date.fromisoformat(source.surface_term["end"])


def _norm_list(value: Any) -> list[str]:
    return [_norm_text(item) for item in value] if isinstance(value, list) else []


def _row_domains(row: dict[str, Any]) -> set[str]:
    """Every domain already on the tenant (primary, alternate, sub, Leaked Credentials)."""
    found = {_norm_text(row.get("accountDomain"))}
    for key in ("alternateDomains", "subDomains", "leakedCredentialsScannedDomains"):
        found.update(_norm_list(row.get(key)))
    return {domain for domain in found if domain}


def renewal_domains_check(source: RenewalSource, row: dict[str, Any]) -> dict[str, Any]:
    """Owner 2026-10-07: compare the CO's root domains with the tenant's root domains as casefolded sets.

    Pure. Returns {"result": "match", "count": K} | {"result": "mismatch", "only_in_salesforce": [...],
    "only_on_tenant": [...]} (sorted; the lists hold domain VALUES and must never reach a report, log or store) |
    {"result": "unreadable"} when the tenant's primary domain or alternateDomains is not readable.
    """
    primary, alternates = row.get("accountDomain"), row.get("alternateDomains")
    if not (isinstance(primary, str) and _norm_text(primary)) or not isinstance(alternates, list):
        return {"result": "unreadable"}
    if not all(isinstance(item, str) for item in alternates):
        return {"result": "unreadable"}
    wanted = {domain for domain in map(_norm_text, (source.main_domain, *source.alternate_domains)) if domain}
    have = {domain for domain in map(_norm_text, (primary, *alternates)) if domain}
    if source.engine == RENEWAL_CASE5_ENGINE:
        # Case 5 (owner 2026-10-07): Surface adds roots to the CE tenant. Tenant roots must all be in Salesforce;
        # Salesforce's extra roots are added (add-only, Q3 gate).
        if have <= wanted:
            return {"result": "match", "count": len(wanted), "added_roots": len(wanted - have)}
        return {"result": "mismatch", "only_in_salesforce": sorted(wanted - have), "only_on_tenant": sorted(have - wanted)}
    if wanted == have:
        return {"result": "match", "count": len(wanted)}
    return {"result": "mismatch", "only_in_salesforce": sorted(wanted - have), "only_on_tenant": sorted(have - wanted)}


def case5_profile_specs() -> list[FieldSpec]:
    """The create-time Surface profile as edit specs (Case 5 only; phishingEnabled OFF is already a base spec)."""
    wanted = {**SURFACE_ADVANCED_TOGGLES, "notificationsAllowed": True, "multipleUsersAllowed": True,
              "apiAccessAllowed": True, "provisioningEnabled": True}
    specs = [FieldSpec("checkbox", key, VALIDATION_TOGGLE_PATHS[key], want, profile=True) for key, want in wanted.items()]
    specs.append(FieldSpec("checkbox", "subDomainsNumberAllowed", RENEWAL_SUBDOMAINS_ALLOWED_PATH, True, profile=True))
    specs.append(FieldSpec("adv_number", SURFACE_MAX_SCAN_DURATION_LABEL, RENEWAL_SCAN_DURATION_PATH,
                           int(SURFACE_MAX_SCAN_DURATION_HOURS), profile=True))
    return specs


def _form_only(spec: FieldSpec, row: dict[str, Any]) -> bool:
    """A profile control the search row does not report: verified through the Edit form only."""
    return spec.profile and _row_value(row, spec.path) is None


def build_renewal_specs(source: RenewalSource, row: dict[str, Any]) -> tuple[list[FieldSpec], set[str], list[str]]:
    """(specs, domains the renewal ADDS to the tenant, errors) from the source and the tenant's current row.

    Pure. Never plans the start date or Number of domains (see ``renewal_domains_check``). Domain lists are add-only: the target is the tenant's current items plus the
    CO's items that are missing (nothing is ever removed). A list or toggle the row does not report in the expected
    shape is an error (renewal_row_schema_unexpected) rather than a guess.
    """
    term = source.surface_term
    specs = [
        FieldSpec("date", "license_end", "accountLicense.expirationDate", renewal_expiration(source)),
        FieldSpec("select", "Type", VALIDATION_SELECT_PATHS["Type"], RENEWAL_LICENSE_TYPE),
        FieldSpec("select", "Scanning interval", VALIDATION_SELECT_PATHS["Scanning interval"],
                  str(term["scanning_interval"])),
        FieldSpec("number", "Number of assets", VALIDATION_NUMBER_PATHS["Number of assets"], int(term["assets"])),
        FieldSpec("number", "Number of subdomains", VALIDATION_NUMBER_PATHS["Number of subdomains"],
                  int(term["subdomains"])),
        FieldSpec("checkbox", "leakedCredentialsAllowed", VALIDATION_TOGGLE_PATHS["leakedCredentialsAllowed"], True),
        FieldSpec("checkbox", "phishingEnabled", VALIDATION_TOGGLE_PATHS["phishingEnabled"], False),
        FieldSpec("select", "Leaked Credentials scanning interval",
                  VALIDATION_SELECT_PATHS["Leaked Credentials scanning interval"], RENEWAL_LC_INTERVAL,
                  requires="leakedCredentialsAllowed"),
    ]
    if source.engine == RENEWAL_CASE5_ENGINE:
        specs.insert(5, FieldSpec("number", "Number of domains", VALIDATION_NUMBER_PATHS["Number of domains"],
                                  int(term["subdomains"])))
        specs.extend(case5_profile_specs())
    errors: list[str] = []
    for spec in specs:
        if spec.kind == "checkbox" and not isinstance(_row_value(row, spec.path), bool) \
                and not (spec.profile and _row_value(row, spec.path) is None):
            errors.append("renewal_row_schema_unexpected")
    wanted = (
        (ALTERNATE_DOMAINS_LABEL, "alternateDomains", source.alternate_domains, None),
        (SUBDOMAINS_LABEL, "subDomains", source.subdomains, None),
        (LC_SCANNED_DOMAINS_LABEL, "leakedCredentialsScannedDomains", (source.ce_email_domain,),
         "leakedCredentialsAllowed"),
    )
    existing_all = _row_domains(row)
    added: set[str] = set()
    for label, path, items, requires in wanted:
        current = row.get(path)
        have = _norm_list(current)
        missing = [_norm_text(item) for item in items if _norm_text(item) not in have]
        if not missing:
            continue
        if not isinstance(current, list):
            errors.append("renewal_row_schema_unexpected")
            continue
        added.update(domain for domain in missing if domain not in existing_all)
        specs.append(FieldSpec("list", label, path, tuple([str(item) for item in current] + missing), requires))
    return specs, added, errors


def _spec_equal(spec: FieldSpec, value: Any) -> bool:
    if spec.kind == "date":
        return spec.target.isoformat() in _epoch_dates(value)
    if spec.kind == "select":
        return _norm_enum(spec.target) == _norm_enum(value)
    if spec.kind in ("number", "adv_number"):
        return isinstance(value, int) and not isinstance(value, bool) and value == spec.target
    if spec.kind == "checkbox":
        return value is spec.target
    if spec.kind == "list":
        return isinstance(value, list) and {_norm_text(item) for item in value} == {_norm_text(i) for i in spec.target}
    return False


def _spec_display(spec: FieldSpec, value: Any) -> Any:
    """A report-safe rendering: dates, enums, counts and flags only; domain lists as item counts."""
    if spec.kind == "date":
        if isinstance(value, date):
            return value.isoformat()
        found = sorted(_epoch_dates(value))
        return found[0] if found else None
    if spec.kind == "list":
        return f"{len(value)} item(s)" if isinstance(value, (list, tuple)) else None
    return value if isinstance(value, (bool, int, str)) or value is None else "unreadable"


def plan_renewal_changes(row: dict[str, Any], specs: list[FieldSpec], today: date) -> tuple[list[dict[str, Any]], str | None]:
    """The planned diff: only specs whose current row value differs. (changes, error code).

    Owner 2026-10-07 ("apply only missing parts"): a tenant whose expiration is already at or beyond the target
    keeps it (no license_end change, see ``renewal_kept_expiration``) and the other specs are still planned.
    """
    changes: list[dict[str, Any]] = []
    for spec in specs:
        if spec.key in RENEWAL_NEVER_SET:
            return [], "renewal_start_date_protected"
        value = _row_value(row, spec.path)
        if _form_only(spec, row):
            continue  # not reported by the row: read and set through the Edit form (renew_tenant)
        if spec.kind == "date":
            if spec.target <= today:
                return [], "renewal_expiration_in_past"
            if _current_expiration(value, spec.target) is not None:
                continue
        if _spec_equal(spec, value):
            continue
        changes.append({"spec": spec, "current": value})
    # Checkboxes first (the Leaked Credentials controls depend on theirs), then the rest in plan order.
    changes.sort(key=lambda change: change["spec"].kind != "checkbox")
    return changes, None


def _current_expiration(value: Any, target: date) -> date | None:
    """The tenant's current expiration when it is already at or beyond ``target``, else None (also when unreadable)."""
    current = sorted(_epoch_dates(value))
    if current and date.fromisoformat(current[0]) >= target:
        return date.fromisoformat(current[0])
    return None


def renewal_kept_expiration(row: dict[str, Any], specs: list[FieldSpec]) -> FieldSpec | None:
    """The license_end spec whose change is skipped because the tenant is already at/after the target, else None."""
    for spec in specs:
        if (spec.kind == "date" and spec.key == "license_end"
                and _current_expiration(_row_value(row, spec.path), spec.target) is not None):
            return spec
    return None


def _stable(value: Any) -> str:
    if isinstance(value, list) and all(item is None or isinstance(item, (str, int, bool)) for item in value):
        value = sorted(value, key=str)
    return json.dumps(value, sort_keys=True, default=str)


def renewal_preserve_snapshot(row: dict[str, Any], specs: list[FieldSpec]) -> dict[str, str]:
    """Stable fingerprints of every row path the edit must NOT change (never logged: paths only).

    A kept expiration (already at/after the target) is preserved too: the read-after-write must see it unchanged.
    """
    kept = renewal_kept_expiration(row, specs)
    changing = {spec.path for spec in specs if spec is not kept}
    paths = list(RENEWAL_PRESERVE_PATHS)
    if kept is not None:
        paths.append(kept.path)
    paths += [path for path in VALIDATION_TOGGLE_PATHS.values() if path not in paths]
    paths += [path for path in ("alternateDomains", "subDomains", "leakedCredentialsScannedDomains") if path not in paths]
    return {path: _stable(_row_value(row, path)) for path in paths if path not in changing}


def verify_renewal_row(after: dict[str, Any], changes: list[dict[str, Any]],
                       preserved_before: dict[str, str], profile: Any = (),
                       form_verified: frozenset[str] = frozenset()) -> tuple[list[str], list[str]]:
    """(changed fields that did not take, preserved paths that moved) after the save; both empty = verified.

    ``profile`` (Case 5): every profile spec is compared with the re-read row, changed or not. A control the row
    does not report (None) passes only when its key is in ``form_verified`` (read back in the form before Confirm).
    """
    def took(spec: FieldSpec) -> bool:
        value = _row_value(after, spec.path)
        if value is None and spec.profile and spec.key in form_verified:
            return True
        return _spec_equal(spec, value)

    changed_bad = [change["spec"].key for change in changes if not took(change["spec"])]
    changed_bad += [spec.key for spec in profile if spec.key not in changed_bad and not took(spec)]
    preserved_bad = [path for path, before in preserved_before.items() if _stable(_row_value(after, path)) != before]
    return changed_bad, preserved_bad


def renewal_profile_drift(row: dict[str, Any]) -> list[str]:
    """Report-only (never applied): Surface-profile toggles whose value differs from the Guru profile (R5)."""
    expected = {**SURFACE_ADVANCED_TOGGLES, "notificationsAllowed": True, "multipleUsersAllowed": True,
                "apiAccessAllowed": True, "provisioningEnabled": True}
    return sorted(key for key, want in expected.items()
                  if VALIDATION_TOGGLE_PATHS.get(key) and _row_value(row, VALIDATION_TOGGLE_PATHS[key]) is not want)


def _renewal_row(page: Any, tenant_name: str, expected_domain: str, expected_id: str,
                 expected_uuid: str | None) -> tuple[str, dict[str, Any]]:
    """Search the tenant; ("ok", row) only for exactly one row whose id, uuid, name and primary domain all match."""
    found, row = _search_one_row(page, tenant_name, expected_id, expected_uuid)
    if found != "ok" or row is None:
        return {"unavailable": "renewal_readback_unavailable", "not_found": "renewal_tenant_not_found",
                "ambiguous": "renewal_row_ambiguous"}.get(found, "renewal_tenant_not_found"), {}
    if _norm_text(row.get("accountName")) != _norm_text(tenant_name):
        return "renewal_name_mismatch", {}
    if _norm_text(row.get("accountDomain")) != _norm_text(expected_domain):
        return "renewal_domain_mismatch", {}
    if row.get("isDeleted") is True:
        return "renewal_tenant_deleted", {}
    return "ok", row


def _renewal_gate(source: RenewalSource, new_domains: Any) -> dict[str, Any]:
    """Q3: production duplicate validation of the domains the renewal adds (prod-clone snapshot; fail closed)."""
    from integration.onboarding import leonardo_inventory as inventory

    domains = list(new_domains)
    gate = inventory.renewal_domain_gate(clone_root(), (source.tenant_name, source.ce_tenant_name),
                                         source.main_domain, domains, now=datetime.now(timezone.utc))
    _log().event("renewal_gate", gate["result"],
                 detail=f"blocks={gate['blocks']} new={len(domains)} matches={len(gate['matches'])}")
    return gate


def _expand_renewal_advanced(page: Any, toggle_keys: list[str]) -> bool:
    """Open the Edit form's "Advanced options" section when the controls are not visible yet (idempotent).

    UNVERIFIED LIVE (Edit form). Tries each expander once, never collapses an open section; True when the first
    needed advanced toggle (or, with none, Maximum scan duration) is found afterwards.
    """
    def present() -> bool:
        if toggle_keys:
            return all(_locate_checkbox(page, key) is not None for key in toggle_keys)
        return _locate_advanced_text(page, SURFACE_MAX_SCAN_DURATION_LABEL) is not None

    try:
        if present():
            return True
        expanders = page.get_by_text(ADVANCED_OPTIONS_TEXT, exact=True)
        for index in range(expanders.count()):
            expanders.nth(index).click(timeout=FIELD_TIMEOUT_MS)
            for _poll in range(ADVANCED_EXPAND_POLLS):
                if present():
                    return True
                page.wait_for_timeout(100)
    except Exception as exc:  # noqa: BLE001
        _log().error("renewal", "advanced_options", exc)
        return False
    _log().event("renewal", "advanced_controls_missing")
    return False


def _cancel_edit_form(page: Any) -> bool:
    """Close the Edit form without saving (shared with SpyCloud OFF)."""
    return _spycloud_cancel(page)


def _form_current(page: Any, spec: FieldSpec) -> Any:
    """The Edit form's own current value for one spec (None = unreadable). Used to cross-check the row."""
    try:
        if spec.kind == "select":
            control = _locate_select(page, spec.key)
            return _selected_option_text(control.first) if control is not None else None
        if spec.kind == "number":
            text = _text_control_value(page, spec.key)
            return int(text.strip()) if text is not None and text.strip().isdigit() else None
        if spec.kind == "date":
            return _license_date_value(page, spec.key)
        if spec.kind == "adv_number":
            text = _advanced_text_value(page, spec.key)
            return int(text.strip()) if text is not None and text.strip().isdigit() else None
        if spec.kind == "list":
            text = _text_control_value(page, spec.key)
            return None if text is None else [item for item in (part.strip() for part in text.split(",")) if item]
        if spec.kind == "checkbox":
            control = _locate_checkbox(page, spec.key)
            return control.first.is_checked() if control is not None else None
    except Exception as exc:  # noqa: BLE001
        _log().error("renewal", f"form_read:{spec.key}", exc)
    return None


def _form_matches_row(spec: FieldSpec, form: Any, row_value: Any) -> bool:
    if spec.kind == "date":
        return isinstance(form, date) and form.isoformat() in _epoch_dates(row_value)
    if spec.kind == "select":
        return _norm_enum(form) == _norm_enum(row_value)
    if spec.kind == "list":
        return isinstance(row_value, list) and {_norm_text(i) for i in form} == {_norm_text(i) for i in row_value}
    return form == row_value


def _apply_spec(page: Any, spec: FieldSpec) -> str | None:
    """Set one planned field (each helper re-reads the control); a reason code on failure."""
    if spec.key in RENEWAL_NEVER_SET:
        return "renewal_start_date_protected"
    failure: str | None
    if spec.kind == "date":
        ok = _fill_license_date(page, spec.key, spec.target) and _license_date_value(page, spec.key) == spec.target
        failure = None if ok else "fill_value_mismatch"
    elif spec.kind == "select":
        failure = _fill_select(page, spec.key, str(spec.target))
    elif spec.kind == "number":
        failure, _control = _fill_text_control(page, spec.key, str(spec.target), "renewal_text")
    elif spec.kind == "adv_number":
        failure = _fill_advanced_texts(page, {spec.key: str(spec.target)})
        failure = "renewal_field_unavailable" if failure == "max_scan_duration_schema_unavailable" else failure
    elif spec.kind == "list":
        failure, _control = _fill_text_control(page, spec.key, ", ".join(spec.target), "renewal_text")
    elif spec.kind == "checkbox":
        failure = None if _set_checkbox(page, spec.key, bool(spec.target)) else "fill_form_schema_unavailable"
    else:
        failure = "fill_form_schema_unavailable"
    if failure is None:
        return None
    return "renewal_value_mismatch" if failure == "fill_value_mismatch" else "renewal_field_unavailable"


def renew_tenant(page: Any, source: RenewalSource, tenant_name: str, expected_id: str, *, expected_uuid: str | None = None,
                 gate: Any = None, confirm_write: bool = False, today: date | None = None,
                 env_name: str = "dev") -> tuple[str, dict[str, Any]]:
    """Plan (and, only with confirm_write, apply) a renewal edit on one Leonardo Development tenant.

    Returns (result, report). Outcomes: renewal_dry_run_planned (Edit opened, diff computed, cancelled),
    renewal_already_current (nothing to change, Edit never opened), renewal_edit_verified (saved; the re-read row
    shows every changed field AND every preserved field). Reason codes: renewal_environment_not_supported,
    renewal_readback_unavailable, renewal_tenant_not_found, renewal_row_ambiguous, renewal_name_mismatch,
    renewal_domain_mismatch, renewal_tenant_deleted, renewal_row_schema_unexpected, renewal_expiration_in_past,
    renewal_not_yet_applicable (owner 2026-10-07: the G8 apply window is enforced for PRODUCTION only; a write
    before ``apply_from`` stops before Edit and the report carries apply_from; Dev mirrors and dry runs are never
    blocked), renewal_start_date_protected, renewal_domains_mismatch_manual_review (owner
    2026-10-07: the CO's root domains differ from the tenant's; stops before Edit, counts in the report and the
    domains under "manual_review" for the terminal only), the domain-gate codes
    (renewal_new_domain_in_production, renewal_target_not_in_production_clone,
    renewal_target_ambiguous_in_production_clone, production_clone_unavailable, production_clone_incomplete),
    renewal_edit_unavailable, renewal_form_unreadable, renewal_form_mismatch, renewal_field_unavailable,
    renewal_value_mismatch, renewal_start_date_changed, renewal_confirm_unavailable, renewal_confirm_disabled,
    renewal_cancel_unavailable, and after Confirm: renewal_save_no_signal, renewal_save_id_mismatch,
    renewal_save_failed, renewal_saved_unverified, renewal_readback_changed_mismatch,
    renewal_readback_preserved_mismatch. A 401/403 raises LeonardoSessionExpired. The form is cancelled (or Escape
    pressed) wherever nothing was saved. The report carries dates, enums, counts and flags only (no domain values).
    Owner 2026-10-07 ("apply only missing parts"): when the tenant's expiration is already at or beyond the
    DealHub term end it is NOT changed (report "expiration": "kept_already_current_or_later" with the dates; the
    read-after-write checks it is unchanged) and the other fields are still planned; the former stop
    ``renewal_expiration_would_shorten`` is no longer produced.
    """
    report: dict[str, Any] = {"engine": source.engine, "mode": "write" if confirm_write else "dry_run",
                              "start_date": "never_changed", "changes": [], "added_domains": 0,
                              "profile_drift": [], "gate": None, "domains_check": None}
    if _url_origin(page.url) != DEVELOPMENT_ORIGIN or not re.fullmatch(SURFACE_ACCOUNT_ID_PATTERN, expected_id or ""):
        return "renewal_environment_not_supported", report
    code, row = _renewal_row(page, tenant_name, source.main_domain, expected_id, expected_uuid)
    if code != "ok":
        return code, report
    check = renewal_domains_check(source, row)
    if check["result"] == "unreadable":
        return "renewal_row_schema_unexpected", report
    if check["result"] == "mismatch":
        report["domains_check"] = {"result": "mismatch", "only_in_salesforce": len(check["only_in_salesforce"]),
                                   "only_on_tenant": len(check["only_on_tenant"])}
        # Terminal only: the CLI pops this before the outcome file and the plan are written (values, not counts).
        report["manual_review"] = {"only_in_salesforce": check["only_in_salesforce"],
                                   "only_on_tenant": check["only_on_tenant"]}
        return "renewal_domains_mismatch_manual_review", report
    report["domains_check"] = {"result": "match", "count": check["count"]}
    if "added_roots" in check:
        report["domains_check"]["added_roots"] = check["added_roots"]
    specs, added, errors = build_renewal_specs(source, row)
    if errors:
        return errors[0], report
    day = today or _run_day()
    changes, error = plan_renewal_changes(row, specs, day)
    if error:
        return error, report
    kept = renewal_kept_expiration(row, specs)
    if kept is not None:
        report["expiration"] = "kept_already_current_or_later"
        report["expiration_current"] = _spec_display(kept, _row_value(row, kept.path))
        report["expiration_target"] = kept.target.isoformat()
    report["changes"] = [{"field": c["spec"].key, "kind": c["spec"].kind, "current": _spec_display(c["spec"], c["current"]),
                          "target": _spec_display(c["spec"], c["spec"].target)} for c in changes]
    report["added_domains"] = len(added)
    profile_specs = [spec for spec in specs if spec.profile]
    form_only = [spec for spec in profile_specs if _form_only(spec, row)]
    if profile_specs:  # Case 5: the create-time profile is applied (and verified), not reported
        report["surface_added"] = True
        report["profile"] = {"controls": len(profile_specs),
                             "to_change": sum(1 for c in changes if c["spec"].profile),
                             "form_verified_only": len(form_only)}
    else:
        report["profile_drift"] = renewal_profile_drift(row)
    if not changes and not form_only:
        return "renewal_already_current", report
    apply_from = renewal_source_apply_from(source)
    report["apply_from"] = apply_from.isoformat() if apply_from else None
    if confirm_write and renewal_apply_window_blocks(env_name, apply_from, day):
        return "renewal_not_yet_applicable", report  # before the gate and before Edit is opened
    found_gate = (gate or (lambda domains: _renewal_gate(source, domains)))(sorted(added))
    report["gate"] = found_gate["result"]
    if found_gate["blocks"]:
        return found_gate["result"], report
    preserved_before = renewal_preserve_snapshot(row, specs)
    try:
        _open_row_action(page, tenant_name, RENEWAL_EDIT_SELECTOR)
    except Exception as exc:  # noqa: BLE001
        _log().error("renewal", "edit_open", exc)
        _cancel_edit_form(page)
        return "renewal_edit_unavailable", report

    def stop(reason: str) -> tuple[str, dict[str, Any]]:
        """Nothing was saved: close the form and report the reason (a form that stays open is reported)."""
        closed = _cancel_edit_form(page)
        if closed or reason not in ("renewal_dry_run_planned", "renewal_already_current"):
            return reason, report
        return "renewal_cancel_unavailable", report

    # Case 5: the advanced toggles and Maximum scan duration live under "Advanced options" (expanded only when a
    # planned or form-checked control needs it; idempotent). Missing controls fail closed.
    wanted_specs = [c["spec"] for c in changes] + form_only
    if any(spec.key in RENEWAL_ADVANCED_KEYS or spec.kind == "adv_number" for spec in wanted_specs):
        if not _expand_renewal_advanced(page, [s.key for s in wanted_specs if s.key in RENEWAL_ADVANCED_KEYS]):
            return stop("renewal_field_unavailable")

    # Cross-check the form's own prefilled values against the row (not the Leaked Credentials controls, which may
    # exist only while that checkbox is ON): a different reading means the form is not what the row says.
    for change in changes:
        if change["spec"].requires is not None or change["spec"].key == "leakedCredentialsAllowed":
            continue
        form = _form_current(page, change["spec"])
        if form is None:
            return stop("renewal_field_unavailable" if change["spec"].profile else "renewal_form_unreadable")
        if not _form_matches_row(change["spec"], form, change["current"]):
            _log().event("renewal", "form_row_mismatch", change["spec"].key)
            return stop("renewal_form_mismatch")
    # Profile controls the row does not report: the form is the only reading. Present, else fail closed.
    for spec in form_only:
        form = _form_current(page, spec)
        if form is None:
            return stop("renewal_field_unavailable")
        if not _spec_equal(spec, form):
            changes.append({"spec": spec, "current": form})
            report["changes"].append({"field": spec.key, "kind": spec.kind, "current": _spec_display(spec, form),
                                      "target": _spec_display(spec, spec.target)})
    if form_only:
        changes.sort(key=lambda change: change["spec"].kind != "checkbox")
        report["profile"]["to_change"] = sum(1 for c in changes if c["spec"].profile)
    if not changes:
        return stop("renewal_already_current")
    start_before = _license_date_value(page, "license_start")
    if not confirm_write:
        return stop("renewal_dry_run_planned")
    for change in changes:
        failure = _apply_spec(page, change["spec"])
        if failure:
            _log().event("renewal", failure, change["spec"].key)
            return stop(failure)
    if start_before is not None and _license_date_value(page, "license_start") != start_before:
        return stop("renewal_start_date_changed")
    for spec in form_only:  # re-read the form-only controls: the form must hold the target before Confirm
        if not _spec_equal(spec, _form_current(page, spec)):
            _log().event("renewal", "form_only_not_kept", spec.key)
            return stop("renewal_value_mismatch")
    confirm = page.get_by_role("button", name="Confirm", exact=True)
    try:
        if confirm.count() != 1:
            return stop("renewal_confirm_unavailable")
    except Exception as exc:  # noqa: BLE001
        _log().error("renewal", "confirm_locate", exc)
        return stop("renewal_confirm_unavailable")
    # Q2: no start-date fallback in edit mode (the Add form's retry with an earlier start must never run here).
    if not _ensure_confirm_enabled(page, confirm, {}, allow_start_fallback=False):
        return stop("renewal_confirm_disabled")
    try:
        with page.expect_response(_is_spycloud_edit_response, timeout=SPYCLOUD_EDIT_TIMEOUT_MS) as info:
            confirm.first.click(timeout=FIELD_TIMEOUT_MS)
        response = info.value
    except Exception as exc:  # noqa: BLE001
        # Uncertain: the click may or may not have saved. Never re-click; a dry run shows the state.
        _log().error("renewal", "save_response", exc)
        _cancel_edit_form(page)
        return "renewal_save_no_signal", report
    match = SPYCLOUD_EDIT_PATH.fullmatch(_url_path(response.url))
    if match is None or match.group(1) != expected_id:
        _log().event("renewal", "wrong_tenant_edit_observed")
        _cancel_edit_form(page)
        return "renewal_save_id_mismatch", report
    if response.status in (401, 403):
        _log().event("renewal", str(response.status), detail="leonardo session expired")
        raise LeonardoSessionExpired()
    if not 200 <= response.status < 300:
        _log().event("renewal", "save_status", detail=str(response.status))
        _cancel_edit_form(page)
        return "renewal_save_failed", report
    # Read-after-write: a 2xx save with a failed re-read is "saved, unverified" (one retry), never "nothing written".
    code, after = _renewal_row(page, tenant_name, source.main_domain, expected_id, expected_uuid)
    if code != "ok":
        code, after = _renewal_row(page, tenant_name, source.main_domain, expected_id, expected_uuid)
    if code != "ok":
        _log().event("renewal", "saved_readback", detail=code)
        return "renewal_saved_unverified", report
    changed_bad, preserved_bad = verify_renewal_row(after, changes, preserved_before, profile_specs,
                                                    frozenset(spec.key for spec in form_only))
    report["readback"] = {"changed_ok": len(changes) - len(changed_bad), "changed_bad": changed_bad,
                          "preserved_ok": len(preserved_before) - len(preserved_bad), "preserved_bad": preserved_bad}
    if changed_bad:
        return "renewal_readback_changed_mismatch", report
    if preserved_bad:
        return "renewal_readback_preserved_mismatch", report
    return "renewal_edit_verified", report


def renewal_write_label(result: str, confirm_write: bool) -> str:
    """What the CLI may claim about the Leonardo write; never "attempted" for a run that stopped before Confirm."""
    if result == "renewal_edit_verified":
        return "verified"
    if confirm_write and result in RENEWAL_AFTER_CONFIRM_RESULTS:
        return "attempted_unverified"
    return "not_performed"


# Latest outcome of each --renew run per CO (dry run or confirm-write), for the dashboard's CO page. Codes, dates,
# counts and the Dev tenant id only (the id the readback store already holds); no names, domains, emails or payloads.
RENEWAL_OUTCOMES_PATH = state_file(Path(__file__).resolve().parents[1] / "integration" / "attended_renewal_outcomes.json")
RENEWAL_OUTCOME_MODES = ("dry_run", "confirm_write")
RENEWAL_WRITE_LABELS = ("verified", "attempted_unverified", "not_performed")
RENEWAL_OUTCOME_CODE = re.compile(r"[a-z0-9_]{1,64}")


def _renewal_outcome_date(value: Any) -> str | None:
    try:
        return date.fromisoformat(value).isoformat() if isinstance(value, str) else None
    except ValueError:
        return None


def _renewal_outcomes() -> dict[str, Any]:
    try:
        raw = json.loads(RENEWAL_OUTCOMES_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ValueError("renewal_outcome_unreadable") from exc
    if not isinstance(raw, dict):
        raise ValueError("renewal_outcome_unreadable")
    return raw


def _count_or_none(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def write_renewal_outcome(reference: str, result: str, confirm_write: bool, leonardo_write: str,
                          observed_at: datetime, tenant_id: str | None = None,
                          report: dict[str, Any] | None = None) -> None:
    """Store one CO's latest renewal outcome (replaces the previous; atomic). An unreadable file is never overwritten."""
    if (not REFERENCE.fullmatch(reference) or not RENEWAL_OUTCOME_CODE.fullmatch(result or "")
            or leonardo_write not in RENEWAL_WRITE_LABELS):
        raise ValueError("invalid_renewal_outcome")
    report = report if isinstance(report, dict) else {}
    changes = [c for c in report.get("changes") or () if isinstance(c, dict)]
    expiration = next((c for c in changes if c.get("field") == "license_end"), {})
    added = report.get("added_domains")
    gate = report.get("gate")
    engine = report.get("engine")
    domains = report.get("domains_check") if isinstance(report.get("domains_check"), dict) else {}
    domains_result = domains.get("result")
    record: dict[str, Any] = {
        "result": result, "mode": RENEWAL_OUTCOME_MODES[1] if confirm_write else RENEWAL_OUTCOME_MODES[0],
        "leonardo_write": leonardo_write, "observed_at": observed_at.isoformat(timespec="seconds"),
        "route": engine if isinstance(engine, str) and engine in RENEWAL_ENGINES else None,
        "tenant_id": tenant_id if isinstance(tenant_id, str) and re.fullmatch(SURFACE_ACCOUNT_ID_PATTERN, tenant_id) else None,
        "old_expiration": _renewal_outcome_date(expiration.get("current")),
        "new_expiration": _renewal_outcome_date(expiration.get("target")),
        "changes": len(changes),
        "added_domains": added if type(added) is int and added >= 0 else None,
        "gate": gate if isinstance(gate, str) and RENEWAL_OUTCOME_CODE.fullmatch(gate) else None}
    if domains_result in ("match", "mismatch"):  # counts only; present only when the domains check ran
        record["domains_check"] = domains_result
        if domains_result == "mismatch":
            record["domains_only_in_salesforce"] = _count_or_none(domains.get("only_in_salesforce"))
            record["domains_only_on_tenant"] = _count_or_none(domains.get("only_on_tenant"))
    if report.get("expiration") == "kept_already_current_or_later":
        record["expiration_kept_current"] = _renewal_outcome_date(report.get("expiration_current"))
        record["expiration_kept_target"] = _renewal_outcome_date(report.get("expiration_target"))
    if report.get("apply_from") is not None:
        record["apply_from"] = _renewal_outcome_date(report.get("apply_from"))
    state = _renewal_outcomes()
    state[reference] = record
    _write_json_atomic(RENEWAL_OUTCOMES_PATH, state)


def record_renewal_outcome(reference: str, result: str, confirm_write: bool, report: dict[str, Any]) -> None:
    """Best-effort local record of a --renew run; never changes the run's result."""
    try:
        ids = _readback_ids(reference) if REFERENCE.fullmatch(reference) else None
        write_renewal_outcome(reference, result, confirm_write, renewal_write_label(result, confirm_write),
                              datetime.now(), ids[0] if ids else None, report)
    except (OSError, ValueError):
        pass


def run_renewal(reference: str, *, confirm_write: bool = False, env_name: str = "dev",
                tenant_name_override: str | None = None,
                expected_revision: str | None = None) -> tuple[str, dict[str, Any]]:
    """Renewal edit for one Case 4-6 CO in Leonardo Development. Dry run by default; --confirm-write applies it.

    Needs the CO's local Dev readback (id + accountUuid of the Dev/mirror tenant). Any environment other than dev,
    a missing readback, a non-renewal route, a single-product renewal, or a CO that is not Approved is refused
    before any browser work. Salesforce is never written. Returns (result, report).
    """
    global _ACTIVE_RUN_LOG
    if env_name != "dev":
        return "renewal_environment_not_supported", {}
    if not REFERENCE.fullmatch(reference):
        return "invalid_co_reference", {}
    ids = _readback_ids(reference)
    if ids is None:
        return "renewal_not_onboarded", {}
    try:
        source = renewal_fill_source(reference)
    except RuntimeError as error:  # SurfaceSourceError is a RuntimeError
        return str(error), {}
    if expected_revision is not None and source.source_revision != expected_revision:
        return "source_revision_drift", {}  # the CO changed since it was acknowledged: nothing is opened
    try:
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError:
        return "playwright_runtime_unavailable", {}
    tenant_name = " ".join((tenant_name_override or source.tenant_name).split())
    _ACTIVE_RUN_LOG = RunLog(reference, "renewal_edit" if confirm_write else "renewal_dry_run", route=source.engine)
    log = _ACTIVE_RUN_LOG
    log.add_redactions(source.account_name, source.tenant_name, source.ce_tenant_name, tenant_name, source.main_domain,
                       source.ce_email_domain, *source.alternate_domains, *source.subdomains)
    result, report = "attended_ce_runner_unavailable", {}
    try:
        with sync_playwright() as playwright:
            try:
                with _attended_page(playwright) as page:
                    log.attach(page)
                    result, report = renew_tenant(page, source, tenant_name, ids[0], expected_uuid=ids[1],
                                                  confirm_write=confirm_write, env_name=env_name)
            except LoginTimeout:
                result = "development_login_timeout"
            except RuntimeError as error:
                result = str(error)
            except Exception as exc:  # noqa: BLE001
                log.error("runner", "unexpected", exc)
                result = "attended_ce_runner_unavailable"
        return result, report
    finally:
        log.event("finish", result)
        log.write(result)
        _ACTIVE_RUN_LOG = None


def _renewal_contract(engine: str) -> RouteContract:
    return RouteContract(
        engine=engine,
        load_source=lambda reference: renewal_fill_source(reference),
        license_dates=lambda source, run_day=None: (None, renewal_expiration(source)),  # the start is never planned
        build_fill=lambda source, run_day=None: {"expiration": renewal_expiration(source),
                                                 "licensed_subdomains": source.licensed_subdomains},
        primary_domain=lambda source: source.main_domain,
        redactions=lambda source: (source.account_name, source.tenant_name, source.ce_tenant_name, source.main_domain,
                                   source.ce_email_domain, *source.alternate_domains, *source.subdomains),
        allow_scan_started=True,
        mode="edit",
    )


# Edit-mode contracts. Deliberately NOT in ROUTES: _run (create) never sees them, and run() refuses any
# contract whose mode is not "create".
RENEWAL_ROUTES = {engine: _renewal_contract(engine) for engine in sorted(RENEWAL_ENGINES)}


# --- Leonardo tenant inventory (2026-10-03) ----------------------------------
# Read-only. The runner never builds its own API request: it reloads Tenant
# Management and clicks the table's Next button, and captures the
# getAllDetailedAccounts responses the page itself requests. Raw rows stay in
# memory; only the allow-listed snapshot (integration/onboarding/
# leonardo_inventory.py) is written, outside the repository.
INVENTORY_API_PATH = "/api/v1/backoffice/getAllDetailedAccounts"
INVENTORY_ROUTE_PATTERN = re.compile(re.escape(DEVELOPMENT_ORIGIN + INVENTORY_API_PATH) + r"(?:\?.*)?$")
INVENTORY_RESPONSE_TIMEOUT_MS = 20_000
INVENTORY_PAGE_DELAY_SECONDS = 1.0
# The page-level session check also proves the API accepts the session (a tab
# can show Tenant Management after its API session expired). Off until the
# read-only probe confirms that a reload of Tenant Management sends the
# unfiltered table request (assumption A1, 2026-10-03); then a reviewed commit
# turns it on.
SESSION_API_CHECK_ENABLED = False
SESSION_STOP_RESULTS = ("leonardo_session_expired", "development_login_timeout", "playwright_runtime_unavailable")


def _is_inventory_response(response: Any) -> bool:
    """Exactly the table POST on the Development origin; anything else is ignored."""
    try:
        return (response.request.method == "POST" and _url_origin(response.url) == DEVELOPMENT_ORIGIN
                and _url_path(response.url) == INVENTORY_API_PATH)
    except Exception:
        return False


def _capture_table_page(page: Any, trigger: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run `trigger` and return (request body, response body) of the table request it causes.

    Raises LeonardoSessionExpired on 401 (or a JSON 403), else RuntimeError
    with an inventory_* code. Bodies stay in memory; only status and counts
    are logged.
    """
    try:
        with page.expect_response(_is_inventory_response, timeout=INVENTORY_RESPONSE_TIMEOUT_MS) as info:
            trigger()
        response = info.value
    except Exception as exc:
        _log().error("inventory", "response", exc)
        raise RuntimeError("inventory_no_signal") from exc
    status = response.status
    try:
        content_type = (response.headers or {}).get("content-type", "")
    except Exception:
        content_type = ""
    json_reply = "json" in content_type.lower()
    _log().event("inventory", str(status))
    if status == 401 or (status == 403 and json_reply):
        raise LeonardoSessionExpired()
    if status == 429:
        raise RuntimeError("inventory_rate_limited")
    if status >= 500:
        raise RuntimeError("inventory_server_error")
    if not 200 <= status < 300 or not json_reply:
        # A WAF/CloudFront block or a login redirect answers with HTML.
        raise RuntimeError("inventory_waf_or_redirect")
    try:
        request_body = json.loads(response.request.post_data or "")
        body = response.json()
    except Exception as exc:
        # Live 2026-10-03: the reply body was once unreadable right after a reload
        # (intermittent); the export retries the whole sweep once on this code.
        _log().event("inventory", "body_unavailable", detail=type(exc).__name__)
        raise RuntimeError("inventory_body_unavailable") from exc
    if not isinstance(request_body, dict) or not isinstance(body, dict):
        raise RuntimeError("inventory_schema_unavailable")
    if not _is_tenant_management_url(page.url):
        raise RuntimeError("inventory_waf_or_redirect")
    return request_body, body


def _table_query(request_body: dict[str, Any]) -> dict[str, Any]:
    query = request_body.get("tableServerData")
    if not isinstance(query, dict):
        raise RuntimeError("inventory_schema_unavailable")
    return query


def _table_counts(body: dict[str, Any]) -> tuple[int, int]:
    paged = body.get("pagination_response")
    rows = paged.get("table_data") if isinstance(paged, dict) else None
    total = paged.get("total_count") if isinstance(paged, dict) else None
    if not isinstance(rows, list) or type(total) is not int:
        raise RuntimeError("inventory_schema_unavailable")
    return total, len(rows)


def _filter_present(filters: Any) -> bool:
    """True when the table request carries any filter (a search would hide tenants)."""
    if filters in (None, {}, []):
        return False
    if isinstance(filters, dict) and set(filters) <= {"and", "or"}:
        return any(filters.get(key) for key in filters)
    return True


def _filter_methods(filters: Any) -> list[str]:
    """Filter method names only (never their values), for the probe report."""
    methods: list[str] = []
    if isinstance(filters, dict):
        for clauses in filters.values():
            for clause in clauses if isinstance(clauses, list) else []:
                method = clause.get("method") if isinstance(clause, dict) else None
                if isinstance(method, str) and re.fullmatch(r"[A-Za-z_]{1,32}", method):
                    methods.append(method)
    return methods


def _next_page_button(page: Any) -> tuple[Any | None, str]:
    """The table's single Next-page control, and which locator found it."""
    candidates = (("role", page.get_by_role("button", name=re.compile(r"^next page$", re.IGNORECASE))),
                  ("id", page.locator("#pagination-next")),
                  ("testid", page.locator("[data-testid='pagination-next']")))
    for kind, locator in candidates:
        try:
            if locator.count() == 1:
                return locator, kind
        except Exception:
            continue
    return None, "none"


def _footer_numbers(page: Any) -> list[int]:
    """Numbers in the table pagination footer (e.g. "1-10 of 26"), nothing else."""
    try:
        texts = page.locator("[class*='MuiTablePagination']").all_inner_texts()
    except Exception:
        return []
    # Some pagination elements report no text (None, live 2026-10-03).
    return [int(n) for n in re.findall(r"\d{1,6}", " ".join(t for t in texts if isinstance(t, str)))][:8]


ROWS_PER_PAGE_SELECTOR = "#pagination-rows, [data-testid='pagination-rows']"


def _largest_page_size_trigger(page: Any) -> Any:
    """A trigger choosing the largest numeric "rows per page" option, or None when absent/already largest."""
    try:
        control = page.locator(ROWS_PER_PAGE_SELECTOR).first
        if control.count() == 0:
            return None
    except Exception:
        return None

    def choose() -> None:
        control.click(timeout=FIELD_TIMEOUT_MS)
        options = page.get_by_role("option")
        sizes = [(int(text.strip()), index) for index, text in enumerate(options.all_inner_texts())
                 if re.fullmatch(r"\d{1,4}", text.strip())]
        if not sizes:
            raise RuntimeError("inventory_pagination_unavailable")
        options.nth(max(sizes)[1]).click(timeout=FIELD_TIMEOUT_MS)
    return choose


def _reload(page: Any) -> Any:
    return lambda: page.reload(wait_until="domcontentloaded")


def _collect_inventory_pages(page: Any) -> tuple[list[tuple[dict[str, Any], dict[str, Any]]], int]:
    """Page 1 from a reload, then Next until every page is captured (fail closed)."""
    from integration.onboarding import leonardo_inventory as inventory

    pages = [_capture_table_page(page, _reload(page))]
    larger = _largest_page_size_trigger(page)
    if larger is not None:
        # Page 1 again at the table's largest "rows per page" (10/25/50/100 live):
        # about 6 pages instead of 60 for 593 tenants.
        pages = [_capture_table_page(page, larger)]
    query = _table_query(pages[0][0])
    page_size = query.get("items_per_page")
    if type(page_size) is not int or page_size < 1 or query.get("offset") != 0:
        raise RuntimeError("inventory_schema_unavailable")
    if _filter_present(query.get("filters")):
        raise RuntimeError("inventory_filtered")
    total, _rows = _table_counts(pages[0][1])
    needed = -(-total // page_size)
    if total > inventory.MAX_TOTAL or needed > inventory.MAX_PAGES:
        raise RuntimeError("inventory_too_large")
    while len(pages) < needed:
        sleep(INVENTORY_PAGE_DELAY_SECONDS)
        button, _kind = _next_page_button(page)
        if button is None:
            raise RuntimeError("inventory_pagination_unavailable")
        pages.append(_capture_table_page(page, lambda: button.click(timeout=FIELD_TIMEOUT_MS)))
    return pages, page_size


def _api_session_check(playwright: Any, tab: "_AutomationTab") -> str:
    """The tab is at Tenant Management: prove the API accepts the session too (read-only)."""
    browser = playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{tab.port}")
    try:
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        page = _find_live_page(context, tab)
        if page is None:
            return "leonardo_session_unavailable"
        request_body, body = _capture_table_page(page, _reload(page))
        _table_query(request_body)
        _table_counts(body)
        return "leonardo_session_active"
    except LeonardoSessionExpired:
        return "leonardo_session_expired"
    except RuntimeError as error:
        return "leonardo_api_" + str(error).removeprefix("inventory_")
    finally:
        try:
            browser.close()
        except Exception:
            pass


def run_probe_inventory_shape() -> dict[str, Any]:
    """One read-only look at how the table pages (key names, counts, sort; never values).

    Reloads Tenant Management, records page 1's request shape and counts,
    clicks Next once if there is a second page, and records page 2's offset.
    Settles assumption A1 and the 10-vs-1000 page-size question before any
    export is trusted.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError:
        return {"result": "playwright_runtime_unavailable"}
    report: dict[str, Any] = {}
    with sync_playwright() as playwright:
        try:
            with _attended_page(playwright) as page:
                request_body, body = _capture_table_page(page, _reload(page))
                query = _table_query(request_body)
                total, rows = _table_counts(body)
                sort = query.get("sort") if isinstance(query.get("sort"), dict) else {}
                report["page1"] = {
                    "request_keys": sorted(str(key)[:40] for key in request_body),
                    "query_keys": sorted(str(key)[:40] for key in query),
                    "offset": query.get("offset") if type(query.get("offset")) is int else None,
                    "items_per_page": query.get("items_per_page") if type(query.get("items_per_page")) is int else None,
                    "sort": {key: sort.get(key) for key in ("direction", "key")
                             if isinstance(sort.get(key), str) and re.fullmatch(r"[A-Za-z_.]{1,40}", sort[key])},
                    "filter_present": _filter_present(query.get("filters")),
                    "filter_methods": _filter_methods(query.get("filters")),
                    "total_count": total, "rows_on_page": rows,
                }
                report["footer_numbers"] = _footer_numbers(page)
                button, kind = _next_page_button(page)
                report["next_button"] = kind
                report["page2"] = None
                if button is not None and total > rows:
                    sleep(INVENTORY_PAGE_DELAY_SECONDS)
                    request2, body2 = _capture_table_page(page, lambda: button.click(timeout=FIELD_TIMEOUT_MS))
                    query2 = _table_query(request2)
                    total2, rows2 = _table_counts(body2)
                    report["page2"] = {
                        "offset": query2.get("offset") if type(query2.get("offset")) is int else None,
                        "items_per_page": query2.get("items_per_page") if type(query2.get("items_per_page")) is int else None,
                        "same_sort": query2.get("sort") == query.get("sort"),
                        "same_filters": query2.get("filters") == query.get("filters"),
                        "total_count": total2, "rows_on_page": rows2,
                    }
                report["result"] = "inventory_probe_recorded"
        except LoginTimeout:
            report["result"] = "development_login_timeout"
        except RuntimeError as error:
            report["result"] = str(error)
        except Exception:
            report["result"] = "attended_ce_runner_unavailable"
    return report


def run_export_tenants(env_name: str = "dev", *, with_sweeps: bool = False, write_csv: bool = False,
                       root: Path | None = None) -> dict[str, Any]:
    """Read-only export of every tenant to the allow-listed local snapshot (stdout: counts only)."""
    from integration.onboarding import leonardo_inventory as inventory

    try:
        environment = inventory.require_environment(env_name)
    except inventory.InventoryError as error:
        return {"result": error.reason}
    if environment.origin != DEVELOPMENT_ORIGIN:
        return {"result": "inventory_environment_not_supported"}
    try:
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError:
        return {"result": "playwright_runtime_unavailable"}
    with sync_playwright() as playwright:
        try:
            with _attended_page(playwright) as page:
                assembled = None
                for attempt in range(2):
                    try:
                        pages, page_size = _collect_inventory_pages(page)
                        assembled = inventory.assemble_pages(pages, page_size=page_size)
                        break
                    except LeonardoSessionExpired:
                        raise
                    except RuntimeError as error:
                        # An unreadable reply body (intermittent) is retried once, from page 1.
                        if str(error) != "inventory_body_unavailable" or attempt:
                            raise
                        _log().event("inventory", "retry", detail="body unavailable")
                    except inventory.InventoryError as error:
                        # A scan finishing mid-export can reorder rows (sort by last scan): retry once.
                        if error.reason != "inventory_inconsistent" or attempt:
                            return {"result": error.reason}
                        _log().event("inventory", "retry", detail="inconsistent pages")
                payload = inventory.snapshot_payload(environment, assembled, datetime.now(timezone.utc))
                target = inventory.write_snapshot(payload, root or inventory.default_root())
                if write_csv:
                    target.with_suffix(".csv").write_text(inventory.to_csv(payload), encoding="utf-8", newline="")
                sweeps = _sweep_from_inventory(assembled.rows) if with_sweeps else {}
                drift = payload["schema_drift"]
                return {"result": "inventory_exported", "environment": environment.name,
                        "environment_label": environment.label,
                        "total_count": payload["total_count"], "row_count": payload["row_count"],
                        "deleted_count": payload["deleted_count"], "pages": payload["pages"],
                        "uuid_missing_count": payload["uuid_missing_count"],
                        "schema_drift": {key: len(drift.get(key, [])) for key in ("unknown", "missing", "type_changed")},
                        "file": target.name, "csv": bool(write_csv), "sweeps": sweeps}
        except inventory.InventoryError as error:
            return {"result": error.reason}
        except LoginTimeout:
            return {"result": "development_login_timeout"}
        except RuntimeError as error:
            return {"result": str(error)}
        except Exception:
            return {"result": "attended_ce_runner_unavailable"}


def _readback_ids(reference: str) -> tuple[str, str] | None:
    try:
        readback = json.loads(READBACK_PATH.read_text(encoding="utf-8")).get(reference)
    except (OSError, ValueError, AttributeError):
        return None
    if (not isinstance(readback, dict) or not isinstance(readback.get("surface_account_id"), str)
            or not isinstance(readback.get("account_uuid"), str)):
        return None
    return readback["surface_account_id"], readback["account_uuid"]


def _match_captured_row(rows: Any, ids: tuple[str, str]) -> list[dict[str, Any]]:
    """Rows whose id AND accountUuid equal the captured readback IDs."""
    return [row for row in rows if isinstance(row, dict) and row.get("id") == ids[0]
            and isinstance(row.get("accountUuid"), str) and row["accountUuid"].casefold() == ids[1].casefold()]


def _sweep_from_inventory(rows: tuple[dict[str, Any], ...]) -> dict[str, str]:
    """Validation (and its scan observation) for every onboarded CO from one paged read.

    Same checks and files as --validate-all; only the tenant row comes from
    the export instead of one live search per CO. The plan is still rebuilt
    from a fresh, read-only Salesforce read.
    """
    try:
        references = sorted(reference for reference in json.loads(READBACK_PATH.read_text(encoding="utf-8"))
                            if isinstance(reference, str) and REFERENCE.fullmatch(reference))
    except (OSError, ValueError, AttributeError, TypeError):
        return {}
    results: dict[str, str] = {}
    for reference in references:
        prepared = _validation_inputs(reference)
        if isinstance(prepared, str):
            result = prepared
        else:
            route, _tenant_name, ids, plan, plan_note, entered = prepared
            matches = _match_captured_row(rows, ids)
            result = (_record_validation(reference, route, matches[0], plan, plan_note, entered)
                      if len(matches) == 1 else "validation_tenant_not_found")
        results[reference] = result
        _record_check(reference, "validation", result)
    return results


# Any age: an old snapshot's match still stops a run; a fresh export (a live read) clears it.
INVENTORY_PRECHECK_MAX_AGE = timedelta(days=3650)


def clone_root() -> Path:
    """The production-clone snapshot folder (its own writable folder on the VM, the inventory folder on the desktop)."""
    from integration.onboarding import state_paths

    return state_paths.clone_inventory_root(inventory_root())


def inventory_root() -> Path:
    """Where the tenant inventory lives (tests point this at an empty folder)."""
    from integration.onboarding import leonardo_inventory as inventory

    return inventory.default_root()


def _co_domains(contract: RouteContract, source: Any) -> tuple[str, ...]:
    """Every domain the CO brings: its primary domain plus the route's extra lookups."""
    extras = contract.extra_lookups(source) if contract.extra_lookups else ()
    return (contract.primary_domain(source), *(domain for _name, _lookup, domain in extras))


# Owner decision 2026-10-05: before creating anything, validate whether the CO already exists in PRODUCTION (the
# production clone from Redash, collected hourly); if it does, mark it and do not create it in Leonardo; only
# otherwise proceed to the Leonardo checks and create. `_run` calls this gate first on every Start (an automatic
# validation, not a manual option). Once onboarding moves to production, the Leonardo duplicate validation is removed.
def _production_gate(contract: RouteContract, source: Any, log: "RunLog") -> dict[str, Any]:
    """The production duplicate gate for one loaded CO source (see ``production_duplicate_gate``)."""
    from integration.onboarding import leonardo_inventory as inventory

    gate = inventory.production_duplicate_gate(clone_root(), source.tenant_name, _co_domains(contract, source),
                                               now=datetime.now(timezone.utc))
    log.event("production_gate", gate["result"],
              detail=f"blocks={gate['blocks']} tenants={gate.get('tenants_checked', 0)} matches={len(gate['matches'])}")
    return gate


def _production_check_detail(gate: dict[str, Any]) -> str:
    """Local evidence for the dashboard marker: tenant ids, names, created dates, or the reason (no emails/users)."""
    if gate["result"] == "duplicate_production_clone_match":
        matches = [{"id": str(m.get("id") or "")[:80], "name": str(m.get("account_name") or "")[:120],
                    "created": m.get("created")} for m in gate["matches"][:5] if isinstance(m, dict)]
        return json.dumps({"matches": matches}, sort_keys=True)
    if gate["blocks"]:
        return json.dumps({"reason": str(gate.get("reason") or gate["result"])[:120]})
    return ""


def _inventory_precheck(contract: RouteContract, source: Any, log: "RunLog | None" = None, *,
                        include_clone: bool = False) -> dict[str, Any]:
    """The duplicate pre-check for one loaded CO source; no usable inventory is "inventory_unavailable".

    ``result`` and ``matches`` come from the DEV inventory only (they decide Start). With ``include_clone``
    (the pre-check page and CLI, never a Start run) ``production_clone`` adds the production gate's answer;
    it never changes ``result``.
    """
    from integration.onboarding import leonardo_inventory as inventory

    log = log or _log()
    clone = _production_gate(contract, source, log) if include_clone else None
    try:
        payload = inventory.load_latest(inventory_root(), "dev", max_age=INVENTORY_PRECHECK_MAX_AGE,
                                        now=datetime.now(timezone.utc))
    except inventory.InventoryError as error:
        log.event("inventory_precheck", "inventory_unavailable", detail=error.reason)
        unavailable = {"result": "inventory_unavailable", "reason": error.reason, "matches": []}
        return {**unavailable, "production_clone": clone} if include_clone else unavailable
    result = inventory.duplicate_precheck(payload, source.tenant_name, _co_domains(contract, source))
    result["captured_at"] = payload.get("captured_at")
    result["environment_label"] = payload.get("environment_label")
    if include_clone:
        result["production_clone"] = clone
    log.event("inventory_precheck", result["result"],
              detail=f"tenants={result['tenants_checked']} matches={len(result['matches'])}")
    return result


def run_inventory_precheck(reference: str, route: str = CE_ENGINE) -> dict[str, Any]:
    """Read-only: one Salesforce source read and the local inventory; no Leonardo or browser."""
    if not REFERENCE.fullmatch(reference):
        return {"result": "invalid_co_reference", "matches": []}
    contract = ROUTES.get(route)
    if contract is None:
        return {"result": "route_unsupported", "matches": []}
    try:
        source = contract.load_source(reference)
    except RuntimeError as error:
        return {"result": str(error), "matches": []}
    return _inventory_precheck(contract, source, include_clone=True)


def run_production_duplicate_check(reference: str, route: str = CE_ENGINE) -> dict[str, Any]:
    """Read-only: one Salesforce source read and the production-clone snapshot; no DEV inventory, Leonardo, or browser.

    Returns ``{"result": ..., "production_clone": <gate>}``; a CO that cannot be read has no ``production_clone``.
    Informational for Dev runs: it never feeds the Start gate.
    """
    if not REFERENCE.fullmatch(reference):
        return {"result": "invalid_co_reference", "matches": []}
    contract = ROUTES.get(route)
    if contract is None:
        return {"result": "route_unsupported", "matches": []}
    try:
        source = contract.load_source(reference)
    except RuntimeError as error:
        return {"result": str(error), "matches": []}
    gate = _production_gate(contract, source, _log())
    return {"result": gate["result"], "production_clone": gate}


def _snapshot_production_expectation(reference: str, product: Any,
                                     onboarding_type: Any) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """VM mode: (engine, co_source, plan) of one CO from the published ``production_inputs.json`` (fails closed).

    The entry must belong to the same product and type the page shows now, and have exactly the expected shape.
    """
    from integration.onboarding import state_paths, vm_snapshot

    folder = state_paths.state_dir()
    if folder is None:
        raise RuntimeError("production_inputs_unavailable")
    try:
        data = vm_snapshot.load_current_json(vm_snapshot.snapshots_root(folder), vm_snapshot.PRODUCTION_INPUTS_FILE)
        item = data["inputs"][reference]
        engine, source, plan = item["engine"], item["co_source"], item["plan"]
        names, domains = source["tenant_names"], source["domains"]
        if (product and item.get("product") != product) or (onboarding_type and item.get("type") != onboarding_type):
            raise ValueError("production_inputs_differ")
        if (not isinstance(engine, str) or not isinstance(plan, dict) or not isinstance(names, list)
                or not isinstance(domains, list)):
            raise ValueError("production_inputs_shape")
    except (vm_snapshot.SnapshotError, KeyError, TypeError, AttributeError):
        raise RuntimeError("production_inputs_unavailable") from None
    except ValueError:
        raise RuntimeError("production_inputs_unavailable") from None
    siblings = source.get("ce_only_names")  # Surface-only New (r54): absent in an older snapshot
    extra = {"ce_only_names": tuple(siblings)} if isinstance(siblings, list) and siblings else {}
    return engine, {"tenant_names": tuple(names), "domains": tuple(domains), **extra}, plan


def _snapshot_identity(reference: str, product: Any, onboarding_type: Any, account_uuid: str | None) -> dict[str, Any] | None:
    """VM mode: the CO's names and domains published beside its inputs when the full plan could not be built (no DealHub
    Active row yet, a renewal, Surface + CE). The desktop then checks the clone by identity; so does the VM (owner 2026-10-27:
    the VM page showed "Not checked" where the desktop showed Clear or Other tenants only). ``None`` = nothing published, or it
    belongs to another product/type or has the wrong shape (fail closed: the CO stays "not checked")."""
    from integration.onboarding import state_paths, vm_snapshot

    folder = state_paths.state_dir()
    if folder is None:
        return None
    try:
        data = vm_snapshot.load_current_json(vm_snapshot.snapshots_root(folder), vm_snapshot.PRODUCTION_INPUTS_FILE)
        item = data["inputs"][reference]
        if (product and item.get("product") != product) or (onboarding_type and item.get("type") != onboarding_type):
            return None
        raw = item["identity"]
        names = tuple(" ".join(value.split()) for value in raw["names"] if isinstance(value, str) and value.strip())
        domains = tuple(value for value in raw["domains"] if isinstance(value, str) and value.strip())
    except (vm_snapshot.SnapshotError, KeyError, TypeError, AttributeError):
        return None
    return {"names": names, "domains": domains, "uuid": account_uuid.strip() if isinstance(account_uuid, str) and account_uuid.strip() else None}


VM_REGION_UNKNOWN = "?"  # not a region code: production_match.region_of gives None -> "region_not_checked" (fail closed)


def _snapshot_region(reference: str) -> str:
    """VM mode: the CO's Surface Tenant Region as the publisher read it ("" = blank = EU), or ``VM_REGION_UNKNOWN`` when no
    region was published for it (an older snapshot, a failed read). Owner go 2026-11-05: a US CO is never "Clear" on the VM."""
    from integration.onboarding import state_paths, vm_snapshot

    folder = state_paths.state_dir()
    if folder is None:
        return VM_REGION_UNKNOWN
    try:
        data = vm_snapshot.load_current_json(vm_snapshot.snapshots_root(folder), vm_snapshot.PRODUCTION_INPUTS_FILE)
        value = data["inputs"][reference]["region"]
    except (vm_snapshot.SnapshotError, KeyError, TypeError, AttributeError):
        return VM_REGION_UNKNOWN
    return value if isinstance(value, str) and len(value) <= 16 else VM_REGION_UNKNOWN


def _production_expectation(reference: str, product: Any = None,
                            onboarding_type: Any = None) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """(engine, co_source, plan) for the production match, from read-only Salesforce reads (raises on any problem).

    The expected licence dates come from the DealHub term itself: Production never uses the Dev run day or the dates
    entered in Leonardo Development (``build_fill`` is given the subscription start as the "run day").
    """
    from integration.onboarding import state_paths

    if state_paths.vm_mode():  # no live Salesforce read on the VM: the published inputs of the signed snapshot (docs/43 s.9)
        return _snapshot_production_expectation(reference, product, onboarding_type)
    case = renewal_case(product, onboarding_type) if product and onboarding_type else None
    if case is not None and case[0] in RENEWAL_ENGINES:
        engine = case[0]
        source = RENEWAL_ROUTES[engine].load_source(reference)
        return engine, {"tenant_names": (source.tenant_name, source.ce_tenant_name),
                        "domains": (source.main_domain, *source.alternate_domains, source.ce_email_domain)}, {
            "primary_domain": source.main_domain, "alternate_domains": tuple(source.alternate_domains),
            "license_type": RENEWAL_LICENSE_TYPE, "license_end": renewal_expiration(source), "license_start": None,
            "spycloud_shown": True}
    pair = (product, onboarding_type)
    engine = (SURFACE_ENGINE if pair == (SURFACE_ROUTE_PRODUCT, SURFACE_ROUTE_TYPE)
              else CASE3_ENGINE if pair == (CASE3_ROUTE_PRODUCT, CASE3_ROUTE_TYPE)
              else CE_ENGINE if pair == (CE_ROUTE_PRODUCT, CE_ROUTE_TYPE) else None)
    if engine is None:
        engine = _validation_route(reference)[0]  # one fixed read; renewals and unknown pairs fail closed
    contract = ROUTES[engine]
    pending_term = False
    try:
        source = contract.load_source(reference)
    except RuntimeError as error:
        # Owner decision 2026-10-29 (CO-0801): a CE-only CO whose only Core Plus term is Pending can still be shown (and
        # checked once onboarded) with that term; ``pending_term`` says the create needs the early activation box.
        if engine != CE_ENGINE or str(error) != "ce_subscription_unavailable":
            raise
        source, pending_term = ce_fill_source(reference, early_activation=True), True
    start = source.surface.subscription_start if engine == CASE3_ENGINE else source.subscription_start
    plan = contract.build_fill(source, start)
    primary = source.email_domain if engine == CE_ENGINE else source.main_domain
    alternates = () if engine == CE_ENGINE else tuple(source.alternate_domains)
    extra = ((source.ce_email_domain,) if engine == CASE3_ENGINE
             else ce_scanned_domains(source)[1:] if engine == CE_ENGINE else ())  # every CE email domain is matched
    siblings = {"ce_only_names": ce_only_sibling_names(source)} if engine == SURFACE_ENGINE else {}
    return engine, {"tenant_names": (source.tenant_name,), "domains": (primary, *alternates, *extra), **siblings}, {
        "primary_domain": primary, "alternate_domains": alternates, "license_type": plan["selects"]["Type"],
        "license_end": plan["license_end"], "license_start": plan["license_start"],
        "spycloud_shown": engine in SPYCLOUD_ROUTES, **({"pending_term": True} if pending_term else {}),
        # The DealHub term the create uses (owner 2026-11-03): the CE sheet takes it over the Onboarding Comments dates.
        **({"term_start": source.subscription_start.isoformat(), "term_end": source.subscription_end.isoformat()}
           if engine == CE_ENGINE else {})}


def production_review_inputs(reference: str, product: Any = None, onboarding_type: Any = None) -> dict[str, Any]:
    """What the production check (and so the review summary) uses for one CO: engine, CO source names/domains, plan.

    Read-only Salesforce reads only; raises on any problem (the caller fails closed). No Leonardo, browser or write.
    """
    engine, co_source, plan = _production_expectation(reference, product, onboarding_type)
    return {"engine": engine, "co_source": co_source, "plan": plan}


def _snapshot_account_uuid(reference: str) -> str | None:
    """VM mode: the CO's own Salesforce Account UUID from the published co_details.json (never shown or logged).

    ``None`` = the UUID check cannot run (desktop, or no readable detail); ``""`` = read, and the field is empty."""
    from integration.onboarding import state_paths, vm_snapshot

    folder = state_paths.state_dir()
    if folder is None or not state_paths.vm_mode():
        return None
    try:
        value = vm_snapshot.load_current_json(vm_snapshot.snapshots_root(folder), vm_snapshot.CO_DETAILS_FILE)["details"][
            reference]["Account_UUID__c"]
    except (vm_snapshot.SnapshotError, KeyError, TypeError, AttributeError):
        return None
    return value.strip() if isinstance(value, str) else ""


def _identity_for(reference: str) -> dict[str, Any] | None:
    """The CO's identity for the clone check, from ONE fixed read-only Salesforce read (names, domains, Account UUID).

    Never raises; None when the CO is unreadable or ambiguous. The UUID stays in memory (never shown or logged)."""
    if not REFERENCE.fullmatch(reference):
        return None
    try:
        rows = _sf_records(_identity_query(reference))
    except Exception:  # noqa: BLE001 - fail closed: the CO is then "not checked", never clear
        return None
    if len(rows) != 1 or not isinstance(rows[0], dict) or rows[0].get("Name") != reference:
        return None
    row = rows[0]
    name = row.get("Account_Name__c")
    domains = tuple(dict.fromkeys(d for field in ("Main_Domain__c", "Alternate_Domains__c", "Email_Domains__c")
                                  for d in _domain_tokens(row.get(field))))
    uuid = row.get("Account_UUID__c")
    region = row.get("Surface_Tenant_Region__c")  # owner 2026-11-04: blank means EU; the clone covers EU only
    names = (" ".join(name.split()),) if isinstance(name, str) and name.strip() else ()
    names = tuple(dict.fromkeys(names + _route_tenant_names(name, row.get("Onboarding_Product__c"), row.get("Onboarding_Type__c"))))
    return {"names": names, "domains": domains,
            "uuid": uuid.strip() if isinstance(uuid, str) and uuid.strip() else None,
            "region": region if isinstance(region, str) else None}


def _route_tenant_names(account_name: Any, product: Any, onboarding_type: Any) -> tuple[str, ...]:
    """The tenant name the CO's own new route creates, so the identity check looks for that tenant too (owner report
    2026-12-10, CO-0883: its plan read failed, the identity check compared only the account name "Banca Mediolanum" and
    missed the live tenant "Banca Mediolanum - CE Only"). CE-only: "<name> - CE Only"; Surface and Surface + CE: the name
    without trailing periods; the same rules as the create. Renewals and unknown routes add nothing. It can only add a match,
    never remove one."""
    pair = (product, onboarding_type)
    try:
        if pair == (CE_ROUTE_PRODUCT, CE_ROUTE_TYPE):
            return (ce_only_names(account_name).tenant_name,)
        if pair in ((SURFACE_ROUTE_PRODUCT, SURFACE_ROUTE_TYPE), (CASE3_ROUTE_PRODUCT, CASE3_ROUTE_TYPE)):
            return (surface_names(account_name).tenant_name,)
    except (TypeError, ValueError, AttributeError):  # no usable account name: the account name alone (or nothing) is checked
        return ()
    return ()


def _apply_verified_tenant(result: dict[str, Any], reference: str, uuid_value: Any, parent: Path | None = None) -> dict[str, Any]:
    """``uuid_not_in_clone`` becomes ``onboarded`` when a Case 3 readback verified exactly this CO's tenant (owner request
    2026-10-21). Any problem reading the records leaves the match untouched (fail closed)."""
    if result.get("status") != "uuid_not_in_clone" or not uuid_value:
        return result
    try:
        folder = parent or _pdr_records_parent()
        history = [production_create_record.load(path) for path in production_create_record.list_records(folder, reference)]
    except Exception:  # noqa: BLE001 - an unreadable record folder never makes a CO look onboarded
        return result
    verified = verified_tenant.latest_verified(history, reference, uuid_value)
    if verified is None:
        return result
    from integration.onboarding import production_scan_check as scan

    try:
        state = scan.surface_scan_state(scan.latest(folder, reference))
    except Exception:  # noqa: BLE001 - the scan line is optional
        state = None
    return verified_tenant.apply(result, verified, state)


# Page speed (owner report 2026-10-30): the dashboard keyed every CO's whole match on the clone/records stamp, so each new
# scan check, create or clone push re-read every open CO through the Salesforce CLI (~5 s per read, ~50 s per page). When
# the dashboard sets this to (expectation, identity) callables, the match takes its two Salesforce reads from them (the
# dashboard's own per-CO display cache, same freshness limits); unset, the reads below are used exactly as before.
MATCH_SOURCE_ERRORS = (RuntimeError, ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError)
MATCH_READS: contextvars.ContextVar[tuple[Any, Any] | None] = contextvars.ContextVar("match_reads", default=None)


def production_match_for(reference: str, product: Any = None, onboarding_type: Any = None) -> dict[str, Any]:
    """Read-only production match of one CO (see ``integration.onboarding.production_match``).

    The clone snapshot is read first (an unusable clone needs no Salesforce read); then one read-only source/plan
    read. A CO whose inputs cannot be built is ``not_checked`` (the clone itself may be fine); an unusable clone is
    ``clone_unavailable``. No Leonardo, browser or write. VM mode also passes the CO's own Account UUID so a tenant it
    already owns shows as ``onboarded`` instead of a duplicate.
    """
    from integration.onboarding import production_match as match

    result, region_value = _production_match_in(reference, product, onboarding_type, match.CLONE_REGION)
    # Owner request 2026-11-09: a US CO is checked against the US clone once its saved query is pinned (before that it stays
    # "region_not_checked" from the EU pass). A missing / stale / wrong US clone is "clone_unavailable" (us_clone_*): blocks.
    if match.region_of(region_value) == "US" and "US" in match.clone_regions():
        result, _ = _production_match_in(reference, product, onboarding_type, "US")
    return result


def _production_match_in(reference: str, product: Any, onboarding_type: Any, clone_region: str) -> tuple[dict[str, Any], Any]:
    """One match of ``reference`` against the clone of ``clone_region`` ("EU" or "US"); returns (result, the CO's region value
    as read: None when it was not read). The body is the former ``production_match_for`` (unchanged for EU)."""
    from integration.onboarding import production_match as match

    reads = MATCH_READS.get()
    expectation_of, identity_of = reads if reads is not None else (_production_expectation, _identity_for)
    snapshot = match.load_snapshot(clone_root(), datetime.now(timezone.utc), region=clone_region)
    co_source: dict[str, Any] | None = None
    plan: dict[str, Any] | None = None
    engine = None
    if not isinstance(snapshot, str) and REFERENCE.fullmatch(reference):
        try:
            engine, co_source, plan = expectation_of(reference, product, onboarding_type)
        except MATCH_SOURCE_ERRORS:
            co_source = plan = None
    from integration.onboarding import state_paths

    uuid_value = _snapshot_account_uuid(reference)
    identity = None
    uuid_unread = False
    if not isinstance(snapshot, str) and REFERENCE.fullmatch(reference) and (co_source is None or plan is None):
        if not state_paths.vm_mode():  # desktop: one fixed read of the CO itself (the VM has only the published snapshot)
            identity = identity_of(reference)
        else:  # the VM: the identity the refresher published beside the inputs (same names, domains and clone rules)
            identity = _snapshot_identity(reference, product, onboarding_type, uuid_value)
    elif not state_paths.vm_mode() and not isinstance(snapshot, str):
        identity = identity_of(reference)  # the full match gets the CO's own UUID on the desktop too
        uuid_unread = identity is None and REFERENCE.fullmatch(reference) is not None
    if identity is not None and uuid_value is None and not state_paths.vm_mode():
        uuid_value = identity["uuid"] or ""
    identity_unread_fallback = (identity is None and (co_source is None or plan is None) and not state_paths.vm_mode()
                                and not isinstance(snapshot, str) and REFERENCE.fullmatch(reference) is not None)
    if uuid_unread or identity_unread_fallback:
        # Owner report 2026-11-02 (CO-0825): without the CO's own UUID a tenant missing from the clone showed as "Clear".
        # A failed read of the CO is "not checked", never a match run as if the CO had no UUID. Owner report 2026-11-04
        # (CO-0816): the same holds when the plan cannot be built AND the identity read failed; before, that case reached
        # production_match(None, ...) and showed the wrong reason "Production inputs are only prepared for CE-only COs".
        result = match.identity_match({}, snapshot, renewal=False)
    elif identity is not None and (co_source is None or plan is None):
        renewal = "renewal" in str(onboarding_type or "").casefold()
        result = match.identity_match(identity, snapshot, renewal=renewal)
    else:
        result = match.production_match(co_source, plan, snapshot, account_uuid=uuid_value or None, ce_only=engine == CE_ENGINE)
    result["uuid_checked"] = uuid_value is not None
    result["co_uuid_set"] = bool(uuid_value) if uuid_value is not None else None
    result["computed_at"] = datetime.now(timezone.utc).isoformat()  # lets a cached match be re-aged at read time
    if result["status"] == "not_checked" and result["reason"] == "co_source_unreadable":
        result["reason"] = "production_inputs_not_prepared"
    result["route"] = engine
    result = _apply_verified_tenant(result, reference, uuid_value)
    region_value: Any = None
    if isinstance(identity, dict) and "region" in identity:  # the desktop read carries the region
        region_value = identity["region"]
        result = match.apply_region(result, region_value, clone_region)
    elif state_paths.vm_mode() and REFERENCE.fullmatch(reference):  # the VM: the region the publisher read (owner go 2026-11-05)
        region_value = _snapshot_region(reference)
        result = match.apply_region(result, region_value, clone_region)
    if clone_region != match.CLONE_REGION:
        result["clone_region"] = clone_region
    return result, region_value


def _combine_duplicate(ui: str, api: str) -> str:
    """Combine the table and server-row classifications (worst outcome wins)."""
    for outcome in ("duplicate_schema_unavailable", "duplicate_found", "duplicate_ambiguous"):
        if outcome in (ui, api):
            return outcome
    return "duplicate_clear"


def run_duplicate_check(reference: str, route: str = CE_ENGINE) -> str:
    """Read-only duplicate check for one CO (never fills, submits, or creates).

    Runs the same two lookups as a create run -- the contract tenant name and
    the primary domain -- and classifies each from both the tenant table and
    the server's own search rows. Returns duplicate_check_clear,
    duplicate_check_found, duplicate_check_ambiguous, or a failure code. It
    does not touch the one-time create gate; only the run log is written.
    """
    global _ACTIVE_RUN_LOG
    _ACTIVE_RUN_LOG = RunLog(reference, "duplicate_check", route=route)
    log = _ACTIVE_RUN_LOG
    result = "attended_ce_runner_unavailable"
    try:
        contract = ROUTES.get(route)
        result = "route_unsupported" if contract is None else _duplicate_check(reference, log, contract)
        return result
    finally:
        log.event("finish", result)
        log.write(result)
        _ACTIVE_RUN_LOG = None


def _duplicate_check(reference: str, log: RunLog, contract: RouteContract = CE_ROUTE) -> str:
    try:
        source = contract.load_source(reference)
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError:
        return "playwright_runtime_unavailable"
    except RuntimeError as error:
        return str(error)
    log.add_redactions(*contract.redactions(source))
    log.event("source_read", "ok")
    primary_domain = contract.primary_domain(source)
    with sync_playwright() as playwright:
        try:
            with _attended_page(playwright) as page:
                log.attach(page)
                search = _open_search(page)
                if search is None:
                    _capture_search_diagnostics(page)
                    return "duplicate_search_schema_unavailable"
                for lookup_name, lookup in contract.duplicate_lookups(source):
                    searched = _search_tenants(page, search, lookup)
                    if searched is None:
                        duplicate = "duplicate_schema_unavailable"
                    else:
                        duplicate = _combine_duplicate(
                            _settled_tenant_rows(page, source.tenant_name, primary_domain),
                            _api_duplicate(searched, source.tenant_name, primary_domain))
                    log.event("duplicate_check", duplicate, lookup_name)
                    if duplicate == "duplicate_schema_unavailable":
                        _capture_search_diagnostics(page)
                        return duplicate
                    if duplicate != "duplicate_clear":
                        return {"duplicate_found": "duplicate_check_found",
                                "duplicate_ambiguous": "duplicate_check_ambiguous"}[duplicate]
                return "duplicate_check_clear"
        except LoginTimeout:
            return "development_login_timeout"
        except RuntimeError as error:
            return str(error)
        except Exception as exc:
            log.error("runner", "unexpected", exc)
            return "attended_ce_runner_unavailable"


def _record_check(reference: str, kind: str, result: str, detail: str = "") -> None:
    """Best-effort: record a read-only check result for the dashboard."""
    try:
        record_check_result(reference, kind, result, datetime.now().isoformat(timespec="seconds"), detail)
    except (OSError, ValueError):
        pass


# --- Renewal mirror (owner decision 2026-10-06) -------------------------------
# Renewal COs (Cases 4-6) target tenants that exist only in production. To test a renewal in Leonardo
# Development, create a MIRROR of the production tenant from the production clone (integration/onboarding/
# renewal_mirror.py). It is a Leonardo Development WRITE: dry run by default; --confirm-write creates it.
# The mirror is recorded in integration/attended_renewal_mirrors.json AND in the standard readback store so
# the renewal edit can find it with _readback_ids. Salesforce is never written. Selectors are the ones the
# create path already uses; the mirror flow itself has not run live.
MIRROR_PATH = state_file(Path(__file__).resolve().parents[1] / "integration" / "attended_renewal_mirrors.json")
MIRROR_ENGINE = "renewal_mirror"
# Outcomes reached after Confirm was (or may have been) clicked: the tenant may exist, unverified.
MIRROR_AFTER_CONFIRM_RESULTS = frozenset({
    "mirror_confirm_no_create", "mirror_create_unverified", "mirror_readback_value_mismatch",
    "mirror_readback_write_unavailable", "mirror_readback_id_conflict", "mirror_record_write_unavailable",
    "mirror_search_unavailable", "leonardo_session_expired"})


@dataclass(frozen=True, slots=True)
class MirrorSource:
    reference: str
    account_name: str
    country: str
    tenant_name: str  # the candidate Surface tenant name; replaced by the production name for the mirror
    primary_domain: str
    candidate_names: tuple[str, ...]
    candidate_domains: tuple[str, ...]
    email_domains: tuple[str, ...]
    primary_user_alias: str
    renews_surface: bool
    renews_ce: bool


def _domain_tokens(value: object) -> tuple[str, ...]:
    from integration.onboarding import leonardo_inventory as inventory

    if not isinstance(value, str):
        return ()
    return tuple(dict.fromkeys(d for d in map(inventory.canonical_domain, (t.removeprefix("@") for t in re.split(r"[,;\s]+", value))) if d))


def mirror_source(reference: str) -> MirrorSource:
    """Read-only Salesforce read of a renewal CO's identity (names and domains); fails closed."""
    if not REFERENCE.fullmatch(reference):
        raise RuntimeError("invalid_co_reference")
    try:
        rows = _sf_records(
            "SELECT Name, Account_Name__c, Account_Country__c, Email_Domains__c, Main_Domain__c, "
            "Onboarding_Product__c, Onboarding_Type__c FROM Customer_Onboarding__c "
            "WHERE Name = '" + reference + "' LIMIT 2")
        if len(rows) != 1 or not isinstance(rows[0], dict) or rows[0].get("Name") != reference:
            raise ValueError()
        row = rows[0]
        case = renewal_case(row.get("Onboarding_Product__c"), row.get("Onboarding_Type__c"))
        if case is None:
            raise RuntimeError("mirror_not_renewal")
        account, country = row.get("Account_Name__c"), row.get("Account_Country__c")
        if not (isinstance(account, str) and " ".join(account.split()) and isinstance(country, str)
                and " ".join(country.split())):
            raise ValueError()
        emails = _domain_tokens(row.get("Email_Domains__c"))
        domains = tuple(dict.fromkeys((*_domain_tokens(row.get("Main_Domain__c")), *emails)))
        if not domains:
            raise ValueError()
        surface, ce_only = surface_names(account), ce_only_names(account)
        return MirrorSource(reference, " ".join(account.split()), " ".join(country.split()), surface.tenant_name,
                            domains[0], tuple(dict.fromkeys((surface.tenant_name, ce_only.tenant_name))), domains,
                            emails, surface.primary_user_alias, case[2], case[3])
    except RuntimeError:
        raise
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise RuntimeError("salesforce_fill_source_unavailable") from exc


def build_mirror_fill(plan: Any, source: MirrorSource) -> dict[str, Any]:
    """The Add Account fill plan for a mirror: production values plus the standard new-tenant profile."""
    texts: dict[str, str] = {"Company name": plan.tenant_name, "Company primary domain": plan.primary_domain}
    blank = [SUBDOMAINS_LABEL, NETWORKS_LABEL, "Phone number", "Job title"]
    if plan.alternate_domains:
        texts[ALTERNATE_DOMAINS_LABEL] = ", ".join(plan.alternate_domains)
    else:
        blank.append(ALTERNATE_DOMAINS_LABEL)
    texts.update({
        USER_EMAIL_DOMAINS_LABEL: CE_USER_EMAIL_DOMAIN, "First name": CE_PRIMARY_USER_FIRST_NAME,
        "Last name": CE_PRIMARY_USER_LAST_NAME,
        "Organization Email": f"{CE_PRIMARY_USER_EMAIL_LOCAL}+{source.primary_user_alias}@{CE_USER_EMAIL_DOMAIN}",
        "Number of assets": str(plan.assets), "Number of domains": str(plan.domains),
        "Number of subdomains": str(plan.subdomains)})
    selects = {"Account Type": "Customer", "Country": source.country, "Scanning interval": plan.scanning_interval,
               "Type": plan.license_type}
    lc = plan.leaked_credentials_allowed
    if lc:
        texts["Leaked Credentials scanned domains (Comma Separated Values)"] = ", ".join(plan.lc_domains)
        selects["Leaked Credentials scanning interval"] = "Weekly"
    # A mirror never starts a scan: "Scan now" exists only while the interval is None and is left OFF.
    interval_none = plan.scanning_interval == "None"
    toggles = SURFACE_ADVANCED_TOGGLES if source.renews_surface else {key: False for key in ADVANCED_TOGGLES_OFF}
    return {
        "texts": texts, "selects": selects,
        "absent_checkboxes": () if interval_none else ("scan_now",),
        "checkboxes": {
            "mfaRequired": True, **({"scan_now": False} if interval_none else {}), **toggles,
            "notificationsAllowed": source.renews_surface, "multipleUsersAllowed": source.renews_surface,
            "apiAccessAllowed": source.renews_surface, "phishingEnabled": False,
            "leakedCredentialsAllowed": lc, "provisioningEnabled": True, "subDomainsNumberAllowed": True},
        "advanced_texts": ({SURFACE_MAX_SCAN_DURATION_LABEL: SURFACE_MAX_SCAN_DURATION_HOURS}
                           if source.renews_surface else {}),
        "blank_texts": tuple(blank), "operator_account_empty": True,
        "license_start": plan.start_date, "license_end": plan.end_date,
    }


def is_dev_mirror_tenant(tenant_id: Any) -> bool:
    """Id match against the verified mirror records; an unreadable store means "not a mirror" (never hides drift)."""
    from integration.onboarding.renewal_mirror import is_dev_mirror

    try:
        return is_dev_mirror(tenant_id, _mirror_records())
    except ValueError:
        return False


def _mirror_records() -> dict[str, Any]:
    try:
        raw = json.loads(MIRROR_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ValueError("mirror_record_unreadable") from exc
    if not isinstance(raw, dict):
        raise ValueError("mirror_record_unreadable")
    return raw


def write_mirror_record(reference: str, prod_id: str, status: str, created_on: str,
                        surface_account_id: str | None = None, account_uuid: str | None = None) -> None:
    """Minimal local record: ids, status, date; never names, domains, or payloads."""
    if not REFERENCE.fullmatch(reference) or status not in ("create_attempted", "verified"):
        raise ValueError("invalid_mirror_record")
    date.fromisoformat(created_on)
    raw = _mirror_records()
    record: dict[str, Any] = {"mirror_of_production": True, "source_prod_id": prod_id, "created_on": created_on,
                              "status": status, "environment": "dev"}
    if status == "verified":
        record.update({"surface_account_id": surface_account_id, "account_uuid": account_uuid})
    raw[reference] = record
    _write_json_atomic(MIRROR_PATH, raw)


def mirror_write_label(result: str, confirm_write: bool) -> str:
    """What the CLI may claim about the Leonardo write (same pattern as spycloud_write_label)."""
    if result == "mirror_created_verified":
        return "verified"
    if confirm_write and result in MIRROR_AFTER_CONFIRM_RESULTS:
        return "attempted_unverified"
    return "not_performed"


def _mirror_contract() -> RouteContract:
    """Duplicate-check contract for a mirror (not in ROUTES: a mirror is never a Start route)."""
    return RouteContract(
        engine=MIRROR_ENGINE, load_source=lambda reference: mirror_source(reference),
        license_dates=lambda source, run_day=None: (run_day or _run_day(), _run_day()),
        build_fill=lambda source, run_day=None: {}, primary_domain=lambda source: source.primary_domain,
        redactions=lambda source: (source.account_name, source.tenant_name, *source.candidate_domains),
        allow_scan_started=False)


def run_renewal_mirror(reference: str, confirm_write: bool = False, env_name: str = "dev") -> str:
    """Create (or dry-run) the Leonardo Development mirror of a renewal CO's production tenant.

    Checks, in order, before any browser work: dev only; valid reference; renewal CO; no mirror or readback
    already recorded locally; a fresh production clone with exactly one matching tenant; no Dev inventory
    duplicate. Then in Leonardo: live duplicate lookups (any hit stops), Add Account fill, and either Cancel
    (dry run: ``mirror_dry_run_verified``) or Confirm (``mirror_created_verified`` after a one-row readback).
    Never writes Salesforce, never runs against production.
    """
    global _ACTIVE_RUN_LOG, _ENTERED_LICENSE
    from integration.onboarding import renewal_mirror

    if env_name != "dev":
        return "mirror_environment_not_supported"
    if not REFERENCE.fullmatch(reference):
        return "invalid_co_reference"
    try:
        if reference in _mirror_records():
            return "mirror_already_exists"
    except ValueError as error:
        return str(error)
    if _readback_ids(reference) is not None:
        return "mirror_readback_exists"
    try:
        source = mirror_source(reference)
    except RuntimeError as error:
        return str(error)
    try:
        plan = renewal_mirror.plan_mirror(inventory_root(), source.candidate_names, source.candidate_domains,
                                          source.email_domains, now=datetime.now(timezone.utc), today=_run_day())
    except renewal_mirror.MirrorError as error:
        return error.reason
    contract = _mirror_contract()
    fill_source = dataclasses.replace(source, tenant_name=plan.tenant_name, primary_domain=plan.primary_domain)
    try:
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError:
        return "playwright_runtime_unavailable"
    _ENTERED_LICENSE = None
    _ACTIVE_RUN_LOG = RunLog(reference, "renewal_mirror" if confirm_write else DRY_RUN_MODE, route=MIRROR_ENGINE)
    log = _ACTIVE_RUN_LOG
    log.add_redactions(*contract.redactions(fill_source), plan.tenant_name, plan.primary_domain,
                       *plan.alternate_domains)
    result = "attended_ce_runner_unavailable"
    try:
        if _inventory_precheck(contract, fill_source, log)["result"] == "inventory_match":
            result = "mirror_duplicate_inventory_match"
            return result
        with sync_playwright() as playwright:
            try:
                with _attended_page(playwright) as page:
                    log.attach(page)
                    result = _mirror_in_browser(page, reference, plan, fill_source, contract, confirm_write, log)
            except LoginTimeout:
                result = "development_login_timeout"
            except LeonardoSessionExpired:
                result = "leonardo_session_expired"
            except RuntimeError as error:
                result = str(error)
            except Exception as exc:  # noqa: BLE001
                log.error("runner", "unexpected", exc)
                result = "attended_ce_runner_unavailable"
        return result
    finally:
        log.event("finish", result)
        log.write(result)
        _ACTIVE_RUN_LOG = None


def _mirror_in_browser(page: Any, reference: str, plan: Any, source: MirrorSource, contract: RouteContract,
                       confirm_write: bool, log: RunLog) -> str:
    global _ENTERED_LICENSE
    name, domain = plan.tenant_name, plan.primary_domain
    search = _open_search(page)
    if search is None:
        _capture_search_diagnostics(page)
        return "duplicate_search_schema_unavailable"
    for lookup_name, lookup in contract.duplicate_lookups(source):
        searched = _search_tenants(page, search, lookup)
        if searched is None:
            duplicate = "duplicate_schema_unavailable"
        else:
            duplicate = _settled_tenant_rows(page, name, domain)
            if duplicate == "duplicate_clear":
                duplicate = _api_duplicate(searched, name, domain)
        log.event("duplicate_check", duplicate, lookup_name)
        if duplicate != "duplicate_clear":
            if duplicate in ("duplicate_schema_unavailable", "duplicate_ambiguous"):
                _capture_search_diagnostics(page)
            return "mirror_" + duplicate  # mirror_duplicate_found, mirror_duplicate_ambiguous, ...
    add_account = page.get_by_role("button", name="Add Account", exact=True)
    if add_account.count() != 1:
        _capture_search_diagnostics(page)
        return "add_account_schema_unavailable"
    add_account.click()
    log.event("add_account_open", "clicked")
    try:
        page.get_by_label("Company name", exact=True).first.wait_for(state="attached", timeout=5_000)
    except Exception:
        pass
    fill = build_mirror_fill(plan, source)
    failure, account_name_control = _fill_add_account_form(page, fill)
    if failure is not None:
        _capture_search_diagnostics(page)
        _cancel_add_account(page)
        return failure
    confirm = _locate_confirm_button(page)
    if confirm is None:
        _capture_search_diagnostics(page)
        _cancel_add_account(page)
        return "confirm_button_schema_unavailable"
    if not _ensure_confirm_enabled(page, confirm, fill):  # includes the start-date-one-day-earlier fallback
        _capture_search_diagnostics(page)
        _cancel_add_account(page)
        return "confirm_button_not_enabled"
    if not confirm_write:
        return "mirror_dry_run_verified" if _cancel_add_account(page) else "dry_run_cancel_unavailable"
    _ENTERED_LICENSE = (fill["license_start"], fill["license_end"])
    try:  # recorded BEFORE Confirm: an uncertain create blocks a second attempt until reconciled
        write_mirror_record(reference, plan.prod_id, "create_attempted", date.today().isoformat())
    except (OSError, ValueError):
        _cancel_add_account(page)
        return "mirror_record_write_unavailable_before_create"
    create_status = None
    try:
        with page.expect_response(lambda r: ACCOUNT_ADD_API in r.url, timeout=30_000) as created:
            confirm.first.click(timeout=5_000)
        create_status = created.value.status
    except Exception as exc:
        log.error("confirm_click", "Confirm", exc)  # uncertain: never re-click
    log.event("confirm_click", "clicked", detail=f"account_add_status={create_status}")
    deadline = monotonic() + 60.0
    form_closed = False
    while monotonic() < deadline:
        try:
            if account_name_control.count() == 0:
                form_closed = True
                break
        except Exception:
            pass
        sleep(FORM_CLOSE_POLL_SECONDS)
    if not form_closed and not (isinstance(create_status, int) and 200 <= create_status < 300):
        _capture_search_diagnostics(page)
        return "mirror_confirm_no_create"
    search = _open_search(page)
    if search is None:
        return "mirror_search_unavailable"
    searched = None
    for attempt in range(3):  # read-only retries; exactly one exact row is required
        if attempt:
            page.wait_for_timeout(2_000)
        searched = _search_tenants(page, search, name)
        if searched is not None and _settled_tenant_rows(page, name, domain) == "duplicate_found":
            break
        searched = None
    details = _api_readback(searched, name, domain) if searched is not None else None
    if details is None:
        return "mirror_create_unverified"
    surface_account_id, account_uuid, state = details
    if not (re.fullmatch(SURFACE_ACCOUNT_ID_PATTERN, surface_account_id)
            and re.fullmatch(ACCOUNT_UUID_PATTERN, account_uuid) and state in READBACK_STATES):
        return "mirror_readback_value_mismatch"
    try:
        write_readback_evidence(reference, surface_account_id, account_uuid, date.today().isoformat(), state)
    except ReadbackConflict:
        return "mirror_readback_id_conflict"
    except (OSError, ValueError):
        return "mirror_readback_write_unavailable"
    try:
        write_mirror_record(reference, plan.prod_id, "verified", date.today().isoformat(),
                            surface_account_id, account_uuid)
    except (OSError, ValueError):
        return "mirror_record_write_unavailable"
    if plan.leaked_credentials_allowed:  # disabled hook: SpyCloud stays ON (owner 2026-10-08); never changes this result
        _spycloud_after_create(page, reference, CASE3_ENGINE, name, surface_account_id, account_uuid)
    return "mirror_created_verified"


# --- Orchestrated renewal run (owner decision 2026-10-07; reverses "renewals CLI-only") ---------------
# The dashboard launches ``--co CO-XXXX --revision R --renew-run`` exactly like a create run. Leonardo
# Development only. Sequence, failing closed at every step, one run-log event per step (codes only):
#   1. source/route checks (renewal_fill_source: Cases 4-6, Approved, one CE email domain, ...) + revision
#   2. Dev mirror: skipped when a verified mirror record matches the readback; else the existing mirror flow
#      (a "maybe created" result stops the run: the operator verifies)
#   3. renewal dry run: renewal_already_current finishes OK; anything but renewal_dry_run_planned stops
#   4. apply (--confirm-write equivalent): must end renewal_edit_verified
#   5. (no SpyCloud step: owner 2026-10-08 leaves Leonardo's default ON; the manual --spycloud-off tool is separate)
#   6. renewal outcome record
RENEWAL_RUN_MODE = "renewal_run"
RENEWAL_RUN_OK_RESULTS = frozenset({"renewal_edit_verified", "renewal_already_current"})


def renewal_mirror_verified(reference: str) -> bool:
    """A verified mirror record whose Dev id equals this CO's readback id (anything unreadable means no)."""
    try:
        record = _mirror_records().get(reference)
    except ValueError:
        return False
    ids = _readback_ids(reference)
    return bool(isinstance(record, dict) and record.get("mirror_of_production") is True
                and record.get("status") == "verified" and ids is not None
                and record.get("surface_account_id") == ids[0])


def _renewal_run_steps(reference: str, revision: str | None, log: RunLog, env_name: str = "dev") -> tuple[str, str]:
    """(result, uncertain stage or "") of one orchestrated renewal run; never raises on expected failures."""
    try:
        source = renewal_fill_source(reference)
    except RuntimeError as error:  # SurfaceSourceError is a RuntimeError
        log.event("source", str(error))
        return str(error), ""
    if revision is not None and source.source_revision != revision:
        log.event("source", "source_revision_drift")
        return "source_revision_drift", ""
    log.event("source", "ok", detail=source.engine)
    if source.engine not in RENEWAL_ENGINES:
        return "renewal_route_not_supported", ""
    # G8 apply window (owner 2026-10-07): production only; Dev mirrors may be renewed early. Nothing is opened.
    apply_from = renewal_source_apply_from(source) if env_name != "dev" else None  # dev is exempt: never read
    if renewal_apply_window_blocks(env_name, apply_from, _run_day()):
        log.event("apply_window", "renewal_not_yet_applicable", detail=str(apply_from))
        return "renewal_not_yet_applicable", ""
    # 2. Dev mirror
    if renewal_mirror_verified(reference):
        log.event("mirror", "skipped_verified_mirror")
    else:
        mirror = run_renewal_mirror(reference, confirm_write=True)
        log.event("mirror", mirror)
        if mirror != "mirror_created_verified":
            return mirror, ("mirror_create" if mirror in MIRROR_AFTER_CONFIRM_RESULTS else "")
    # 3. dry run
    result, report = run_renewal(reference, confirm_write=False, env_name=env_name, expected_revision=source.source_revision)
    log.event("renewal_dry_run", result)
    report = report if isinstance(report, dict) else {}
    report.pop("manual_review", None)  # domain lists never reach a record
    record_renewal_outcome(reference, result, False, report)
    if result != "renewal_dry_run_planned":  # includes renewal_already_current (finishes OK) and every stop code
        return result, ""
    # 4. apply
    result, report = run_renewal(reference, confirm_write=True, env_name=env_name, expected_revision=source.source_revision)
    log.event("renewal_apply", result)
    report = report if isinstance(report, dict) else {}
    report.pop("manual_review", None)
    record_renewal_outcome(reference, result, True, report)
    if result != "renewal_edit_verified":
        return result, ("renewal_write" if renewal_write_label(result, True) == "attempted_unverified" else "")
    # 5. SpyCloud is not touched (owner 2026-10-08: ON by default stays ON); no Leonardo write follows the apply.
    return result, ""


def run_renewal_onboarding(reference: str, revision: str | None = None, env_name: str = "dev") -> str:
    """One orchestrated renewal run for a Case 4-6 CO (Leonardo Development only); returns the final result code.

    Records the final result in the runner state when a ``revision`` is given (the dashboard's claim), including
    the "uncertain" stage when a Leonardo write may have happened unverified. Never writes Salesforce.
    """
    log = RunLog(reference, RENEWAL_RUN_MODE, route="renewal_run")
    result, uncertain = "runner_crashed", ""
    try:
        if env_name != "dev":
            result = "renewal_environment_not_supported"
        elif not REFERENCE.fullmatch(reference):
            result = "invalid_co_reference"
        else:
            result, uncertain = _renewal_run_steps(reference, revision, log, env_name)
    except Exception as exc:  # noqa: BLE001 - the record must never stay "Running"
        log.error("run", "crashed", exc)
        result, uncertain = "runner_crashed", ""
    finally:
        log.event("finish", result)
        log.write(result)
        if revision and REFERENCE.fullmatch(reference):
            try:
                record_runner_result(reference, revision, result, datetime.now().isoformat(timespec="seconds"),
                                     uncertain=uncertain or None)
            except (OSError, ValueError, RunnerStateUnavailable):
                pass
    return result


# --- Tenant Details probe (read-only, 2026-10-06) -----------------------------
# Owner decision (b): the customer user (e.g. CO-0767's primary user) is added as an EXTRA user. To find where
# BackOffice shows a tenant's users, this probe opens the row's Details (allow-listed), clicks only its tabs
# (role=tab), and reports structure only: tab labels, the app's own API paths (ids masked) with status, and the
# key names of their JSON replies. No values, names, or emails are read out, logged, or stored.
PROBE_TAB_WAIT_MS = 3_000
_ID_SEGMENT = re.compile(r"/[0-9a-f]{24}(?=/|$)|/[0-9a-f]{32}(?=/|$)", re.IGNORECASE)


_SAFE_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_.]{0,39}")


def _safe_key(key: Any) -> str:
    """A key name as is only when it looks like a field name; data used as keys (emails, ids) is masked."""
    return key if isinstance(key, str) and _SAFE_KEY.fullmatch(key) and not re.search(r"\d{6,}", key) else "<masked>"


def _key_shape(value: Any, depth: int = 0) -> Any:
    """Key names and value types only (nested up to 3 levels; lists show their first object)."""
    if depth > 3:
        return type(value).__name__
    if isinstance(value, dict):
        return {_safe_key(key): _key_shape(item, depth + 1) for key, item in list(value.items())[:60]}
    if isinstance(value, list):
        first = next((item for item in value if isinstance(item, dict)), None)
        return [_key_shape(first, depth + 1)] if first is not None else [f"list[{len(value)}]"]
    return type(value).__name__


def probe_tenant_details(page: Any, tenant_name: str, expected_id: str, expected_uuid: str | None) -> dict[str, Any]:
    found, _row = _search_one_row(page, tenant_name, expected_id, expected_uuid)
    if found != "ok":
        return {"result": f"probe_row_{found}"}
    seen: list[Any] = []

    def on_response(response: Any) -> None:
        try:
            if _url_origin(response.url) == DEVELOPMENT_ORIGIN and "/api/" in response.url:
                seen.append(response)
        except Exception:
            pass

    page.on("response", on_response)
    tabs: list[str] = []
    try:
        _open_row_action(page, tenant_name, SCAN_EXEC_DETAILS_SELECTOR)
        page.wait_for_timeout(PROBE_TAB_WAIT_MS)
        tab_locator = page.get_by_role("tab")
        for index in range(min(tab_locator.count(), 12)):
            tab = tab_locator.nth(index)
            label = " ".join((tab.inner_text(timeout=FIELD_TIMEOUT_MS) or "").split())[:40]
            tabs.append(label)
            tab.click(timeout=FIELD_TIMEOUT_MS)
            page.wait_for_timeout(PROBE_TAB_WAIT_MS)
    except Exception as exc:
        _log().error("details_probe", "open", exc)
    finally:
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
        try:
            page.remove_listener("response", on_response)
        except Exception:
            pass
    calls = []
    for response in seen:
        entry = {"method": response.request.method, "path": _ID_SEGMENT.sub("/{id}", _url_path(response.url)),
                 "status": response.status}
        try:
            entry["keys"] = _key_shape(response.json())
        except Exception:
            entry["keys"] = None
        calls.append(entry)
    _log().event("details_probe", "done", detail=f"tabs={len(tabs)} calls={len(calls)}")
    return {"result": "probe_details_read", "tabs": tabs, "calls": calls}


def run_probe_tenant_details(reference: str) -> dict[str, Any]:
    """CLI: --co CO-XXXX --probe-tenant-details (Leonardo Development, read-only)."""
    global _ACTIVE_RUN_LOG
    if not REFERENCE.fullmatch(reference):
        return {"result": "invalid_co_reference"}
    ids = _readback_ids(reference)
    if ids is None:
        return {"result": "probe_not_onboarded"}
    try:
        try:
            _route, tenant_name = _validation_route(reference)
        except SurfaceSourceError:
            mirrored = _spycloud_mirror_target(reference)
            if mirrored is None:
                return {"result": "probe_route_unsupported"}
            _route, tenant_name = mirrored
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError, json.JSONDecodeError):
        return {"result": "probe_source_unavailable"}
    try:
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError:
        return {"result": "playwright_runtime_unavailable"}
    _ACTIVE_RUN_LOG = RunLog(reference, "details_probe")
    log = _ACTIVE_RUN_LOG
    report: dict[str, Any] = {"result": "attended_ce_runner_unavailable"}
    try:
        with sync_playwright() as playwright:
            try:
                with _attended_page(playwright) as page:
                    log.attach(page)
                    report = probe_tenant_details(page, tenant_name, ids[0], ids[1])
            except LoginTimeout:
                report = {"result": "development_login_timeout"}
            except RuntimeError as error:
                report = {"result": str(error)}
            except Exception as exc:  # noqa: BLE001
                log.error("runner", "unexpected", exc)
        return report
    finally:
        log.event("finish", report.get("result", ""))
        log.write(report.get("result", ""))
        _ACTIVE_RUN_LOG = None


# --- Target resolution and the D4 read-only production probe (docs/42 section 6, docs/45 D4) ----------------------
def resolve_run_target(env_name: str, environ: Any | None = None, now: datetime | None = None) -> RunTarget:
    """The validated RunTarget for a run: Development by default; production only through production_target().

    production_target() raises ProductionLocked while PRODUCTION_RUNNER_SUPPORTED is False, so no production write
    target can be built today. The read-only probe does not use this: it has its own gate (production_probe).
    """
    if env_name == "dev":
        return development_target()
    if env_name == "prod":
        return production_target(os.environ if environ is None else environ, now or datetime.now(timezone.utc))
    raise ValueError("unknown_environment")


# Labels / name attributes the Dev create contract relies on; the probe reports which ones production lacks.
PROBE_DEV_LABELS = ("Company name", "Company primary domain", USER_EMAIL_DOMAINS_LABEL, "First name", "Last name",
                    "Organization Email", LC_SCANNED_DOMAINS_LABEL, *CE_LICENSE_QUANTITIES, *SELECT_NAMES)
PROBE_DEV_NAMES = ("mfaRequired", *ADVANCED_TOGGLES_OFF, "notificationsAllowed", "multipleUsersAllowed",
                   "apiAccessAllowed", "phishingEnabled", "leakedCredentialsAllowed", "provisioningEnabled",
                   "subDomainsNumberAllowed", *SELECT_NAMES.values(), *LICENSE_DATE_DATA_AM.values())
_PROBE_LOGIN_WORDS = ("login", "signin", "sign-in", "sso", "auth", "mfa", "saml", "oauth", "logout")
PROBE_STABLE_POLLS = 5


def _probe_signed_in(url: str) -> bool:
    """True when a page is on the exact production origin and not on a sign-in style path."""
    path = production_probe.url_path(url).casefold()
    return (production_probe.url_origin(url) == production_probe.PRODUCTION_ORIGIN
            and not any(word in path for word in _PROBE_LOGIN_WORDS))


def _probe_snapshot(page: Any) -> tuple[str, Any]:
    """(path on the production origin or "", sign-in snapshot). Reads only; nothing is clicked or typed."""
    try:
        url = page.url
        path = production_probe.url_path(url) if production_probe.url_origin(url) == production_probe.PRODUCTION_ORIGIN else ""
        return path, page.evaluate(production_probe.AUTH_JS)
    except Exception:
        return "", None


def _probe_wait_for_login(page: Any, timeout_seconds: float) -> bool:
    """Wait (bounded, up to 15 min) on the visible page for the human to sign in: authenticated on 3 consecutive polls."""
    return production_probe.wait_for_login(lambda: _probe_snapshot(page), timeout_seconds)


# Owner report 2026-10-30 (CO-0831): a window holding an old, expired BackOffice session showed the app shell under
# /backoffice, so the sign-in wait passed and the first read got 401/403 (production_session_expired) instead of waiting for
# the owner. The production windows now also need the page's OWN getAuthorities / accountInfo calls to have answered 200.
AUTH_RELOAD_SECONDS = 30.0  # the shell looks signed in but no 200 auth call was seen yet: reload at most this often
AUTH_SILENT_RELOADS = 2  # no auth call at all after this many reloads: today's page-only rule applies (never blocks onboarding)


class _BackOfficeAuthWatch:
    """The LATEST status of the page's own getAuthorities / accountInfo GETs on the production origin (status only: never a
    header or a body). ``verdict``: "ok" (at least one 200, none other), "refused" (a latest 401/403), "other", "none"."""

    def __init__(self, page: Any, clock: Any = monotonic) -> None:
        self.page, self.clock = page, clock
        self.latest: dict[str, int] = {}
        self._reloaded_at: float | None = None
        self.reloads = 0
        try:
            page.on("response", self._on_response)
        except Exception:
            pass  # nothing observed: the wait never passes and times out (fail closed)

    def _on_response(self, response: Any) -> None:
        try:
            if str(response.request.method).upper() != "GET":
                return
            url, status = str(response.url), response.status
            if production_probe.url_origin(url) != production_probe.PRODUCTION_ORIGIN or type(status) is not int:
                return
            path = production_probe.url_path(url)
            if path in production_dry_run.PASSIVE_SESSION_PATHS:
                self.latest[path] = status
        except Exception:
            pass

    def verdict(self) -> str:
        statuses = list(self.latest.values())
        if not statuses:
            return "none"
        if any(s in (401, 403) for s in statuses):
            return "refused"
        return "ok" if all(s == 200 for s in statuses) else "other"

    def accepts(self) -> bool:
        """A 200 auth call, or none at all after AUTH_SILENT_RELOADS reloads (the page did not make them); a 401/403 never."""
        verdict = self.verdict()
        return verdict == "ok" or (verdict == "none" and self.reloads >= AUTH_SILENT_RELOADS)

    def nudge(self) -> None:
        """Reload once in a while so the page makes its start-up auth calls again (a GET of the same page; nothing typed)."""
        now = self.clock()
        if self._reloaded_at is not None and now - self._reloaded_at < AUTH_RELOAD_SECONDS:
            return
        self._reloaded_at = now
        self.reloads += 1
        try:
            self.page.reload(wait_until="domcontentloaded", timeout=30_000)
        except Exception:
            pass


BACKOFFICE_RETURN_STABLE = 2  # polls (about 1 s apart) signed in outside /backoffice before the window is sent back
BACKOFFICE_RETURN_SECONDS = 20.0  # at most one such navigation this often


class _BackOfficeReturn:
    """Owner report 2026-12-18 (CO-0906): after SSO + MFA in a fresh window the app lands on /dashboard, and the wait needs a
    BackOffice page. Once the page reads as signed in outside /backoffice on consecutive polls, the SAME tab is sent to the run's
    own start URL (a GET of the exact production Tenant Management address, as the first ``page.goto``). Nothing is typed or
    clicked; a page in the sign-in flow is never left (``production_probe.signed_in_outside_backoffice``)."""

    def __init__(self, page: Any, url: str, clock: Any = monotonic) -> None:
        self.page, self.url, self.clock = page, url, clock
        self.run, self.sent = 0, 0
        self._sent_at: float | None = None

    def see(self, path: str, snapshot: Any) -> None:
        if not production_probe.signed_in_outside_backoffice(path, snapshot):
            self.run = 0
            return
        self.run += 1
        now = self.clock()
        if self.run < BACKOFFICE_RETURN_STABLE or (self._sent_at is not None and now - self._sent_at < BACKOFFICE_RETURN_SECONDS):
            return
        self._sent_at, self.run = now, 0
        self.sent += 1
        try:
            self.page.goto(self.url, wait_until="domcontentloaded", timeout=30_000)
        except Exception:
            pass  # the wait keeps polling; the owner can still open Tenant Management by hand


def _backoffice_signed_in_poll(page: Any, watch: _BackOfficeAuthWatch, back: _BackOfficeReturn | None = None) -> Any:
    """``wait_for_login``'s poll: the page's sign-in snapshot, counted only while its own auth calls answered 200. With ``back``,
    a signed-in page outside BackOffice (the app's /dashboard after SSO) is sent to Tenant Management."""
    def poll() -> tuple[str, Any]:
        path, snapshot = _probe_snapshot(page)
        if not production_probe.is_authenticated(path, snapshot):
            if back is not None:
                back.see(path, snapshot)
            return path, snapshot
        if watch.accepts():
            return path, snapshot
        if watch.verdict() != "other":
            watch.nudge()  # "none": no auth call seen yet; "refused": an expired session, the reload shows the sign-in page
        return path, None
    return poll


def _backoffice_signed_in(page: Any, watch: _BackOfficeAuthWatch, timeout_seconds: float, say: Any = print,
                         back: _BackOfficeReturn | None = None) -> bool:
    """Signed in on 3 consecutive polls AND the page's own auth calls answered 200 (or it made none; bounded wait)."""
    return (production_probe.wait_for_login(_backoffice_signed_in_poll(page, watch, back), timeout_seconds, say=say)
            and production_probe.is_authenticated(*_probe_snapshot(page)) and watch.accepts())


def _probe_attach(playwright: Any, tab: _AutomationTab) -> tuple[Any, Any]:
    """Attach over CDP and return this run's own tab (matched by target id) as the one page used for everything."""
    browser = playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{tab.port}")
    context = browser.contexts[0] if browser.contexts else browser.new_context()
    target_id = tab.current_target_id()
    matches = [page for page in context.pages
               if target_id is not None and _page_target_id(context, page) == target_id]
    if len(matches) != 1:
        try:
            browser.close()
        except Exception:
            pass
        raise RuntimeError("production_probe_page_unavailable")
    return browser, matches[0]


def _probe_report_base() -> Path:
    return state_file(Path(__file__).resolve().parents[1] / "integration" / "production_probe_state.json").parent


def _probe_line(result: str) -> str:
    return json.dumps({"result": result, "production_write": "not_performed"}, separators=(",", ":"))


def run_production_probe(environ: Any | None = None, now: datetime | None = None,
                         wait_seconds: float = MAX_WAIT_SECONDS, report_base: Path | None = None) -> str:
    """One attended, READ-ONLY BackOffice production probe (owner decision D4, 2026-10-16). Returns the printed line.

    Gate: SURFACE_ONBOARDING_PRODUCTION_PROBE=1 and a valid SURFACE_ONBOARDING_PRODUCTION_PROBE_REF, plus the exact
    production origin. It opens the dedicated profile backoffice-production-automation, waits for the human to sign
    in with MFA (nothing is typed), then reads page titles, URL paths, create-form control metadata (nothing filled
    or submitted), Search/Edit presence, and API call names. Every non-read request is aborted. It never builds a
    production RunTarget and never calls the create path.
    """
    environ = os.environ if environ is None else environ
    now = now or datetime.now(timezone.utc)
    try:
        reference = production_probe.probe_gate(environ)
        target = production_probe.probe_target()
        url = production_probe.start_url(target)
    except production_probe.ProbeRefused as refused:
        return _probe_line(refused.code)
    except ValueError as error:
        return _probe_line(str(error))
    try:
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError:
        return _probe_line("playwright_runtime_unavailable")
    collected: dict[str, Any] | None = None
    result = "production_probe_complete"
    with sync_playwright() as playwright:
        try:
            tab = _open_automation_tab(playwright, url, target)
        except RuntimeError as error:
            return _probe_line(str(error))
        browser = None
        try:
            try:
                browser, page = _probe_attach(playwright, tab)
                # The same visible tab is navigated (a GET to the exact production origin) and used for everything.
                page.goto(url, wait_until="domcontentloaded", timeout=30_000)
                page.bring_to_front()
                print("Sign in with SSO and MFA in the window titled app.pentera.io; waiting up to 15 minutes", flush=True)
                if not _probe_wait_for_login(page, wait_seconds)                         or not production_probe.is_authenticated(*_probe_snapshot(page)):
                    result = "production_probe_login_timeout"
                else:
                    guard = production_probe.RequestGuard()
                    guard.install(page)
                    collected = production_probe.collect(page, guard, production_probe.ClickLog(),
                                                         dev_labels=PROBE_DEV_LABELS, dev_names=PROBE_DEV_NAMES)
            except production_probe.ProbeRefused as refused:
                result = refused.code
            except Exception:
                result = "production_probe_page_unavailable"
        finally:
            try:
                if browser is not None:
                    browser.close()
            except Exception:
                pass
            _release_automation_tab(tab)
            _finish_production_window(tab)  # kept up to 8 h (owner decision 2026-10-29), else closed
    report = production_probe.build_report(reference, now, result, collected)
    try:
        path = production_probe.write_report(report_base or _probe_report_base(), report, now)
    except (production_probe.ProbeRefused, OSError):
        return _probe_line("production_probe_report_unavailable")
    return production_probe.summary_line(report, path)


# --- Production CE-only DRY RUN (docs/42 section 6.2, docs/48 section 5 step 5) ----------------------------------
# Opens the real production Add Account form for ONE CE-only New CO, types the intended values, READS the advanced
# controls, verifies every control by reading it back and Cancels. It never clicks Confirm/Submit/Save, has no create
# path (click_confirm raises NotImplementedError) and writes only a redacted record (names and pass/fail).
# Locked by PRODUCTION_DRY_RUN_SUPPORTED (False): while it is False there is no Salesforce read, no browser, no network.
PDR_ENV_ISSUED = "SURFACE_ONBOARDING_PRODUCTION_APPROVAL_ISSUED"
PDR_ENV_EXPIRES = "SURFACE_ONBOARDING_PRODUCTION_APPROVAL_EXPIRES"
PDR_FORM_POLLS = 20
PDR_FORM_POLL_MS = 250
PDR_CLONE_MAX_AGE_FOREVER = timedelta(days=3650)  # the gate (production_create) enforces the 6 h limit itself
PDR_STAMP = "%Y-%m-%dT%H:%M:%SZ"


def _pdr_line(result: str, **extra: Any) -> str:
    return json.dumps({"result": result, **extra, "production_write": "not_performed",
                       "salesforce_writeback": "not_performed"}, separators=(",", ":"))


def _pdr_reason(value: object, default: str = "unexpected_error") -> str:
    """A reason code from the fixed enum only; anything else (exception text included) is ``unexpected_error``."""
    text = value.replace(":", "_") if isinstance(value, str) else ""
    return production_dry_run.known_reason(text)


def _pdr_records_parent() -> Path:
    from integration.onboarding import state_paths

    if state_paths.vm_mode():  # the VM holds the pushed records inside the current snapshot, not in the bare state folder
        current = state_paths.snapshot_current_dir(resolve=True)
        if current is not None:
            return current
    folder = state_paths.state_dir()
    return folder if folder is not None else Path(__file__).resolve().parents[1]


def _pdr_approval_path() -> Path:
    return state_file(Path(__file__).resolve().parents[1] / "integration" / production_approval.STATE_FILE_NAME)


# --- Production reads through the page's OWN table request (docs/48 note 2026-10-18) ---------------------------------
# The cookie-only in-page ``fetch`` was refuted live: after a human SSO+MFA sign-in both getAllDetailedAccounts searches
# answered 401, because the page authenticates with an in-page session token header. So nothing production is fetched by
# the runner. The PAGE sends its own table request (its own headers and token, never read or logged); a page route
# rewrites ONLY the ``tableServerData`` JSON body (production_probe.table_rewrite_fields) and hands the request on with
# ``route.fallback`` so the request guard judges the REWRITTEN body; the page's own reply is parsed in Python.
PDR_TABLE_ROUTE = re.compile(re.escape(production_probe.PRODUCTION_ORIGIN + production_probe.TABLE_READ_PATH) + r"(?:\?.*)?$")
PDR_NAVIGATE_URL = production_probe.PRODUCTION_ORIGIN + production_probe.PROBE_START_PATH
# No projection is ever sent (live 2026-10-18: a dotted projection made the server drop the compared paths). Rows come back
# FULL; ``production_dry_run.search_reply`` / ``production_contract.readback_reply`` pick the needed fields in Python and keep
# nothing else.
PDR_SESSION_CHECK_VALUE = "session-check"  # matches no tenant: the session check reads (almost) no rows
PDR_IN_APP_TRIGGERS = ("in_app", "in_app_dispatch")


def _is_pdr_table_response(response: Any) -> bool:
    """Exactly the table POST on the production origin; anything else is ignored."""
    try:
        return (response.request.method == "POST"
                and production_probe.url_origin(response.url) == production_probe.PRODUCTION_ORIGIN
                and production_probe.url_path(response.url) == production_probe.TABLE_READ_PATH)
    except Exception:
        return False


def _is_rewritten_read(request: Any, fields: dict[str, Any], drops: Any) -> bool:
    """True only when the request body the page sent carries the rewritten fields and none of the dropped keys.

    A reply counts only for a request whose body really is the rewritten one (search value, unique_fields override, no
    projection); identity alone would also trust a request whose rewrite was never applied.
    """
    try:
        server = json.loads(request.post_data or "")["tableServerData"]
    except Exception:
        return False
    return (isinstance(server, dict) and all(server.get(key) == value for key, value in fields.items())
            and not any(key in server for key in drops))


class ProductionPageReader:
    """Read-only production reads, all through requests the PAGE sends itself (no fetch or
    other script is run in the page; the only evaluation is the read-only ``closest()`` that classifies the sort header).

    ``table`` triggers the page's own table request, rewrites only its body and returns ``(status, parsed body)`` or
    ``(None, None)`` (fail closed) when the rewrite did not happen or no reply arrived. Passive ``response`` events keep
    only the STATUS of the page's own getAuthorities / accountInfo calls (a refusal is sticky) and the demo-domain list
    the page itself fetched (parsed right after each trigger, kept in memory only, never logged). The first read of a
    document reloads it (so the page's start-up calls are observed); later reads use the in-app column sort, which only
    re-sorts the table. With the Add Account form open a reload would destroy it, so only a DISPATCHED click on the sort
    header is used and nothing else (no reload, no navigation).
    """

    def __init__(self, page: Any, *, in_app: bool = True, click_log: Any = None) -> None:
        self.page, self.in_app, self.click_log = page, in_app, click_log
        self.observed: dict[str, int] = {}
        self._demo_response: Any = None
        self._demo: tuple[int | None, Any] = (None, None)
        self._loaded = False
        # Stages of the LAST table read, names and pass/fail only (live 2026-10-18 dry run #3: a form-open read failed
        # with no clue where); recorded with a session refusal, never a value, a body or a header.
        self.last_read: dict[str, str] = {}
        try:
            page.on("response", self._on_response)
        except Exception:
            pass  # no passive signals: the session still rests on the table status, the demo list becomes unavailable

    def _on_response(self, response: Any) -> None:
        """Status only. Never reads a header or a body here."""
        try:
            if str(response.request.method).upper() != "GET":
                return
            url, status = str(response.url), response.status
            if production_probe.url_origin(url) != production_probe.PRODUCTION_ORIGIN:
                return
            path = production_probe.url_path(url)
            if path in production_dry_run.PASSIVE_SESSION_PATHS and type(status) is int:
                if self.observed.get(path) not in (401, 403):  # a refusal is never erased by a later 200
                    self.observed[path] = status
            elif path == production_dry_run.DEMO_DOMAINS_PATH:
                self._demo_response = response
        except Exception:
            pass

    def _digest_demo(self) -> None:
        response, self._demo_response = self._demo_response, None
        if response is None:
            return
        status: Any = None
        try:
            status = response.status
            self._demo = (status, response.json() if status == 200 else None)
        except Exception:
            self._demo = (status if type(status) is int else None, None)

    def _triggers(self, form_open: bool) -> list[tuple[str, int]]:
        if form_open:
            return []  # owner decision 2026-10-18: never a read with the form open (``table`` refuses it first)
        triggers = [("in_app", SEARCH_IN_APP_TIMEOUT_MS)] if (self.in_app and self._loaded and SEARCH_IN_APP_TRIGGER) else []
        triggers.append(("reload", SEARCH_RESPONSE_TIMEOUT_MS))
        triggers.extend(("navigate", SEARCH_RESPONSE_TIMEOUT_MS) for _ in range(SEARCH_RELOAD_RETRIES))
        return triggers

    def _click_header(self, header: Any) -> None:
        if not _sort_header_still_outside(header):
            raise RuntimeError("sort_header_changed")  # the classified element changed: nothing is clicked
        if self.click_log is not None:
            self.click_log.click(production_dry_run.CLICK_SORT_HEADER, header, "sort_table_header", timeout=FIELD_TIMEOUT_MS)
        else:
            header.click(timeout=FIELD_TIMEOUT_MS)

    def table(self, value: str, *, form_open: bool = False,
              mode: str = production_probe.REWRITE_STRICT) -> tuple[int | None, Any]:
        """One read-only table search for ``value`` through the page's own request; ``(status, JSON body | None)``.

        ``(None, None)``: nothing was rewritten, no reply arrived in time, or the value is invalid. A status that is not
        2xx (401 and 403 included) comes back with no body. ``mode`` is strict (name + domain override, the page's own
        projection removed, validated with the strict grammar) for every read except the readback diagnostic variant A.
        """
        if form_open:
            # Owner decision 2026-10-18 (live dry runs #3/#4: no sort header is ever found, so nothing can trigger the
            # page's own read behind the open form): no read runs while the Add Account form is open. Fail closed.
            self.last_read = {"form_open_read_refused": "fail"}
            return None, None
        try:
            fields = production_probe.table_rewrite_fields(value, mode)
            drops = production_probe.table_rewrite_drops(mode)
        except ValueError:
            return None, None
        strict = mode == production_probe.REWRITE_STRICT
        rewritten: list[Any] = []
        stages: dict[str, str] = {}
        self.last_read = stages
        routed: list[bool] = []

        def rewrite(route: Any) -> None:
            try:
                request = route.request
                if request.method != "POST":
                    route.fallback()
                    return
                routed.append(True)
                body = json.loads(request.post_data or "")
                body["tableServerData"].update(fields)
                for key in drops:
                    body["tableServerData"].pop(key, None)
                text = json.dumps(body)
                if production_probe.read_body_problem(text, strict=strict) is not None:
                    route.fallback()  # unchanged: the guard aborts it and the missing rewrite fails the read closed
                    return
                route.fallback(post_data=text)  # fallback, not continue_: the request guard must see the rewritten body
                rewritten.append(request)  # only a rewrite that was handed on counts (review fix 2026-10-18)
            except Exception:
                route.fallback()  # unchanged and NOT recorded: the missing rewrite fails the read closed

        try:
            self.page.route(PDR_TABLE_ROUTE, rewrite)
        except Exception:
            return None, None
        response: Any = None
        try:
            for kind, timeout in self._triggers(form_open):
                header = None
                stages[f"trigger_{kind}"] = "pass"
                if kind in PDR_IN_APP_TRIGGERS:
                    header = _in_app_sort_header(self.page)
                    stages["header_found"] = "pass" if header is not None else "fail"
                    if header is None:
                        continue
                elif kind == "navigate":  # retire the hung document first (2026-10-06 live finding in the Dev runner)
                    try:
                        self.page.goto("about:blank", wait_until="domcontentloaded", timeout=FIELD_TIMEOUT_MS)
                    except Exception:
                        pass
                rewritten.clear()  # only this attempt's request counts
                routed.clear()
                try:
                    with self.page.expect_response(lambda r: _is_pdr_table_response(r)
                                                   and any(r.request is q and _is_rewritten_read(q, fields, drops)
                                                           for q in rewritten), timeout=timeout) as info:
                        if kind == "in_app":
                            self._click_header(header)
                        elif kind == "in_app_dispatch":
                            if not _sort_header_still_outside(header):
                                raise RuntimeError("sort_header_changed")  # fail closed: nothing is dispatched
                            header.dispatch_event("click")  # reaches the table behind the open form; clicks nothing else
                        elif kind == "reload":
                            self.page.reload(wait_until="domcontentloaded")
                        else:
                            self.page.goto(PDR_NAVIGATE_URL, wait_until="domcontentloaded", timeout=timeout)
                        if kind in PDR_IN_APP_TRIGGERS:
                            stages["trigger_sent"] = "pass"  # the click/dispatch call returned (not: that it did anything)
                    response = info.value
                    if kind in ("reload", "navigate"):
                        self._loaded = True
                    break
                except Exception as exc:
                    if kind in PDR_IN_APP_TRIGGERS:
                        continue  # no table request from the sort: fall back to the reload (never with the form open)
                    if kind == "reload" and "Timeout" in type(exc).__name__ + str(exc)[:80]:
                        continue
                    break
        finally:
            try:
                self.page.unroute(PDR_TABLE_ROUTE, rewrite)
            except Exception:
                pass
            if stages.get("header_found") != "fail" or "trigger_sent" in stages:
                stages["request_routed"] = "pass" if routed else "fail"
                stages["rewritten"] = "pass" if rewritten else "fail"
                try:
                    matched = any(_is_rewritten_read(q, fields, drops) for q in rewritten)
                except Exception:
                    matched = False
                stages["body_matched"] = "pass" if matched else "fail"
                stages["reply"] = "pass" if response is not None else "fail"
                code = getattr(response, "status", None)
                stages["status_2xx"] = "pass" if type(code) is int and 200 <= code < 300 else "fail"
        self._digest_demo()
        status = getattr(response, "status", None)
        if response is None or not rewritten or type(status) is not int:
            return None, None
        if not 200 <= status < 300:
            return status, None
        try:
            return status, response.json()
        except Exception:
            return status, None

    def search(self, value: str, *, form_open: bool = False) -> dict[str, Any]:
        status, body = self.table(value, form_open=form_open)
        return production_dry_run.search_reply(status, body)

    def readback(self, value: str, *, mode: str = production_probe.REWRITE_STRICT) -> dict[str, Any]:
        status, body = self.table(value, mode=mode)
        return production_contract.readback_reply(status, body)

    def readback_diagnostic(self, value: str) -> dict[str, dict[str, Any]]:
        """Readback probe class ONLY (docs/53 note 2026-10-18): variant A, one reload.

        A keeps the page's own unique_fields and sends no projection. A read that did not happen is the status-0 reply
        (unavailable). Variant B is the strict ``readback`` (override, no projection) the caller already did.
        """
        return {"A": self.readback(value, mode=production_probe.REWRITE_PAGE_UNIQUE)}

    def session_problem(self, *, form_open: bool = False) -> str | None:
        """Signed in? From the page's own table reply status plus the statuses of its own start-up calls; nothing else."""
        status, _body = self.table(PDR_SESSION_CHECK_VALUE, form_open=form_open)
        return production_dry_run.session_verdict(status, dict(self.observed))

    def demo_reply(self, domains: Any) -> dict[str, Any]:
        """The demo-domain verdict input from the list the page fetched itself, else status 0 (unavailable, fail closed)."""
        status, body = self._demo
        return production_dry_run.demo_reply(status, body, domains)


def _pdr_reader(page: Any, *, in_app: bool | None = None, click_log: Any = None) -> ProductionPageReader:
    """The one reader of ``page`` (created on first use); ``in_app`` / ``click_log`` update it when given."""
    reader = getattr(page, "_pdr_reader", None)
    if not isinstance(reader, ProductionPageReader):
        reader = ProductionPageReader(page)
        try:
            page._pdr_reader = reader
        except Exception:
            pass
    if in_app is not None:
        reader.in_app = in_app
    if click_log is not None:
        reader.click_log = click_log
    return reader


def _pdr_session_stage_fields(page: Any) -> dict[str, str]:
    """Live 2026-10-19: the stages of the reader's last table read plus the page's own start-up statuses, as
    ``session.*`` pass/fail names for a session refusal record (never a value, a body, a header or a status number)."""
    reader = _pdr_reader(page)
    out = {f"session.{k}": v for k, v in (reader.last_read or {}).items() if isinstance(k, str) and v in ("pass", "fail")}
    for path, status in dict(reader.observed).items():
        name = str(path).rstrip("/").rsplit("/", 1)[-1]
        out[f"session.observed_{name}"] = "pass" if status == 200 else "fail"
    return out


def _pdr_session_problem(page: Any, *, form_open: bool = False) -> str | None:
    """docs/48 note 2026-10-18: signed in, from the page's OWN traffic and status codes only; fail closed otherwise."""
    return _pdr_reader(page).session_problem(form_open=form_open)


def _pdr_duplicate_problem(page: Any, tenant_name: str, domains: tuple[str, ...]) -> str | None:
    """docs/48 section 2: name and domain searches through the page's own table request, plus the demo-domain list."""
    reader = _pdr_reader(page)
    replies = [reader.search(value) for value in (tenant_name, *domains)]
    return production_dry_run.duplicate_verdict(replies, reader.demo_reply(domains), tenant_name, domains)


def case3_domain_problem(source: Any) -> str | None:
    """The Case 3 and Surface-only domain rule of the production create, shared by the run and the dashboard's readiness list.

    Owner go 2026-11-02 (CO-0757): alternate domains are typed into the production form (the roots the Dev runner already
    typed and verified on Leonardo Development), read back before Confirm, sent as the ``alternateDomains`` list and
    searched by the duplicate checks. Subdomains are still refused: that control is not proven on production yet."""
    return "case3_subdomains_not_supported" if source.subdomains else None


def _pdr_plan(route: str, source: Any, run_day: date) -> dict[str, Any]:
    """The Dev fill plan for a production dry run of ``route`` (CE-only, or Case 3 from the owner's 2026-10-20 decision).

    Case 3 refuses alternate domains and subdomains explicitly (CO-0800 lists none; the production fill does not type them),
    starts the licence on the run day and ends it on the subscription end (``case3_license_dates``).
    """
    if route == CASE3_ENGINE:
        problem = case3_domain_problem(source)
        if problem:
            raise production_dry_run.MappingError(problem)
        return build_case3_fill(source, run_day)
    if route == SURFACE_ENGINE:  # the live create only (owner request 2026-12-30, CO-0920): the same domain rule and dates
        problem = case3_domain_problem(source)
        if problem:
            raise production_dry_run.MappingError(problem)
        return build_surface_only_fill(source, run_day)
    return build_ce_only_fill(source, source.subscription_start)


def ce_only_sibling_names(source: Any) -> tuple[str, ...]:
    """The names an existing CE-only tenant of this Surface-only customer would carry. Such a customer needs a decision (add Surface to
    that tenant, or a second tenant), so a live one stops the create. Case 3 finds it by its CE email domain; Surface-only has none."""
    account = getattr(source, "account_name", None) or source.tenant_name
    return tuple(dict.fromkeys((ce_only_names(account).tenant_name, source.tenant_name + production_contract.NAME_SUFFIX)))


def _pdr_clone_facts(source: Any, now: datetime, route: str = CE_ENGINE) -> dict[str, Any]:
    """Facts from the production-clone snapshot (Redash, read only): captured time, usable, duplicate, live paid count.

    The duplicate check covers every domain the route brings: the CE email domain for CE-only; the main domain, the CE
    email domain and every alternate domain for Case 3 (2026-11-02); the main and every alternate domain for Surface-only."""
    from integration.onboarding import leonardo_inventory as inventory

    facts: dict[str, Any] = {"collected_at": None, "clone_matches": False, "duplicate_found": False,
                             "live_paid_tenant_count": 0}
    try:
        payload = inventory.load_latest(clone_root(), "prod-clone", max_age=PDR_CLONE_MAX_AGE_FOREVER, now=now)
        facts["collected_at"] = datetime.strptime(payload["captured_at"], PDR_STAMP).replace(tzinfo=timezone.utc)
    except (inventory.InventoryError, KeyError, ValueError, TypeError, OSError):
        return facts
    # Surface-only: the alternates are named here, not as ``extra_lookups`` of the route, which would also change Dev runs.
    domains = _co_domains(ROUTES[route], source) + (tuple(source.alternate_domains) if route == SURFACE_ENGINE else ())
    gate = inventory.production_duplicate_gate(clone_root(), source.tenant_name, domains, now=now,
                                               max_age=PDR_CLONE_MAX_AGE_FOREVER)
    facts["duplicate_found"] = (gate["result"] == "duplicate_production_clone_match"
                                or (route == SURFACE_ENGINE and inventory.live_tenant_named(payload, ce_only_sibling_names(source))))
    facts["clone_matches"] = gate["result"] in ("production_clone_no_match", "duplicate_production_clone_match")
    name = " ".join(source.tenant_name.casefold().split())
    from integration.onboarding import production_create_live as _live

    facts["control"] = _live.clone_search_control(payload.get("tenants") or ())
    facts["live_paid_tenant_count"] = sum(
        1 for tenant in payload.get("tenants") or ()
        if isinstance(tenant, dict) and " ".join(str(tenant.get("account_name") or "").casefold().split()) == name
        and inventory.is_live_paid_tenant(tenant))
    return facts


def _pdr_finish_line(result: Any) -> str:
    """The one printed line for a run() result: a reason from the fixed enum, a record file name, no free text."""
    name = result.record_path.name if result.record_path else None
    passed = result.outcome == production_create.OUTCOME_DRY_RUN
    line = _pdr_line("dry_run_passed" if passed else _pdr_reason(result.reason or "unexpected_error"),
                     outcome=result.outcome, record=name, record_error=result.record_error)
    return line if production_dry_run.line_problem(line) is None else _pdr_line("dry_run_line_not_redacted")


def _pdr_end_problem(inputs: Any, environ: Any, moment: datetime) -> str | None:
    """Re-judge the time-bound gates with a fresh clock after the login wait and the form work."""
    try:
        production_dry_run_target(environ, moment)
    except ProductionLocked as locked:
        return "approval_expired_during_run" if locked.reason == "production_approval_expired" else "production_locked_during_run"
    except ValueError:
        return "production_locked_during_run"
    problem = production_approval.check(inputs.approval_path, inputs.approval_ref, inputs.co_reference, inputs.route,
                                        inputs.source_revision_now, moment)
    if problem == "approval_expired":
        return "approval_expired_during_run"
    if problem is not None:
        return problem
    collected = inputs.clone_collected_at
    if (not isinstance(collected, datetime) or moment.tzinfo is None
            or moment - collected > production_create.CLONE_MAX_AGE or moment < collected):
        return "clone_stale_during_run"
    return None


def _pdr_click_confirm(_inputs: Any) -> Any:
    """The real create click is NOT implemented in the dry-run task: a separate, owner-approved change."""
    raise NotImplementedError("production_confirm_not_implemented")


def _pdr_read_back(_inputs: Any) -> Any:
    raise NotImplementedError("production_readback_not_implemented")


def _pdr_read_form(page: Any, polls: int = PDR_FORM_POLLS) -> dict[str, Any] | None:
    for _poll in range(polls):
        try:
            form = production_probe.sanitize_form(page.evaluate(production_probe.FORM_JS))
        except Exception:
            form = None
        if form and form["fields"]:
            return form
        page.wait_for_timeout(PDR_FORM_POLL_MS)
    return None


def _pdr_open_form(page: Any, clicks: Any) -> dict[str, Any] | None:
    """Click the one button whose exact visible text is "Add Account" (exactly one match) and read the form.

    No other label is ever clicked: a generic label could hit another control.
    """
    found = page.get_by_role("button", name=production_dry_run.CREATE_LABEL, exact=True)
    if production_probe._count(found) != 1:
        return None
    clicks.click(production_dry_run.CLICK_OPEN_CREATE_FORM, found.first, production_dry_run.CREATE_LABEL,
                 timeout=FIELD_TIMEOUT_MS)
    return _pdr_read_form(page)


def _pdr_form_closed(page: Any) -> bool:
    """True only when the form is gone, the page is still Tenant Management and "Add Account" is visible again.

    A navigation, a crash or an unreadable page is NOT closed.
    """
    try:
        form = production_probe.sanitize_form(page.evaluate(production_probe.FORM_JS))
        if form and form["fields"]:
            return False
        if production_probe.url_path(page.url).casefold() != production_probe.PROBE_START_PATH.casefold():
            return False
        add = page.get_by_role("button", name=production_dry_run.CREATE_LABEL, exact=True)
        return production_probe._count(add) == 1 and bool(add.first.is_visible())
    except Exception:
        return False


def _pdr_close_form(page: Any, clicks: Any) -> bool:
    """Cancel (its own button), then Escape, verifying after each that the form is really gone. Never Confirm."""
    for attempt in ("cancel", "escape"):
        try:
            if attempt == "cancel":
                cancel = page.get_by_role("button", name="Cancel", exact=True)
                if production_probe._count(cancel) != 1:
                    continue
                clicks.click(production_dry_run.CLICK_CANCEL_CREATE_FORM, cancel.first, "Cancel", timeout=FIELD_TIMEOUT_MS)
            else:
                page.keyboard.press("Escape")
        except Exception:
            continue
        for _poll in range(PDR_FORM_POLLS):
            if _pdr_form_closed(page):
                return True
            page.wait_for_timeout(100)
    return False


def _pdr_text(page: Any, label: str) -> Any | None:
    """The one control whose label matches (whitespace tolerant, otherwise exact), else None."""
    try:
        control = page.get_by_label(production_dry_run.label_regex(label))
        return control if control.count() == 1 else None
    except Exception:
        return None


def _pdr_advanced_text(page: Any, label: str) -> Any | None:
    """The one Advanced-options input with ``label`` (Maximum scan Duration), else None.

    Dev's proven lookup (live probe 2026-09-29): the accessible label first, then the label of the enclosing
    ``.MuiFormControl-root`` (the number input has no name, id or data-am). Exactly one match; never a click, never forced.
    """
    control = _pdr_text(page, label)
    if control is not None:
        return control
    try:
        escaped = label.replace("\\", "\\\\").replace('"', '\\"')
        found = page.locator(f'.MuiFormControl-root:has(> label:text-is("{escaped}")) input:not([type=hidden])')
        return found if found.count() == 1 else None
    except Exception:
        return None


def _pdr_advanced_text_value(page: Any, label: str) -> str | None:
    control = _pdr_advanced_text(page, label)
    try:
        value = control.first.input_value() if control is not None else None
    except Exception:
        return None
    return value if isinstance(value, str) else None


def _pdr_learn_and_set_advanced_texts(page: Any, intended: Any, extras: dict[str, Any]) -> None:
    """Surface plans only: read the Maximum scan Duration default, set the planned value, read it back (nothing is submitted).

    The findings go to ``extras["observations"]`` as names and short tokens only. A missing, disabled or unreadable control
    refuses with ``max_scan_duration_control_absent`` (that refusal is the finding); a value that does not stick refuses with
    ``fill_value_mismatch``. The caller cancels the form in every case."""
    refusal = production_create.FormRefusal
    notes = extras.setdefault("observations", {})
    for label, expected in intended.advanced_texts:
        control = _pdr_advanced_text(page, label)
        if control is None:
            notes["max_scan_duration_control"] = "absent"
            raise refusal("max_scan_duration_control_absent")
        try:
            if not control.first.is_enabled():
                notes["max_scan_duration_control"] = "disabled"
                raise refusal("max_scan_duration_control_absent")
            default = control.first.input_value()
            notes["max_scan_duration_default"] = default if isinstance(default, str) and re.fullmatch(r"[0-9]{1,6}", default) \
                else "unreadable"
            control.first.fill(expected, timeout=FIELD_TIMEOUT_MS)
            actual = control.first.input_value()
        except production_create.FormRefusal:
            raise
        except Exception:
            notes["max_scan_duration_control"] = "unreadable"
            raise refusal("max_scan_duration_control_absent") from None
        if actual != expected:
            notes["max_scan_duration_control"] = "present"
            raise refusal("fill_value_mismatch")
        notes["max_scan_duration_control"] = "present"


def _pdr_checkbox(page: Any, key: str) -> Any | None:
    if key == "scan_now":
        found = _pdr_text(page, production_dry_run.SCAN_NOW_LABEL)
        return found if found is not None else _locate_checkbox(page, key)
    return _locate_checkbox(page, key)


def _pdr_set_toggle(page: Any, clicks: Any, key: str, target: bool) -> bool:
    """Set one toggle by a plain click. False when the control is missing; FormRefusal(toggle_click_failed) when the
    click cannot be made safely: no forced click ever, and the element at the toggle's centre must be the toggle (or
    its own label) before it is clicked."""
    def failed(stage: str) -> Exception:  # the record names the stage that failed (a name only, no value)
        return production_create.FormRefusal("toggle_click_failed",
                                             {f"toggle.{key}": "fail", f"toggle.{key}.stage_{stage}": "fail"})

    control = _pdr_checkbox(page, key)
    if control is None:
        return False
    stage = "read"
    try:
        if control.first.is_checked() == target:
            return True
        # Live 2026-10-18: the hit test must run on the control as the click will see it (elementFromPoint finds nothing
        # outside the viewport, and the toggles sit below the fold of the long form), as the Confirm path already does.
        stage = "scroll"
        control.first.scroll_into_view_if_needed(timeout=FIELD_TIMEOUT_MS)
        stage = "hit_test"
        if control.first.evaluate(production_dry_run.HIT_TEST_JS) is not True:
            raise failed(stage)
        stage = "click"
        clicks.click(production_dry_run.CLICK_SET_TOGGLE, control.first, key, timeout=TOGGLE_CLICK_TIMEOUT_MS)
        stage = "state"
        for _poll in range(20):
            if control.first.is_checked() == target:
                return True
            page.wait_for_timeout(200)
    except production_dry_run.ClickRefused:
        raise
    except production_create.FormRefusal:
        raise
    except Exception:
        raise failed(stage) from None
    raise failed(stage)


def _pdr_select_by_name(page: Any, name: str, option: str) -> tuple[str | None, str]:
    """Select one option of the exact-name <select>; (failure code | None, option text actually targeted)."""
    try:
        control = page.locator(f'select[name="{name}"]')
        if control.count() != 1 or not control.first.is_enabled():
            return "fill_form_schema_unavailable", option
        target = option
        if name == "accountCountry":
            labels = [t for t in control.first.locator("option").all_text_contents() if isinstance(t, str)]
            target = (country_option_label(labels, option) if labels else None) or option
        control.first.select_option(label=target, timeout=FIELD_TIMEOUT_MS)
        if _selected_option_text(control.first) != target:
            return "fill_value_mismatch", target
        return None, target
    except Exception:
        return "fill_form_schema_unavailable", option


def _pdr_read_selected(page: Any, name: str) -> str | None:
    try:
        control = page.locator(f'select[name="{name}"]')
        return _selected_option_text(control.first) if control.count() == 1 else None
    except Exception:
        return None


def _pdr_input_value(page: Any, label: str) -> str | None:
    control = _pdr_text(page, label)
    try:
        value = control.first.input_value() if control is not None else None
    except Exception:
        return None
    return value if isinstance(value, str) else None


def _pdr_read_checked(page: Any, key: str) -> bool | None:
    control = _pdr_checkbox(page, key)
    try:
        return None if control is None else bool(control.first.is_checked())
    except Exception:
        return None


def _pdr_read_advanced(page: Any, clicks: Any, targets: dict[str, bool], set_targets: bool = False) -> dict[str, Any]:
    """Expand the Advanced section if one exists, optionally SET each advanced control to its target, then READ them.

    Owner go 2026-10-18 (live CO-0798 dry run #2: production defaults three advanced switches ON, the CE-only target is
    OFF): with ``set_targets`` each present control in ``targets`` goes through ``_pdr_set_toggle`` (scroll, hit test,
    plain click, verified; never forced; FormRefusal toggle_click_failed with its stage otherwise). The informational
    SpyCloud control is never changed. The states are always read afterwards, so ``advanced_problem`` stays the gate.
    """
    first = production_dry_run.ADVANCED_NAMES[0]
    found = _locate_checkbox(page, first) is not None
    if not found:
        try:
            button = page.get_by_text(production_dry_run.ADVANCED_BUTTON_TEXT, exact=True)
            if button.count() >= 1:
                found = True
                clicks.click(production_dry_run.CLICK_EXPAND_ADVANCED, button.first,
                             production_dry_run.ADVANCED_BUTTON_TEXT, timeout=FIELD_TIMEOUT_MS)
                for _poll in range(ADVANCED_EXPAND_POLLS):
                    if _locate_checkbox(page, first) is not None:
                        break
                    page.wait_for_timeout(100)
        except production_dry_run.ClickRefused:
            raise
        except Exception:
            pass
    if set_targets:
        for name in production_dry_run.ADVANCED_NAMES:
            if name in targets and isinstance(targets[name], bool):
                _pdr_set_toggle(page, clicks, name, targets[name])  # absent: False, then read as absent -> refusal
    states: dict[str, Any] = {}
    for name in (*production_dry_run.ADVANCED_NAMES, *production_dry_run.INFO_ADVANCED_NAMES):
        control = _locate_checkbox(page, name)
        try:
            states[name] = None if control is None else bool(control.first.is_checked())
        except Exception:
            states[name] = None
    return production_dry_run.advanced_report(found, states, targets)


def _pdr_form_reads(page: Any, intended: Any, date_kept: Any) -> dict[str, Any]:
    """Read (never change) every verified control of the open form, in the shape ``production_dry_run.compare_reads`` takes."""
    reads = {
        "texts": {label: _pdr_input_value(page, label) for label, _v in intended.texts},
        "blanks": {label: _pdr_input_value(page, label) for label in intended.blanks},
        "selects": {name: _pdr_read_selected(page, name)
                    for name in (*(name for name, _o, _e in intended.selects), *getattr(intended, "unset_selects", ()))},
        "toggles": {key: _pdr_read_checked(page, key) for key, _t in intended.toggles},
        "dates": {key: bool(date_kept(page, key, value)) for key, value in intended.dates},
        "operator_empty": _verify_operator_account_empty(page) is None,
        "scan_now": _pdr_read_checked(page, "scan_now") if intended.scan_now is not None else None,
    }
    if intended.advanced_texts:  # Surface plans only: the CE-only read keeps its exact shape
        reads["advanced_texts"] = {label: _pdr_advanced_text_value(page, label) for label, _v in intended.advanced_texts}
    return reads


def _pdr_form_signature(form: Any) -> list[tuple[str, str, str, str]] | None:
    """The sanitized form's controls as sorted (name, label, type, data-am) tuples: no values, no secrets."""
    fields = form.get("fields") if isinstance(form, dict) else None
    if not isinstance(fields, list):
        return None
    return sorted((str(f.get("name", "")), str(f.get("label", "")), str(f.get("type", "")), str(f.get("data_am", "")))
                  for f in fields if isinstance(f, dict))


def _pdr_recheck_form(page: Any, intended: Any, date_kept: Any, overrides: Any, country_code: Any,
                      info_controls: Any = None, form_signature: Any = None) -> dict[str, str]:
    """Review fix 2026-10-18: the verification compare again, READ ONLY, on the form that is still open.

    Same reads and compare as the fill (``{key: pass | fail}``), plus the advanced controls against their targets (no click,
    no expand), the exact country code the form submits, the informational advanced controls (SpyCloud) exactly as they were
    at the fill, and the form schema (the fill's read-only schema check, and the same set of controls). Anything unreadable
    or different is a ``fail``.
    """
    fields = production_dry_run.compare_reads(intended, _pdr_form_reads(page, intended, date_kept),
                                              overrides if isinstance(overrides, dict) else None)
    states: dict[str, Any] = {}
    for name in (*production_dry_run.ADVANCED_NAMES, *production_dry_run.INFO_ADVANCED_NAMES):
        control = _locate_checkbox(page, name)
        try:
            states[name] = None if control is None else bool(control.first.is_checked())
        except Exception:
            states[name] = None
    report = production_dry_run.advanced_report(True, states, dict(intended.advanced_targets))
    fields["advanced_controls"] = "pass" if production_dry_run.advanced_problem(report) is None else "fail"
    fields["country_code"] = "pass" if country_code is not None and _pcr_selected_country_code(page) == country_code else "fail"
    seen = report["advanced_controls"]
    fields["spycloud_state"] = ("pass" if isinstance(info_controls, dict) and info_controls
                                and all(info_controls.get(n) is not None and seen.get(n) == info_controls.get(n)
                                        for n in production_dry_run.INFO_ADVANCED_NAMES) else "fail")
    try:
        after = production_probe.sanitize_form(page.evaluate(production_probe.FORM_JS))
        schema_ok = (production_dry_run.schema_problem(after, after_advanced=True) is None
                     and form_signature is not None and _pdr_form_signature(after) == form_signature)
    except Exception:
        schema_ok = False
    fields["form_schema"] = "pass" if schema_ok else "fail"
    return fields


def _pdr_fill_and_verify(page: Any, guard: Any, clicks: Any, intended: Any, extras: dict[str, Any],
                         fill_date: Any, date_kept: Any, keep_open: bool = False,
                         confirm_preflight: bool = False, form_state: dict[str, Any] | None = None) -> dict[str, str]:
    """Open the form, check its schema, fill, set and read the advanced controls, verify by read-back (no BackOffice read).

    Returns ``{field key: "pass" | "fail"}``; raises FormRefusal for a refusal with its own reason. The form is always
    cancelled (never confirmed) before this returns or raises; ``extras["form_cancelled"] = False`` when it did not close.
    ``keep_open`` (the live create only, docs/53) leaves the verified form open on SUCCESS for the one Confirm click; any
    refusal or error still cancels it.
    """
    refusal = production_create.FormRefusal
    verified_open = False
    try:
        form = _pdr_open_form(page, clicks)
        problem = production_dry_run.schema_problem(form)
        if problem:
            raise refusal(problem)
        for name, option, early in intended.selects:
            if early:
                failure, _target = _pdr_select_by_name(page, name, option)
                if failure:
                    raise refusal(failure)
        if intended.advanced_texts:  # Surface plans only (learn-only): does "Scan now" exist once an interval is chosen?
            extras.setdefault("observations", {})["scan_now_control"] = (
                "present" if _pdr_text(page, production_dry_run.SCAN_NOW_LABEL) is not None else "absent")
        if intended.scan_now is not None and not _pdr_set_toggle(page, clicks, "scan_now", intended.scan_now):
            raise refusal("fill_form_schema_unavailable")
        for key, target in intended.toggles:
            if not _pdr_set_toggle(page, clicks, key, target):
                raise refusal("fill_form_schema_unavailable")
        overrides: dict[str, str] = {}
        for name, option, early in intended.selects:
            if not early:
                failure, target = _pdr_select_by_name(page, name, option)
                if failure:
                    raise refusal(failure)
                overrides[name] = target
        for label, expected in intended.texts:
            control = _pdr_text(page, label)
            if control is None or not control.first.is_enabled():
                raise refusal("fill_form_schema_unavailable")
            control.first.fill(expected, timeout=FIELD_TIMEOUT_MS)
            if control.first.input_value() != expected:
                raise refusal("fill_value_mismatch")
        for key, value in intended.dates:
            if not fill_date(page, key, value):
                raise refusal("fill_form_schema_unavailable")
        extras.update(_pdr_read_advanced(page, clicks, dict(intended.advanced_targets), set_targets=True))
        if intended.advanced_texts:  # the Advanced section is open now: Maximum scan Duration (Surface plans only)
            _pdr_learn_and_set_advanced_texts(page, intended, extras)
        after = production_probe.sanitize_form(page.evaluate(production_probe.FORM_JS))
        problem = production_dry_run.schema_problem(after, after_advanced=True) or production_dry_run.advanced_problem(extras)
        if problem:
            raise refusal(problem)
        if form_state is not None:
            form_state["overrides"] = dict(overrides)
            # F1: what the live re-check must see again, exactly (informational controls feed the create payload)
            form_state["info_controls"] = {name: extras["advanced_controls"].get(name)
                                           for name in production_dry_run.INFO_ADVANCED_NAMES}
            form_state["form_signature"] = _pdr_form_signature(after)
        fields = production_dry_run.compare_reads(intended, _pdr_form_reads(page, intended, date_kept), overrides)
        # No BackOffice read here: the form is open (owner decision 2026-10-18). The session and duplicate reads ran with
        # the form closed right before it opened. A session lost since then makes the live create POST fail: recorded as
        # uncertain_submit (approval consumed, no readback), the CO blocked until the owner checks BackOffice by hand.
        if guard.blocked_api_writes():
            names = getattr(guard, "blocked_api_write_names", None)
            extras["blocked_requests"] = names() if callable(names) else []  # live dry run #5: name what was blocked
            raise refusal("write_request_blocked", fields)
        if confirm_preflight:  # locate / enabled / scroll / hit-test of Confirm, never clicked: a NOT_CLICKED shows up HERE first
            from integration.onboarding import production_create_live as _live

            problem = _live.confirm_preflight(page, locate=_locate_confirm_button, wait_enabled=_confirm_enabled)
            if problem:
                raise refusal(problem, fields)
        verified_open = keep_open is True
        return fields
    finally:
        if verified_open:
            pass
        elif production_dry_run.CLICK_OPEN_CREATE_FORM in clicks.kinds and not _pdr_close_form(page, clicks):
            extras["form_cancelled"] = False
            print("FORM LEFT OPEN: close the Add Account window in the production browser yourself (Cancel). "
                  "Nothing was submitted.", flush=True)
            raise production_create.FormRefusal("form_left_open")


# Owner decision 2026-10-29: the desktop production window (its own persisted profile, never the work Chrome and never the
# Development window) stays open between runs for at most PRODUCTION_WINDOW_KEEP, so a run inside that time reuses the
# BackOffice sign-in instead of asking for SSO and MFA again. The deadline is set when the run that LAUNCHED the window ends
# and is never extended by a reuse. Past it, at dashboard sign-out and at dashboard start the window is closed (close_production_window).
# A VM-started run keeps its brand-new temporary profile (persist=False): it never keeps or reuses anything.
PRODUCTION_WINDOW_KEEP = timedelta(hours=8)
PRODUCTION_KEEP_SUFFIX = ".keep-open-until"  # beside the profile folder, never inside it; holds one UTC time, no secret


def _production_keep_path(profile_dir: Path) -> Path:
    return profile_dir.with_name(profile_dir.name + PRODUCTION_KEEP_SUFFIX)


def production_window_deadline(profile_dir: Path) -> datetime | None:
    """The kept production window's closing time, or None (no file, unreadable, or not a UTC time)."""
    try:
        moment = datetime.fromisoformat(_production_keep_path(profile_dir).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    return moment if moment.tzinfo is not None and moment.utcoffset() == timedelta(0) else None


PRODUCTION_WINDOW_LOG_SUFFIX = ".window-log"  # beside the profile: one line per launch, reuse, keep or close; no secret
PRODUCTION_WINDOW_LOG_MAX_BYTES = 256 * 1024


def _log_production_window(profile_dir: Path, event: str, reason: str = "") -> None:
    """Append ``<UTC time> <event> <reason>`` (fixed words only) for the production window; never raises (owner request
    2026-10-30: the kept window from one CO-0831 click was gone at the next and nothing said why)."""
    try:
        path = profile_dir.with_name(profile_dir.name + PRODUCTION_WINDOW_LOG_SUFFIX)
        if path.exists() and path.stat().st_size > PRODUCTION_WINDOW_LOG_MAX_BYTES:
            path.replace(path.with_name(path.name + ".old"))
        line = " ".join(part for part in (datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), event, reason) if part)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except Exception:
        pass


def _production_reuse_outlook(target: RunTarget) -> str:
    """Why a production run would NOT reuse a window: no_deadline, deadline_passed, browser_not_running (a valid deadline
    but no answering browser: it was closed outside the dashboard), temporary_profile; "" when it would reuse one."""
    try:
        profile_dir, persist = leonardo_profile(target)
        if not persist:
            return "temporary_profile"
        deadline = production_window_deadline(profile_dir)
        if deadline is None:
            return "no_deadline"
        if datetime.now(timezone.utc) >= deadline:
            return "deadline_passed"
        return "" if _verified_automation_port(profile_dir) is not None else "browser_not_running"
    except Exception:
        return "unknown"


def _close_production_window_at(profile_dir: Path, reason: str = "") -> str:
    result = _close_automation_browser_at(profile_dir)
    if not (reason == "dashboard_expiry" and result == "automation_browser_not_running"):  # the idle 5-minute check
        _log_production_window(profile_dir, "close", (reason + ":" if reason else "") + result)
    if result != "automation_browser_close_unavailable":
        try:
            _production_keep_path(profile_dir).unlink()
        except OSError:
            pass
    return result


def _finish_production_window(tab: _AutomationTab, now: datetime | None = None) -> None:
    """After a production run: a window this run launched is kept for PRODUCTION_WINDOW_KEEP; a reused one is kept only
    until its existing deadline. No deadline, an unreadable one, or one that has passed closes the window (fail closed)."""
    if not tab.persist:
        return
    moment = now or datetime.now(timezone.utc)
    if not tab.reused:
        try:
            _production_keep_path(tab.profile_dir).write_text(
                (moment + PRODUCTION_WINDOW_KEEP).astimezone(timezone.utc).isoformat(), encoding="utf-8")
            _log_production_window(tab.profile_dir, "kept", "run_end")
            return
        except OSError:
            pass
        reason = "run_end_deadline_unwritable"
    else:
        deadline = production_window_deadline(tab.profile_dir)
        if deadline is not None and moment < deadline:
            return
        reason = "run_end_deadline_passed" if deadline is not None else "run_end_no_deadline"
    _close_production_window_at(tab.profile_dir, reason)


def close_production_window(*, only_if_expired: bool = False, expire: bool = False, now: datetime | None = None,
                            reason: str = "") -> str:
    """Close the kept desktop production window. ``only_if_expired``: only once its deadline has passed (or it has none).
    ``expire``: first move the deadline to now, so a run still using the window closes it when it ends. Returns the close
    result, "production_window_kept" or "production_window_expired"."""
    profile_dir, persist = leonardo_profile(production_probe.probe_target())
    if not persist:
        return "automation_browser_not_running"
    moment = now or datetime.now(timezone.utc)
    if expire:
        try:
            _production_keep_path(profile_dir).write_text(moment.astimezone(timezone.utc).isoformat(), encoding="utf-8")
        except OSError:
            pass
        _log_production_window(profile_dir, "expire", reason or "dashboard")
        return "production_window_expired"
    if only_if_expired:
        deadline = production_window_deadline(profile_dir)
        if deadline is not None and moment < deadline:
            return "production_window_kept"
    return _close_production_window_at(profile_dir, reason or "dashboard")


@contextmanager
def _pdr_browser_page(target: RunTarget, wait_seconds: float):
    """Open (or reuse, while kept) the dedicated production profile, wait for the human to sign in (MFA; immediate when the
    kept window is still signed in), yield the one page. Always cleans up: this run's tab, and the window once not kept."""
    try:
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError:
        raise RuntimeError("playwright_runtime_unavailable") from None
    url = production_probe.start_url(target)
    with sync_playwright() as playwright:
        why = _production_reuse_outlook(target)
        tab = _open_automation_tab(playwright, url, target)
        _log_production_window(tab.profile_dir, "reused" if tab.reused else "launched", "" if tab.reused else why)
        browser = None
        try:
            browser, page = _probe_attach(playwright, tab)
            watch = _BackOfficeAuthWatch(page)
            page.goto(url, wait_until="domcontentloaded", timeout=30_000)
            page.bring_to_front()
            print("Sign in with SSO and MFA in the window titled app.pentera.io; waiting up to 15 minutes", flush=True)
            if not _backoffice_signed_in(page, watch, wait_seconds, back=_BackOfficeReturn(page, url)):
                raise RuntimeError("production_dry_run_login_timeout")
            yield page
        finally:
            try:
                if browser is not None:
                    browser.close()
            except Exception:
                pass
            _release_automation_tab(tab)
            _finish_production_window(tab)  # kept up to 8 h (owner decision 2026-10-29), else closed


# Owner request 2026-10-30: the automatic BackOffice CE scan check runs ONLY inside the kept, still signed-in production
# window. It never launches a browser, never waits for a human sign-in and never brings the window to the front.
KEPT_SIGN_IN_SECONDS = 45.0  # the reused tab must read as signed in within this; otherwise the check stops (no prompt)


def production_window_kept(now: datetime | None = None) -> bool:
    """True only while the desktop production window is kept (deadline in the future) and its browser answers. Reads only."""
    try:
        profile_dir, persist = leonardo_profile(production_probe.probe_target())
        deadline = production_window_deadline(profile_dir)
        moment = now or datetime.now(timezone.utc)
        return bool(persist and deadline is not None and moment < deadline
                    and _verified_automation_port(profile_dir) is not None)
    except Exception:
        return False


@contextmanager
def _kept_browser_page(target: RunTarget, wait_seconds: float):
    """A new tab in the KEPT production window, never a launch: raises production_window_not_kept when there is no kept,
    running window and production_window_signed_out when the tab does not read as signed in (nobody is asked to sign in)."""
    try:
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError:
        raise RuntimeError("playwright_runtime_unavailable") from None
    if not production_window_kept():
        raise RuntimeError("production_window_not_kept")
    profile_dir, _ = leonardo_profile(target)
    url = production_probe.start_url(target)
    with sync_playwright() as playwright:
        port = _verified_automation_port(profile_dir)
        if port is None:
            raise RuntimeError("production_window_not_kept")
        preexisting = frozenset(item["id"] for item in _cdp_page_targets(port) if item["id"])
        target_id = _cdp_open_tab(port, url, target.origin)
        if target_id is None:
            raise RuntimeError("browser_tab_unavailable")
        tab = _AutomationTab(port=port, target_id=target_id, preexisting=preexisting, profile_dir=profile_dir,
                             persist=True, chrome_proc=None, reused=True)
        browser = None
        try:
            _log_production_window(profile_dir, "reused", "scan_check")
            browser, page = _probe_attach(playwright, tab)
            watch = _BackOfficeAuthWatch(page)
            page.goto(url, wait_until="domcontentloaded", timeout=30_000)
            if not _backoffice_signed_in(page, watch, wait_seconds, say=lambda *_: None):
                raise RuntimeError("production_window_signed_out")
            yield page
        finally:
            try:
                if browser is not None:
                    browser.close()
            except Exception:
                pass
            _release_automation_tab(tab)
            _finish_production_window(tab)  # a reuse never extends the deadline; a passed one closes the window


def run_production_dry_run(reference: str, acknowledged_revision: str, *, route: str = CE_ENGINE,
                           environ: Any | None = None,
                           now: datetime | None = None, records_parent: Path | None = None,
                           approval_path: Path | None = None, wait_seconds: float = MAX_WAIT_SECONDS,
                           load_source: Any = None, clone_facts: Any = None, open_page: Any = None,
                           fill_date: Any = None, date_kept: Any = None, clock: Any = None, org_probe: Any = None) -> str:
    """One attended production DRY RUN for one CO of ``route``: CE-only New (default) or, since the owner's decision of
    2026-10-20, Case 3 (Surface & Credential Exposure, New; CO-0800). Any other route is refused before a source read or a
    browser. Returns the printed line; never creates anything.

    Every external step is injectable (tests): ``load_source`` (the fixed Salesforce read), ``clone_facts`` (the Redash
    clone helpers), ``open_page`` (a context manager yielding the signed-in page) and the two date helpers. Order: the
    unlock target (PRODUCTION_DRY_RUN_SUPPORTED, sessions flag, approval reference, exact origin) before any read;
    Salesforce source and clone; the ordered gate (approval bound to CO, route and CURRENT revision) before the browser;
    then, in the page, the session check, the duplicate pre-check, the form fill and read-back, Cancel; and one
    redacted record through ``production_create.run(dry_run=True)``, which never consumes the approval.
    """
    environ = dict(os.environ if environ is None else environ)
    given_now = now
    now = now or datetime.now(timezone.utc)
    if (not isinstance(reference, str) or not REFERENCE.fullmatch(reference)
            or not production_dry_run.revision_ok(acknowledged_revision)):
        return _pdr_line("production_dry_run_arguments_invalid")
    if environ.get("SURFACE_SF_TARGET_ORG") not in (None, "", PINNED_SF_ALIAS):  # the env override is ignored: refuse
        return _pdr_line("salesforce_alias_not_pinned")
    parent = records_parent or _pdr_records_parent()
    approval_file = approval_path or _pdr_approval_path()
    extras: dict[str, Any] = {}
    reference_value = environ.get(production_create.SESSION_REF_ENV, "")

    def stamp() -> datetime:
        return given_now or datetime.now(timezone.utc)

    def write_record(data: dict[str, Any]) -> Path:
        merged = {**data, **extras}
        if "refusal_reason" in merged:
            merged["refusal_reason"] = _pdr_reason(merged["refusal_reason"])
        return production_create_record.record(parent, merged, stamp())

    record_route = route if route in ROUTES else CE_ENGINE  # a record never carries free text as its route

    def refused(reason: str) -> str:
        data = {"co_reference": reference, "route": record_route, "outcome": production_create.OUTCOME_REFUSED,
                "refusal_reason": _pdr_reason(reason),
                "salesforce_revision": acknowledged_revision}
        if production_approval.REFERENCE_PATTERN.fullmatch(reference_value):
            data["approval_ref"] = reference_value
        try:
            name = write_record(data).name
        except Exception:
            name = None
        return _pdr_line(data["refusal_reason"], outcome="refused", record=name)

    # 0. Only the CE-only and Case 3 routes have a production dry run: anything else is refused before a read or a browser.
    if route not in production_create.DRY_RUN_ROUTES:
        return refused("route_not_ce_only_new")
    case3 = route == CASE3_ENGINE
    run_day = given_now.date() if given_now else _run_day()  # Case 3 licence start = the run day (local), owner 2026-10-20

    def note(step: str) -> None:
        """Case 3 only (the CE-only dry run writes none): one real milestone for the dashboard progress bar. Best effort:
        a progress file that cannot be written never changes the run."""
        if case3:
            try:
                run_progress.record_milestone(PROGRESS_PATH, reference, {"t": stamp().strftime(PDR_STAMP), "step": step,
                                                                         "outcome": "ok"})
            except Exception:
                pass


    # 1. The unlock target first: while PRODUCTION_DRY_RUN_SUPPORTED is False nothing below runs (no read, no browser).
    if reference_value and not (environ.get(PDR_ENV_ISSUED) and environ.get(PDR_ENV_EXPIRES)):
        record = production_approval.record_for(approval_file, reference_value)
        if record is not None:
            try:
                for key, value in production_approval.unlock_environ(record).items():
                    environ.setdefault(key, value)
            except production_approval.ApprovalRefused:
                pass
    try:
        production_dry_run_target(environ, now)
    except ProductionLocked as locked:
        return refused(f"production_locked_{locked.reason}")
    except ValueError as error:
        return refused(str(error))
    org_problem = _pcr_org_problem(environ, org_probe)  # pinned by Id when SURFACE_SF_EXPECTED_ORG_ID is configured
    if org_problem:
        return refused(org_problem)

    # 2. Source of the intended values: the fixed Salesforce reads of the Dev runner (no new query).
    try:
        source = (load_source or ROUTES[route].load_source)(reference)
        plan = _pdr_plan(route, source, run_day)
        intended = production_dry_run.map_plan(plan, SELECT_NAMES, EARLY_SELECTS)
    except production_dry_run.MappingError as error:
        return refused(str(error))
    except ValueError as error:
        return refused(str(error))
    except RuntimeError as error:
        return refused(_pdr_reason(str(error)))
    except Exception:
        return refused("salesforce_fill_source_unavailable")
    if getattr(source, "tenant_name_unconfirmed", False):
        return refused("tenant_name_not_confirmed")  # docs/60: a long account name needs the owner's confirmed short name first
    note("pdr_source")
    # The domains the duplicate check searches besides the tenant name: the CE email domain for CE-only; the main domain and
    # the single CE email domain for Case 3 (one search each, deduplicated when they are the same).
    email_domain = source.ce_email_domain if case3 else source.email_domain
    domains = tuple(dict.fromkeys(_co_domains(ROUTES[route], source)))
    try:
        facts = (clone_facts or (lambda src, moment: _pdr_clone_facts(src, moment, route)))(source, now)
    except Exception:
        facts = {}
    facts = facts if isinstance(facts, dict) else {}
    inputs = production_create.CreateInputs(
        co_reference=reference, route=route, approval_ref=reference_value, approval_path=approval_file,
        source_revision=acknowledged_revision, source_revision_now=source.source_revision, now=now, environ=environ,
        sf_email_domains=(email_domain,), sf_source_consistent=True,
        prior_account_uuid="present" if source.salesforce_id_present else None,
        clone_collected_at=facts.get("collected_at"), clone_matches=facts.get("clone_matches") is True,
        duplicate_found=facts.get("duplicate_found") is not False,
        live_paid_tenant_count=facts.get("live_paid_tenant_count", 99),
        timing_allowed=onboarding_allowed_now(source.subscription_start, now.date(), environment="prod"),
        csm_request_recorded=False, sessions_ready=True, schema_ok=True,
        expected_tenant_name=source.tenant_name, expected_domains=domains,
        plan_summary=("Surface and Credential Exposure (Case 3) dry run" if case3 else "Credential Exposure CE-only dry run"))

    def no_fill(_inputs: Any) -> Any:
        raise RuntimeError("production_dry_run_form_not_reached")

    finish = _pdr_finish_line

    # 3. The ordered gate BEFORE any browser: a refusal here opens nothing. The session and duplicate facts only the
    #    browser can learn are passed as "no problem yet" here and judged for real by run() below.
    if production_create.evaluate_gate(inputs, production_dry_run_target, dry_run=True) is not None:
        return finish(production_create.run(inputs, True, no_fill, _pdr_click_confirm, _pdr_read_back, write_record,
                                             prior_records=()))
    note("pdr_gate")

    # 4. The browser: session check, duplicate pre-check, form fill and read-back, Cancel; one record via run().
    try:
        target = production_dry_run_target(environ, now)
        with (open_page or _pdr_browser_page)(target, wait_seconds) as page:
            guard = production_dry_run.DryRunRequestGuard()
            guard.install(page)
            clicks = production_dry_run.ClickLog()
            _pdr_reader(page, click_log=clicks)
            # Service workers and WebSockets bypass the request guard: any registration refuses before anything else.
            try:
                worker = page.evaluate(production_dry_run.SERVICE_WORKER_JS)
            except Exception:
                worker = None
            worker_problem = production_dry_run.service_worker_verdict(worker)
            if worker_problem:
                return refused(worker_problem)
            session = _pdr_session_problem(page)
            if not session:
                note("pdr_signed_in")
            duplicate = None if session else _pdr_duplicate_problem(page, source.tenant_name, domains)
            if not session and not duplicate:
                note("pdr_duplicates")
            problem = session or duplicate
            final = dataclasses.replace(inputs, sessions_ready=session is None, duplicate_found=duplicate is not None,
                                        precheck_reason=problem or "")

            def fill(_inputs: Any) -> dict[str, str]:
                fields = _pdr_fill_and_verify(page, guard, clicks, intended, extras,
                                              fill_date or _fill_license_date, date_kept or _license_date_kept,
                                              confirm_preflight=True)
                late = _pdr_end_problem(final, environ, (clock or stamp)())
                if late:
                    raise production_create.FormRefusal(late, fields)
                note("pdr_form")
                return fields

            result = production_create.run(final, True, fill, _pdr_click_confirm, _pdr_read_back, write_record,
                                           prior_records=())
            if result.outcome == production_create.OUTCOME_DRY_RUN:
                note("pdr_recorded")  # only a passing, recorded run: a refusal never marks this step as reached
            return finish(result)
    except production_dry_run.ClickRefused:
        return refused("production_dry_run_click_not_allowed")
    except RuntimeError as error:
        return refused(_pdr_reason(str(error)))
    except Exception:
        return refused("production_dry_run_crashed")


# --- Production READ-ONLY readback (docs/42 section 6.3, docs/49 section 3) ------------------------------------------
# One attended, read-only look at ONE created tenant: the page's OWN table request (body rewritten, see ProductionPageReader)
# searches getAllDetailedAccounts by the exact tenant name, the single row whose name AND domain match is compared with the
# intended CE-only values, and its accountUuid is compared with the CO's Account_UUID__c. It types nothing, clicks nothing
# (no ClickLog exists here; every read is a reload of the same page) and never opens the create form. Probe-class gate; PRODUCTION_RUNNER_SUPPORTED and PRODUCTION_DRY_RUN_SUPPORTED are
# not read or changed. Results are field names and pass/fail only; neither UUID is printed or kept.
READBACK_RESULT_COMPLETE = "production_readback_complete"
READBACK_RESULT_REFUSED = "production_readback_refused"
READBACK_BROWSER_REASONS = {"production_dry_run_login_timeout": "sign_in_timeout",
                            "playwright_runtime_unavailable": "playwright_runtime_unavailable"}
READBACK_ROW_REASONS = {"no_match": "tenant_not_found", "multiple_matches": "ambiguous_rows",
                        "name_only_match": "name_only_match", "case_variant_match": "case_variant_match"}


class _ReadbackStop(Exception):
    """A readback refusal with its stable reason code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def ce_production_intended(source: CeFillSource, run_day: date | None = None) -> dict[str, Any]:
    """The intended CE-only values for the production contract, taken from the Dev fill plan (no second copy)."""
    plan = build_ce_only_fill(source, run_day or source.subscription_start)
    texts = plan["texts"]
    return {
        "tenant_name": texts["Company name"], "primary_domain": texts["Company primary domain"],
        "email_domain": texts["User email domains  (Comma Separated Values)"],
        "first_name": texts["First name"], "last_name": texts["Last name"],
        "organization_email": texts["Organization Email"],
        "license_start": plan["license_start"], "license_end": plan["license_end"],
        "leaked_domains": list(ce_scanned_domains(source)),
    }


def case3_production_intended(source: Case3FillSource, run_day: date | None = None) -> dict[str, Any]:
    """The intended Case 3 values for the production readback, taken from the Case 3 fill plan (no second copy)."""
    plan = build_case3_fill(source, run_day)
    texts = {" ".join(str(key).split()): value for key, value in plan["texts"].items()}
    return {
        "tenant_name": texts["Company name"], "primary_domain": texts["Company primary domain"],
        "email_domain": texts["User email domains (Comma Separated Values)"],
        "first_name": texts["First name"], "last_name": texts["Last name"], "organization_email": texts["Organization Email"],
        "license_start": plan["license_start"], "license_end": plan["license_end"],
    }


def _readback_fields(result: str, reason: str, tenant_found: bool = False, mismatches: Any = (), uuid_ok: bool = False,
                     sf_match: bool | None = None) -> dict[str, Any]:
    return {"result": result, "reason": reason, "tenant_found": tenant_found, "mismatches": list(mismatches),
            "uuid_ok": uuid_ok, "salesforce_uuid_matches": sf_match,
            "production_write": "not_performed", "salesforce_writeback": "not_performed"}


def _readback_refused(reason: str, **extra: Any) -> dict[str, Any]:
    return _readback_fields(READBACK_RESULT_REFUSED, reason, **extra)


def readback_analyse(reply: Any, tenant_name: str, domain: str, expected_row: dict[str, Any],
                     salesforce_uuid: str) -> dict[str, Any]:
    """Judge the page's search reply: one exact name+domain row, then compare it. Pure; returns the result fields."""
    status = reply.get("status") if isinstance(reply, dict) else None
    if status in (401, 403):
        return _readback_refused("session_expired")
    rows = reply.get("rows") if isinstance(reply, dict) else None
    total = reply.get("total") if isinstance(reply, dict) else None
    if status != 200 or not isinstance(rows, list) or type(total) is not int or total < 0:
        return _readback_refused("search_unavailable")
    if total > len(rows):
        return _readback_refused("ambiguous_rows")
    row, code = production_contract.select_unique_row(rows, tenant_name, domain)
    if row is None:
        return _readback_refused(READBACK_ROW_REASONS.get(code or "", "search_unavailable"))
    mismatches, uuid_ok = production_contract.compare_readback(expected_row, row)
    sf_match = production_contract.salesforce_uuid_matches(salesforce_uuid, row.get("accountUuid"))
    return _readback_fields(READBACK_RESULT_COMPLETE, "compared", True, mismatches, uuid_ok, sf_match)


def _readback_blocked_writes(guard: production_probe.RequestGuard) -> int:
    """Aborted non-read requests (any create or edit attempt counts here)."""
    return sum(count for (method, _where), count in guard.blocked.items() if method not in production_probe.SAFE_METHODS)


def readback_identity(reply: Any, tenant_name: str, domain: str) -> dict[str, str] | None:
    """The Account ID and Account UUID of the ONE row that matches name and domain, or None. For the verified-tenant record only:
    they are never printed or put in the redacted line."""
    rows = reply.get("rows") if isinstance(reply, dict) else None
    if not isinstance(rows, list):
        return None
    row, _code = production_contract.select_unique_row(rows, tenant_name, domain)
    if row is None:
        return None
    account_id, uuid = row.get("id"), row.get("accountUuid")
    if (isinstance(account_id, str) and re.fullmatch(r"[0-9a-f]{24}", account_id)
            and isinstance(uuid, str) and production_contract.uuid_well_formed(uuid)):
        return {"account_id": account_id, "account_uuid": uuid}
    return None


def readback_variants(reader: ProductionPageReader, primary: Any, tenant_name: str, domain: str) -> dict[str, dict[str, Any]]:
    """Names-only diagnostic summaries for variants A and B (docs/53 note 2026-10-18). Never raises.

    B is the primary strict read already made (unique_fields override, no projection). A is one more page-own reload, only
    when the primary read answered 200; a failed, skipped or crashing variant is ``unavailable``.
    """
    replies: dict[str, Any] = {"B": primary}
    status = primary.get("status") if isinstance(primary, dict) else None
    if status == 200:
        try:
            replies.update(reader.readback_diagnostic(tenant_name))
        except Exception:
            pass
    summaries = {}
    for name in production_contract.VARIANT_NAMES:
        try:
            summaries[name] = production_contract.variant_summary(replies.get(name), tenant_name, domain)
        except Exception:
            summaries[name] = production_contract.variant_summary(None, tenant_name, domain)
    return summaries


READBACK_ROUTES = (CE_ENGINE, CASE3_ENGINE, SURFACE_ENGINE)


def run_production_readback(reference: str, *, environ: Any | None = None, now: datetime | None = None,
                            wait_seconds: float = MAX_WAIT_SECONDS, report_base: Path | None = None,
                            load_source: Any = None, open_page: Any = None, route: str = CE_ENGINE,
                            tenant_name: str | None = None, records_parent: Path | None = None) -> str:
    """One attended READ-ONLY production readback of one CE-only, Case 3 or Surface-only tenant. Returns the printed line.

    ``route`` picks the intended values and the row contract (CE-only, Case 3 since 2026-10-21, Surface-only since 2026-12-30);
    ``tenant_name`` overrides the searched name (not CE-only: the short name, docs/60).

    Order: probe-class gate and exact origin; the fixed Salesforce read of the Dev runner (intended values and the CO's
    Account_UUID__c) BEFORE any browser; then in the signed-in page (sign-in wait: 3 consecutive authenticated polls,
    15 minutes) the request guard (a table POST passes only with a validated read body), the service-worker check, one
    search through the page's own table request (reload, body rewritten) and the comparison.
    """
    environ = os.environ if environ is None else environ
    now = now or datetime.now(timezone.utc)
    if not isinstance(reference, str) or not REFERENCE.fullmatch(reference):
        return json.dumps(_readback_refused("invalid_co_reference"), separators=(",", ":"))
    if route not in READBACK_ROUTES or (tenant_name is not None and route == CE_ENGINE):
        return json.dumps(_readback_refused("route_not_supported"), separators=(",", ":"))
    case3 = route == CASE3_ENGINE
    with_surface = route in (CASE3_ENGINE, SURFACE_ENGINE)
    try:
        probe_reference = production_probe.probe_gate(environ)
        target = production_probe.probe_target()
    except production_probe.ProbeRefused as refused:
        reason = "gate_missing" if refused.code == "production_probe_flag_missing" else "gate_reference_invalid"
        return json.dumps(_readback_refused(reason), separators=(",", ":"))
    except ValueError:
        return json.dumps(_readback_refused("origin_not_approved"), separators=(",", ":"))
    guard: production_probe.RequestGuard | None = None
    variants: dict[str, dict[str, Any]] | None = None
    verified_identity: dict[str, str] | None = None
    try:
        try:
            source = (load_source or ROUTES[route].load_source)(reference)
        except RouteMismatch:
            raise _ReadbackStop("route_not_ce_only_new") from None
        except SurfaceSourceError as error:
            raise _ReadbackStop({"case3_route_mismatch": "route_not_case3_new",
                                 "surface_route_mismatch": "route_not_surface_new"}.get(str(error), "salesforce_read_failed")) from None
        except Exception:
            raise _ReadbackStop("salesforce_read_failed") from None
        try:
            if with_surface:
                intended = (case3_production_intended(source) if case3
                            else surface_live_intended(source, build_surface_only_fill(source)))
                if tenant_name is not None:
                    intended["tenant_name"] = " ".join(str(tenant_name).split())
                expected_row = (case3_contract.expected_case3_readback_row(intended) if case3
                                else surface_contract.expected_surface_readback_row(intended))
            else:
                intended = ce_production_intended(source)
                expected_row = production_contract.expected_readback_row(intended)
            production_contract.build_readback_body(intended["tenant_name"])  # validates the search value
        except Exception:
            raise _ReadbackStop("intended_unavailable") from None
        try:
            with (open_page or _pdr_browser_page)(target, wait_seconds) as page:
                guard = production_probe.RequestGuard(require_read_body=True)
                guard.install(page)
                try:
                    worker = page.evaluate(production_dry_run.SERVICE_WORKER_JS)
                except Exception:
                    worker = None
                worker_problem = production_dry_run.service_worker_verdict(worker)
                if worker_problem:
                    raise _ReadbackStop(worker_problem)
                reader = _pdr_reader(page, in_app=False)
                reply = reader.readback(intended["tenant_name"])  # reload only: zero clicks
                outcome = readback_analyse(reply, intended["tenant_name"], intended["primary_domain"], expected_row,
                                           getattr(source, "salesforce_account_uuid", "") or "")
                # Diagnostic (docs/53 note 2026-10-18): which read variant returns the compared paths; names only, verdict untouched.
                variants = readback_variants(reader, reply, intended["tenant_name"], intended["primary_domain"])
                if with_surface and outcome["result"] == READBACK_RESULT_COMPLETE and outcome["tenant_found"]:
                    found_identity = readback_identity(reply, intended["tenant_name"], intended["primary_domain"])
                    id_match = production_contract.salesforce_account_id_matches(
                        getattr(source, "salesforce_surface_account_id", ""), (found_identity or {}).get("account_id"))
                    outcome = {**outcome, "salesforce_account_id_matches": id_match}  # not CE-only: a flag, never the id
                    # A Surface-only CO never carries the Account UUID (owner 2026-10-01: only the Surface Account ID is written), so
                    # there the ID is the proof; Case 3 keeps the UUID rule. A different value of either is never accepted.
                    proven = (outcome["salesforce_uuid_matches"] is True and id_match is not False if case3
                              else id_match is True and outcome["salesforce_uuid_matches"] is not False)
                    if not outcome["mismatches"] and outcome["uuid_ok"] and proven and not _readback_blocked_writes(guard):
                        verified_identity = found_identity
                if _readback_blocked_writes(guard):
                    outcome = _readback_refused("write_request_blocked", tenant_found=outcome["tenant_found"],
                                                mismatches=outcome["mismatches"], uuid_ok=outcome["uuid_ok"],
                                                sf_match=outcome["salesforce_uuid_matches"])
        except _ReadbackStop:
            raise
        except RuntimeError as error:
            raise _ReadbackStop(READBACK_BROWSER_REASONS.get(str(error), "browser_unavailable")) from None
        except Exception:
            raise _ReadbackStop("readback_crashed") from None
    except _ReadbackStop as stop:
        outcome = _readback_refused(stop.reason)
    if verified_identity is not None:
        try:  # a verified tenant leaves ONE local record (names and ids; not CE-only); a failure here never changes the outcome
            production_create_record.record(records_parent or _pdr_records_parent(), {
                "co_reference": reference, "outcome": production_create.OUTCOME_VERIFIED, "route": route,
                "tenant_name": intended["tenant_name"], "domains": [intended["primary_domain"]],
                "approval_ref": probe_reference, **verified_identity}, now)
        except Exception:
            pass
    variant_fields = production_contract.variant_line_fields(variants) if variants is not None else {}
    report = {"schema": 1, "kind": "production_readonly_readback", "reference": probe_reference, "co_reference": reference,
              "captured_at": now.astimezone(timezone.utc).isoformat(timespec="seconds"),
              "origin": production_probe.PRODUCTION_ORIGIN, "profile": target.profile_dir_name, **outcome, **variant_fields,
              "clicks": 0,
              "api_calls": guard.api_report() if guard is not None else [],
              "blocked_requests": guard.blocked_report() if guard is not None else []}
    if variants is not None:
        report["variants"] = production_contract.variant_report(variants)
    try:
        production_contract.write_readback_report(report_base or _probe_report_base(), report, now)
    except (ValueError, OSError):
        outcome = _readback_refused("report_unavailable", tenant_found=outcome["tenant_found"],
                                    mismatches=outcome["mismatches"], uuid_ok=outcome["uuid_ok"],
                                    sf_match=outcome["salesforce_uuid_matches"])
    if variant_fields and production_contract.variant_line_problem(variant_fields) is not None:
        return json.dumps(_readback_refused("line_not_redacted"), separators=(",", ":"))
    line = json.dumps({**outcome, **variant_fields}, separators=(",", ":"))
    return line if production_dry_run.line_problem(line) is None else json.dumps(
        _readback_refused("line_not_redacted"), separators=(",", ":"))


def main() -> int:
    runner_child_log.install_from_env(os.environ, sys.argv[1:])  # the dashboard's redacted log of a production run
    parser = argparse.ArgumentParser(description="Attended Leonardo Development CE-only auto-confirm runner.")
    parser.add_argument("--co", required=False, help="Customer Onboarding reference (e.g. CO-0702).")
    parser.add_argument("--domains", action="store_true",
                        help="With --co: read-only preview of the domains the tenant form would receive (one Salesforce read; nothing written).")
    parser.add_argument("--revision", required=False, help="Salesforce source revision acknowledged by the dashboard.")
    parser.add_argument("--check-session", action="store_true",
                        help="Read-only Leonardo Development session check (no fill, submit, or create).")
    parser.add_argument("--reset-profile", action="store_true",
                        help="Wipe the dedicated persisted Leonardo automation profile (forces fresh SSO/MFA).")
    parser.add_argument("--bootstrap-session", action="store_true",
                        help="Open the attended browser for the operator to complete SSO/MFA (no fill, submit, or create).")
    parser.add_argument("--close-browser", action="store_true",
                        help="Close the reused automation Chrome window (keeps the persisted profile; no fill, submit, or create).")
    parser.add_argument("--readback-only", action="store_true",
                        help="Read-only verification of an existing tenant (no fill, submit, or create; does not consume the create gate).")
    parser.add_argument("--tenant-name", required=False,
                        help="Override the expected tenant name for --readback-only (targets a live tenant whose name intentionally deviates from the contract name).")
    parser.add_argument("--dry-run", action="store_true",
                        help="With --co/--revision: run every check and fill the full form, then Cancel instead of Confirm (no create; does not consume the create gate).")
    parser.add_argument("--diagnose-confirm", action="store_true",
                        help="With --co/--revision: a dry run that, if Confirm stays disabled, logs the form's value-free validation state and tries one no-submit change at a time to find the blocking field, then Cancels (no create; does not consume the create gate).")
    parser.add_argument("--probe-lc-prefill", action="store_true",
                        help="With --diagnose-confirm: first try the owner-approved no-submit probe that sets the dormant Leaked Credentials domain to the primary domain and leaves Leaked Credentials OFF.")
    parser.add_argument("--duplicate-check", action="store_true",
                        help="With --co: read-only duplicate check by CE tenant name and primary domain (no fill, submit, or create; does not consume the create gate).")
    parser.add_argument("--scan-status", action="store_true",
                        help="With --co: read-only scan-status read of an onboarded tenant (matches the captured IDs; no fill, submit, or create).")
    parser.add_argument("--validate", action="store_true",
                        help="With --co: read-only Surface validation of an onboarded tenant against its route plan.")
    parser.add_argument("--validate-all", action="store_true",
                        help="Read-only Surface validation of every onboarded CO (no fill, submit, or create).")
    parser.add_argument("--scan-status-all", action="store_true",
                        help="Read-only scan-status read for every onboarded Surface / Case 3 CO (no fill, submit, or create).")
    parser.add_argument("--duplicate-precheck", action="store_true",
                        help="With --co (and --route): read-only duplicate pre-check against the latest DEV tenant inventory (no Leonardo, no browser).")
    parser.add_argument("--production-duplicate-check", action="store_true",
                        help="With --co (and --route): read-only duplicate check against the production clone (Redash snapshot; no Leonardo, no browser).")
    parser.add_argument("--spycloud-off", action="store_true",
                        help="With --co: open the tenant's Edit form in Leonardo Development and report the SpyCloud checkbox (dry run: Cancel, nothing saved). Manual tool only: SpyCloud ON is the expected default and no run turns it OFF; add --confirm-write to turn it OFF by hand.")
    parser.add_argument("--spycloud-on", action="store_true",
                        help="With --co: like --spycloud-off but the target is ON (for tenants turned OFF under the old rule). Dry run: open Edit, report the SpyCloud checkbox, Cancel (nothing saved); add --confirm-write to turn it ON by hand. Leonardo Development only.")
    parser.add_argument("--renew", action="store_true",
                        help="With --co: renewal EDIT of a Case 4-6 CO's existing Leonardo Development (mirror) tenant. Dry run: open Edit, read current values, report the planned diff, Cancel (nothing saved). Add --confirm-write to apply it.")
    parser.add_argument("--renew-run", action="store_true",
                        help="With --co and --revision: the orchestrated renewal run the dashboard launches (Dev mirror if needed, renewal dry run, apply; SpyCloud is not touched). Leonardo Development only; the result is recorded in the runner state.")
    parser.add_argument("--confirm-write", action="store_true",
                        help="With --spycloud-off, --spycloud-on, --renew or --mirror-renewal: explicitly approve the Leonardo Development write. Without it nothing is saved.")
    parser.add_argument("--mirror-renewal", action="store_true",
                        help="With --co: create (dry run unless --confirm-write) a Leonardo Development mirror of the renewal CO's production tenant, from the production clone.")
    parser.add_argument("--open-dashboard", type=int, metavar="PORT",
                        help="Open (or bring to the front) the local dashboard's sign-in page as a tab of the automation window.")
    parser.add_argument("--probe-tenant-details", action="store_true",
                        help="With --co: read-only. Open the tenant's Details and report tab labels, API paths and reply key names (no values).")
    parser.add_argument("--probe-inventory-shape", action="store_true",
                        help="Read-only: reload Tenant Management and report how the tenant table pages (key names and counts only).")
    parser.add_argument("--export-tenants", action="store_true",
                        help="Read-only: page through Tenant Management and write the allow-listed tenant snapshot outside the repository.")
    parser.add_argument("--env", choices=("dev", "prod"), default="dev",
                        help="With --export-tenants, --spycloud-off or --spycloud-on: environment (prod is refused until separately approved).")
    parser.add_argument("--with-sweeps", action="store_true",
                        help="With --export-tenants: also validate every onboarded CO from the exported rows.")
    parser.add_argument("--csv", action="store_true",
                        help="With --export-tenants: also write a CSV of the allow-listed fields next to the snapshot.")
    parser.add_argument("--route", choices=sorted(ROUTES), default=CE_ENGINE,
                        help="Route contract for --co runs (default: the CE-only route, case_2_new_ce_only).")
    parser.add_argument("--production-probe", action="store_true",
                        help="One attended READ-ONLY BackOffice production probe (docs/42 section 6): needs SURFACE_ONBOARDING_PRODUCTION_PROBE=1 and "
                             "SURFACE_ONBOARDING_PRODUCTION_PROBE_REF; you sign in with MFA; nothing is filled, submitted or created.")
    parser.add_argument("--production-dry-run", action="store_true",
                        help="With --co and --revision: one attended production DRY RUN of a CE-only New CO (docs/42 section 6.2): the real "
                             "production form is filled, read back and Cancelled; Confirm is never clicked and nothing is created. Locked "
                             "by PRODUCTION_DRY_RUN_SUPPORTED (False) until the owner says go.")
    parser.add_argument("--production-readback", action="store_true",
                        help="With --co: one attended READ-ONLY BackOffice production readback of a created CE-only tenant (docs/42 section 6.3): "
                             "needs SURFACE_ONBOARDING_PRODUCTION_PROBE=1 and SURFACE_ONBOARDING_PRODUCTION_PROBE_REF; you sign in with MFA; "
                             "nothing is typed, clicked, filled, submitted or created.")
    parser.add_argument("--production-create", action="store_true",
                        help="With --co, --revision and --owner-go: the guarded LIVE production CE-only create (docs/53). Started only by "
                             "the dashboard after the owner's typed confirmation; locked by PRODUCTION_RUNNER_SUPPORTED and "
                             "PRODUCTION_DRY_RUN_SUPPORTED (both False) until a reviewed owner-approved commit.")
    parser.add_argument("--production-surface-renewal", action="store_true",
                        help="With --co, --revision and --owner-go: the guarded LIVE production Surface renewal (one Edit Account: "
                             "Scanning interval and Expiration date only, owner go 2026-11-03). Started only by the dashboard.")
    parser.add_argument("--production-search-probe", action="store_true",
                        help="One attended READ-ONLY proof that the name and domain-only searches return a known clone tenant "
                             "(needs SURFACE_ONBOARDING_PRODUCTION_PROBE=1 and _REF; you sign in with MFA; nothing is typed or clicked).")
    parser.add_argument("--production-scan-check", action="store_true",
                        help="With --co: READ-ONLY CE scan check of a tenant created by a verified production create (you sign "
                             "in with SSO and MFA; nothing is typed, clicked or written).")
    parser.add_argument("--production-primary-user", action="store_true",
                        help="With --co: the owner's click: create the Case 3 primary user (Salesforce Primary User contact) as "
                             "Admin in the tenant, or confirm it exists; one guarded add at most; the tenant is given back.")
    parser.add_argument("--production-operator-edit", action="store_true",
                        help="With --co: the owner's click: ONE Edit Account of the verified tenant that sets the Account "
                             "Technical Advisor's operator and Maximum scan Duration (CE-only 24 h, Case 3 90 h).")
    parser.add_argument("--kept-window-only", action="store_true",
                        help="Only with --production-scan-check: use the kept, signed-in production window or stop (no launch, "
                             "no sign-in wait). The dashboard's automatic check.")
    parser.add_argument("--owner-go", action="store_true",
                        help="Only with --production-create or --production-surface-renewal: the owner's explicit go for this one "
                             "run (never implied).")
    args = parser.parse_args()
    if args.production_primary_user:
        if (not args.co or args.revision or args.production_create or args.production_dry_run or args.production_scan_check
                or args.dry_run or args.confirm_write or args.kept_window_only):
            parser.error("--production-primary-user needs --co and is a separate run")
        print(run_production_primary_user(args.co))
        return 0
    if args.production_operator_edit:
        if (not args.co or args.revision or args.production_create or args.production_dry_run or args.production_scan_check
                or args.production_primary_user or args.dry_run or args.confirm_write or args.kept_window_only):
            parser.error("--production-operator-edit needs --co and is a separate run")
        print(run_production_operator_edit(args.co))
        return 0
    if args.production_scan_check:
        if (not args.co or args.revision or args.production_create or args.production_dry_run or args.production_probe
                or args.production_readback or args.dry_run or args.confirm_write or args.owner_go):
            parser.error("--production-scan-check needs --co and is a separate read-only run")
        print(run_production_scan_check(args.co, kept_only=args.kept_window_only))
        return 0
    if args.kept_window_only:
        parser.error("--kept-window-only is only for --production-scan-check")
    if args.production_search_probe:
        if args.co or args.revision or args.production_create or args.dry_run or args.confirm_write:
            parser.error("--production-search-probe is a separate read-only run")
        print(run_production_search_probe())
        return 0
    if args.production_surface_renewal:
        if (not args.co or not args.revision or not args.owner_go or args.production_create or args.dry_run
                or args.confirm_write or args.production_probe or args.production_dry_run or args.production_readback
                or args.diagnose_confirm or args.readback_only or args.route != CE_ENGINE):
            parser.error("--production-surface-renewal needs --co, --revision and --owner-go and is a separate run")
        print(run_production_surface_renewal(args.co, args.revision, owner_go=args.owner_go))
        return 0
    if args.owner_go and not args.production_create:
        parser.error("--owner-go is only valid with --production-create")
    if args.production_create:
        read_ahead.begin()  # this process is one start: its independent Salesforce reads may begin together
        if not args.co or not args.revision:
            parser.error("--co and --revision are required with --production-create")
        if (args.dry_run or args.confirm_write or args.production_probe or args.production_dry_run
                or args.production_readback or args.diagnose_confirm or args.readback_only
                or args.route not in PRODUCTION_CREATE_ROUTES):
            parser.error("--production-create is a separate run (route case_2_new_ce_only, case_3_combined_baseline or "
                         "case_1_new_surface_only; no other run flag)")
        if args.route != CE_ENGINE:
            print(run_production_create(args.co, args.revision, owner_go=args.owner_go, route=args.route))
        else:
            print(run_production_create(args.co, args.revision, owner_go=args.owner_go))
        return 0
    if args.production_readback:
        if not args.co:
            parser.error("--co is required with --production-readback")
        if (args.revision or args.dry_run or args.confirm_write or args.production_probe or args.production_dry_run
                or args.diagnose_confirm or args.readback_only):
            parser.error("--production-readback is a separate read-only run (no --revision, --dry-run, --confirm-write, "
                         "--production-probe, --production-dry-run, --diagnose-confirm or --readback-only)")
        print(run_production_readback(args.co, route=args.route, tenant_name=args.tenant_name))
        return 0
    if args.production_dry_run:
        if not args.co or not args.revision:
            parser.error("--co and --revision are required with --production-dry-run")
        if (args.dry_run or args.confirm_write or args.production_probe or args.diagnose_confirm
                or args.route not in production_create.DRY_RUN_ROUTES):
            parser.error("--production-dry-run is a separate run (route case_2_new_ce_only or case_3_combined_baseline; "
                         "no --dry-run, --confirm-write, --production-probe or --diagnose-confirm)")
        print(run_production_dry_run(args.co, args.revision, route=args.route))
        return 0
    if args.production_probe:
        if args.co or args.revision or args.dry_run or args.confirm_write:
            parser.error("--production-probe is a separate read-only run (no --co, --revision, --dry-run or --confirm-write)")
        print(run_production_probe())
        return 0
    if args.confirm_write and not (args.spycloud_off or args.spycloud_on or args.renew or args.mirror_renewal):
        parser.error("--confirm-write is only valid with --spycloud-off, --spycloud-on, --renew or --mirror-renewal")
    if sum(bool(x) for x in (args.renew, args.spycloud_off, args.spycloud_on, args.mirror_renewal, args.renew_run)) > 1:
        parser.error("--renew, --spycloud-off, --spycloud-on, --mirror-renewal and --renew-run are separate runs")
    if args.renew_run:
        if not args.co or not args.revision:
            parser.error("--co and --revision are required with --renew-run")
        if args.confirm_write:
            parser.error("--confirm-write is not used with --renew-run (the run applies after its own dry run)")
        result = run_renewal_onboarding(args.co, args.revision, env_name=args.env)
        print(json.dumps({"result": result, "salesforce_writeback": "not_performed"}, separators=(",", ":")))
        return 0
    if args.mirror_renewal:
        if not args.co:
            parser.error("--co is required with --mirror-renewal")
        result = run_renewal_mirror(args.co, confirm_write=args.confirm_write, env_name=args.env)
        print(json.dumps({"result": result, "leonardo_write": mirror_write_label(result, args.confirm_write),
                          "salesforce_writeback": "not_performed"}, separators=(",", ":")))
        return 0
    if args.renew:
        if not args.co:
            parser.error("--co is required with --renew")
        result, report = run_renewal(args.co, confirm_write=args.confirm_write, env_name=args.env,
                                     tenant_name_override=args.tenant_name)
        # The domain lists of a mismatch are terminal-only: removed before anything is recorded.
        manual_review = report.pop("manual_review", None) if isinstance(report, dict) else None
        record_renewal_outcome(args.co, result, args.confirm_write, report)
        if not args.confirm_write:  # a read-only dry run settles an uncertain apply (dashboard Verify)
            try:
                settle_uncertain_renewal(args.co, result, datetime.now().isoformat(timespec="seconds"))
            except (OSError, ValueError, RunnerStateUnavailable):
                pass
        # Codes, dates, enums, counts and flags only; no domain values, ids, or names (except manual_review below).
        printed: dict[str, Any] = {"result": result, "leonardo_write": renewal_write_label(result, args.confirm_write),
                                   "plan": report, "salesforce_writeback": "not_performed"}
        if isinstance(manual_review, dict):
            printed["manual_review"] = {"only_in_salesforce": list(manual_review.get("only_in_salesforce") or ()),
                                        "only_on_tenant": list(manual_review.get("only_on_tenant") or ())}
        print(json.dumps(printed, separators=(",", ":")))
        return 0
    if args.spycloud_off or args.spycloud_on:
        if not args.co:
            parser.error("--co is required with --spycloud-off and --spycloud-on")
        spycloud_run = run_spycloud_on if args.spycloud_on else run_spycloud_off
        result = spycloud_run(args.co, confirm_write=args.confirm_write, env_name=args.env)
        print(json.dumps({"result": result, "leonardo_write": spycloud_write_label(result, args.confirm_write),
                          "salesforce_writeback": "not_performed"}, separators=(",", ":")))
        return 0
    if args.duplicate_precheck:
        if not args.co:
            parser.error("--co is required with --duplicate-precheck")
        report = run_inventory_precheck(args.co, args.route)
        # Tenant ids and match reasons only; names stay in the local inventory.
        print(json.dumps({"result": report["result"], "tenants_checked": report.get("tenants_checked"),
                          "captured_at": report.get("captured_at"),
                          "alternate_domains_available": report.get("alternate_domains_available"),
                          "matches": [{"id": m["id"], "reasons": m["reasons"], "is_deleted": m["is_deleted"]}
                                      for m in report["matches"]],
                          "salesforce_writeback": "not_performed"}, separators=(",", ":")))
        return 0
    if args.production_duplicate_check:
        if not args.co:
            parser.error("--co is required with --production-duplicate-check")
        report = run_production_duplicate_check(args.co, args.route)
        gate = report.get("production_clone") or {}
        # Reason codes, ids, and counts only; names stay in the local snapshot.
        print(json.dumps({"result": report["result"], "blocks": gate.get("blocks", True), "reason": gate.get("reason"),
                          "tenants_checked": gate.get("tenants_checked"), "captured_at": gate.get("captured_at"),
                          "matches": [{"id": m["id"], "reasons": m["reasons"], "is_deleted": m["is_deleted"]}
                                      for m in gate.get("matches") or ()],
                          "salesforce_writeback": "not_performed"}, separators=(",", ":")))
        return 0
    if args.open_dashboard is not None:
        print(json.dumps({"result": open_dashboard_tab(args.open_dashboard)}, separators=(",", ":")))
        return 0
    if args.domains:
        if not args.co:
            parser.error("--co is required with --domains")
        print(json.dumps({**run_domains_preview(args.co), "salesforce_writeback": "not_performed",
                          "leonardo_write": "not_performed"}, separators=(",", ":")))
        return 0
    if args.probe_tenant_details:
        if not args.co:
            parser.error("--co is required with --probe-tenant-details")
        report = run_probe_tenant_details(args.co)
        print(json.dumps({**report, "leonardo_write": "not_performed", "salesforce_writeback": "not_performed"},
                         separators=(",", ":")))
        return 0
    if args.probe_inventory_shape:
        report = run_probe_inventory_shape()
        print(json.dumps({**report, "salesforce_writeback": "not_performed"}, separators=(",", ":")))
        return 0
    if args.export_tenants:
        summary = run_export_tenants(args.env, with_sweeps=args.with_sweeps, write_csv=args.csv)
        print(json.dumps({**summary, "salesforce_writeback": "not_performed"}, separators=(",", ":")))
        return 0
    if args.duplicate_check:
        if not args.co:
            parser.error("--co is required with --duplicate-check")
        result = run_duplicate_check(args.co, route=args.route)
        _record_check(args.co, "duplicate_check", result)
        print(json.dumps({"result": result, "salesforce_writeback": "not_performed"}, separators=(",", ":")))
        return 0
    if args.validate_all:
        results = run_validate_all()
        print(json.dumps({"result": "validation_all_finished", "cos": results,
                          "salesforce_writeback": "not_performed"}, separators=(",", ":")))
        return 0
    if args.validate:
        if not args.co:
            parser.error("--co is required with --validate")
        result = run_validate(args.co)
        _record_check(args.co, "validation", result)
        print(json.dumps({"result": result, "salesforce_writeback": "not_performed"}, separators=(",", ":")))
        return 0
    if args.scan_status_all:
        results = run_scan_status_all()
        print(json.dumps({"result": "scan_status_all_finished", "cos": results,
                          "salesforce_writeback": "not_performed"}, separators=(",", ":")))
        return 0
    if args.scan_status:
        if not args.co:
            parser.error("--co is required with --scan-status")
        result = run_scan_status(args.co)
        _record_check(args.co, "scan_status", result)
        print(json.dumps({"result": result, "salesforce_writeback": "not_performed"}, separators=(",", ":")))
        return 0
    if args.readback_only:
        if not args.co:
            parser.error("--co is required with --readback-only")
        result = run_readback(args.co, tenant_name_override=args.tenant_name, route=args.route)
        _record_check(args.co, "readback", result)
        if not args.tenant_name:
            try:
                settle_uncertain_create(args.co, result, datetime.now().isoformat(timespec="seconds"))
            except (OSError, ValueError, RunnerStateUnavailable):
                pass
        print(json.dumps({"result": result, "salesforce_writeback": "not_performed"}, separators=(",", ":")))
        return 0
    if args.check_session:
        result = check_leonardo_session()
        print(json.dumps({"result": result, "salesforce_writeback": "not_performed"}, separators=(",", ":")))
        return 0
    if args.reset_profile:
        ok = reset_leonardo_profile()
        result = "leonardo_profile_reset" if ok else "leonardo_profile_reset_unavailable"
        print(json.dumps({"result": result, "salesforce_writeback": "not_performed"}, separators=(",", ":")))
        return 0
    if args.bootstrap_session:
        result = bootstrap_leonardo_session()
        print(json.dumps({"result": result, "salesforce_writeback": "not_performed"}, separators=(",", ":")))
        return 0
    if args.close_browser:
        result = close_automation_browser()
        print(json.dumps({"result": result, "salesforce_writeback": "not_performed"}, separators=(",", ":")))
        return 0
    if not args.co or not args.revision:
        parser.error("--co and --revision are required unless --check-session, --reset-profile, --bootstrap-session, --close-browser, or --readback-only is given")
    if args.probe_lc_prefill and not args.diagnose_confirm:
        parser.error("--probe-lc-prefill requires --diagnose-confirm")
    if args.probe_lc_prefill:
        result = run(args.co, args.revision, dry_run=args.dry_run, route=args.route, diagnose=True,
                     lc_prefill_probe=True)
    else:
        result = run(args.co, args.revision, dry_run=args.dry_run, route=args.route, diagnose=args.diagnose_confirm)
    print(json.dumps({"result": result, "salesforce_writeback": "not_performed"}, separators=(",", ":")))
    return 0


# --- Production CE-only LIVE CREATE (docs/53, docs/45 D1-D3) -----------------------------------------------------------
# The guarded live create. Unreachable while EITHER hard-coded constant (PRODUCTION_RUNNER_SUPPORTED,
# PRODUCTION_DRY_RUN_SUPPORTED) is False: its first steps are the dry-run flag check and the live production target, before
# any Salesforce read, browser or network call. Started only by the dashboard after the owner's typed confirmation
# (``--owner-go``). One create click, no retry; the approval is consumed by the create; the result is a redacted record.
# It never writes Salesforce: the separate UUID write is a dashboard step with its own confirmation (decision D3).
def _pcr_note(reference: str, step: str, outcome: str, stamp: Any) -> None:
    """One milestone of a live create's checks for the dashboard bar (owner request 2026-11-03). Best effort: a progress
    file that cannot be written never changes the run. Codes and counts only."""
    try:
        run_progress.record_milestone(PROGRESS_PATH, reference, {"t": stamp().strftime(PDR_STAMP), "step": step,
                                                                 "outcome": outcome})
    except Exception:
        pass


def _pcr_line(result: str, **extra: Any) -> str:
    return json.dumps({"result": result, **extra, "salesforce_writeback": "not_performed"}, separators=(",", ":"))


def _pcr_prior_records(parent: Path, reference: str) -> Any:
    """Every record of this CO, or None when any record cannot be read (run() then refuses: prior_records_invalid)."""
    try:
        return [production_create_record.load(path) for path in production_create_record.list_records(parent, reference)]
    except Exception:
        return None


PINNED_SF_ALIAS = "surface-onboarding"  # production paths never take the alias from the environment


def _pcr_org_problem(environ: Any, probe: Any = None) -> str | None:
    """Pin the Salesforce org by Id (first 15 chars, the dashboard's own rule). The expected Id comes from
    SURFACE_SF_EXPECTED_ORG_ID, else the launcher's salesforce-expected-org-id.txt; with neither the run REFUSES."""
    expected = str(environ.get("SURFACE_SF_EXPECTED_ORG_ID", "")).strip()
    if not expected:  # the repo convention: the launcher's file, read only, never written here
        base = str(environ.get("LOCALAPPDATA", "")).strip()
        try:
            expected = (Path(base) / "SurfaceOnboarding" / "salesforce-expected-org-id.txt").read_text(encoding="ascii").strip() if base else ""
        except (OSError, ValueError):
            expected = ""
    if not re.fullmatch(r"[A-Za-z0-9]{15}(?:[A-Za-z0-9]{3})?", expected):
        return "salesforce_org_not_pinned"  # no expected org Id (or a malformed one): the runner refuses, never skips the pin
    try:
        rows = (probe or (lambda: _sf_records(ORG_ID_QUERY)))()
        org = rows[0].get("Id") if isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict) else None
    except Exception:
        return "salesforce_org_not_pinned"
    return None if isinstance(org, str) and len(org) >= 15 and org[:15] == expected[:15] else "salesforce_org_not_pinned"


def _pcr_selected_country_code(page: Any) -> str | None:
    """The ISO-2 value of the selected Country option (what the form submits), else None."""
    try:
        control = page.locator('select[name="accountCountry"]')
        value = control.first.evaluate("(el) => el.value") if control.count() == 1 else None
    except Exception:
        return None
    return value if isinstance(value, str) and re.fullmatch(r"[A-Z]{2}", value) else None


# The live reads run with the form closed right before it opens; the consume and the click must follow within this bound.
PCR_PRE_FORM_MAX_AGE = timedelta(seconds=180)
# Owner request 2026-12-30 (CO-0920, 50 domains). One live search is one page reload, about 6 s, so more than about 20 domains can never
# be searched AND typed inside the 180 s above: such a CO would always stop at ``duplicate_check_stale``. Above
# ``PCR_SINGLE_PASS_DOMAINS`` the run searches the other domains first (``PCR_WIDE_MAX_AGE``), then the session, the control tenant, the
# tenant name and the primary domain (Case 3: also the CE email domain) again right before the form opens, inside the unchanged 180 s.
# At or below it nothing changes. ``PCR_MAX_LIVE_DOMAINS`` refuses before any browser what would go stale anyway.
PCR_SINGLE_PASS_DOMAINS = 12
PCR_WIDE_MAX_AGE = timedelta(minutes=20)
PCR_MAX_LIVE_DOMAINS = 150


def _pcr_search(page: Any, value: str, form_open: bool = False) -> Any:
    return _pdr_reader(page).search(value, form_open=form_open)


def _pcr_live_duplicate_problem(page: Any, tenant_name: str, primary_domain: str, control: Any = None,
                                extras: dict[str, Any] | None = None, *, form_open: bool = False) -> str | None:
    """The live BackOffice duplicate pre-check, right before the click: session, POSITIVE CONTROL, name search, domain search, demo list.

    Read-only reads through the page's own table request and the request guard, always with the Add Account form CLOSED
    (owner decision 2026-10-18: ``form_open`` reads are refused by the reader). The clone is only a hint: this re-checks BackOffice itself by exact
    name (with the " - CE Only" suffix) and by primary domain, plus the demo-domain rule. The generic search filter is
    unproven for domains, so first the SAME two searches are run for a control tenant taken from the fresh clone and must
    return it (otherwise ``search_unproven``: an empty target result is never a clearance). Any match, ambiguity or error
    refuses (the first reason code). Only a hash of the control name is recorded.
    """
    import hashlib

    from integration.onboarding import production_create_live as live

    session = _pdr_session_problem(page, form_open=form_open)
    if session:
        return session
    if isinstance(control, dict) and isinstance(control.get("name"), str) and extras is not None:
        extras["search_control"] = hashlib.sha256(control["name"].casefold().encode("utf-8")).hexdigest()[:16]
    if not (isinstance(control, dict) and isinstance(control.get("name"), str) and isinstance(control.get("domain"), str)):
        control_replies = (None, None)
    else:
        control_replies = (_pcr_search(page, control["name"], form_open), _pcr_search(page, control["domain"], form_open))
    name_reply, domain_reply = _pcr_search(page, tenant_name, form_open), _pcr_search(page, primary_domain, form_open)
    demo = _pdr_reader(page).demo_reply([primary_domain])
    return live.checked_duplicate_problem(control, control_replies, name_reply, domain_reply, demo, tenant_name,
                                          primary_domain)


def _pcr_live_duplicate_problems(page: Any, tenant_name: str, domains: tuple[str, ...], control: Any = None,
                                 extras: dict[str, Any] | None = None, sibling_names: tuple[str, ...] = ()) -> str | None:
    """``_pcr_live_duplicate_problem`` over the name and EVERY domain; the first reason (in domain order).

    Owner request 2026-12-14 (CO-0895, 8 domains: two passes took 7.5 min and the pre-form reads went stale): the session
    check, the two positive-control searches and the tenant-name search run ONCE per pass, then each domain is searched
    once; every domain still gets the same verdict (control, name, its own domain reply, demo list) as before. The same
    reads, never repeated: 3 + 1 + n table reads instead of 5 x n.
    """
    import hashlib

    from integration.onboarding import production_create_live as live

    if not domains:
        return "duplicate_check_unavailable"  # never a clearance without a domain to check
    session = _pdr_session_problem(page)
    if session:
        return session
    if isinstance(control, dict) and isinstance(control.get("name"), str) and extras is not None:
        extras["search_control"] = hashlib.sha256(control["name"].casefold().encode("utf-8")).hexdigest()[:16]
    if not (isinstance(control, dict) and isinstance(control.get("name"), str) and isinstance(control.get("domain"), str)):
        control_replies: tuple[Any, Any] = (None, None)
    else:
        control_replies = (_pcr_search(page, control["name"]), _pcr_search(page, control["domain"]))
    problem = live.control_problem(control, control_replies[0], control_replies[1])
    if problem is not None:
        return problem  # an unproven search is never a clearance: no target search is worth making
    name_reply = _pcr_search(page, tenant_name)
    if live.live_row_named(name_reply, sibling_names):  # Surface-only: a CE-only tenant of the same customer
        return "duplicate_in_production"
    reader = _pdr_reader(page)
    for domain in domains:
        problem = live.checked_duplicate_problem(control, control_replies, name_reply, _pcr_search(page, domain),
                                                 reader.demo_reply([domain]), tenant_name, domain)
        if problem is not None:
            return problem
    return None


def _plan_alternates(texts: dict[str, Any]) -> tuple[str, ...]:
    """The alternate domains the plan types (``()`` when it types none); a malformed value raises ``alternate_domains_invalid``."""
    value = texts.get(production_dry_run.ALTERNATE_DOMAINS_LABEL)
    if value is None or (isinstance(value, str) and not value.strip()):
        return ()
    found = production_dry_run.alternate_domains(value)
    if found is None:
        raise ValueError("alternate_domains_invalid")
    return found


def case3_live_intended(source: Case3FillSource, plan: dict[str, Any], run_day: date | None = None) -> dict[str, Any]:
    """The Case 3 ``intended`` values of the live create: ``case3_intended`` fed from the SAME fill plan the form is typed from.

    The tier comes from the plan's scanning interval (Monthly = Go, Weekly = Prime) and the subdomain count the form will type must be
    the one the tier rule gives, so the typed form, the expected create body and the expected readback can never disagree.
    Raises ValueError with a fixed code (never a value).
    """
    texts = {" ".join(str(key).split()): value for key, value in plan["texts"].items()}
    built = _surface_tenant_intended(source, plan, texts, case3_contract.case3_intended,
                                     ce_email_domains=texts["Leaked Credentials scanned domains (Comma Separated Values)"])
    if built["leaked_domain"] != source.ce_email_domain:
        raise ValueError("case3_tier_values_mismatch")  # the typed form and the contract values must agree
    return built


def surface_live_intended(source: SurfaceFillSource, plan: dict[str, Any], run_day: date | None = None) -> dict[str, Any]:
    """The Surface-only ``intended`` values of the live create (owner request 2026-12-30, CO-0920): the Case 3 rules without the
    Credential Exposure domain. A plan that turns Leaked Credentials on, or carries its domains or interval, is refused."""
    texts = {" ".join(str(key).split()): value for key, value in plan["texts"].items()}
    if (plan["checkboxes"].get("leakedCredentialsAllowed") is not False
            or "Leaked Credentials scanned domains (Comma Separated Values)" in texts
            or "Leaked Credentials scanning interval" in plan["selects"]):
        raise ValueError("case3_tier_values_mismatch")
    return _surface_tenant_intended(source, plan, texts, surface_contract.surface_intended)


def _surface_tenant_intended(source: Any, plan: dict[str, Any], texts: dict[str, Any], build: Any, **extra: Any) -> dict[str, Any]:
    """The values Case 3 and Surface-only share, read from the fill plan and checked against the source (fixed codes only)."""
    tier = {"Monthly": "Go", "Weekly": "Prime"}.get(plan["selects"].get("Scanning interval"))
    end = plan["license_end"]
    built = build(
        tenant_name=texts["Company name"], main_domain=texts["Company primary domain"],
        user_email_domain=texts["User email domains (Comma Separated Values)"],
        license_end=end.isoformat() if isinstance(end, date) else end, tier=tier,
        first_name=texts.get("First name"), last_name=texts.get("Last name"),
        organization_email=texts.get("Organization Email"), alternate_domains=_plan_alternates(texts), **extra)
    if built["alternate_domains"] != tuple(source.alternate_domains):
        raise ValueError("case3_tier_values_mismatch")  # the typed alternate domains are exactly the CO's own (2026-11-02)
    if texts.get("Number of subdomains") != str(built["subdomains_number"]) or texts["Company name"] != source.tenant_name:
        raise ValueError("case3_tier_values_mismatch")  # also: the typed name is the one the approval is bound to
    if texts.get("User email domains (Comma Separated Values)") != built["email_domain"]:
        raise ValueError("case3_tier_values_mismatch")  # the typed form and the contract values must agree
    return built


PCR_EDIT_RESPONSE_MS = 30_000
PCR_EDIT_TITLE_TEXT = "EDIT ACCOUNT"  # the Edit dialog's static title as SHOWN (owner screenshots 2026-11-13)
# CO-0895 2026-12-14 diagnostics: the exact text "EDIT ACCOUNT" is not in the DOM (0 matches; shown upper-case by CSS), so
# the title is matched case-insensitively.
PCR_EDIT_TITLE_PATTERN = re.compile(r"^\s*edit account\s*$", re.IGNORECASE)
PCR_EDIT_OPTION_POLLS = 10  # x 500 ms: the operator options load after typing
PCR_EDIT_REREADS = 3        # x 2 s: the row re-read after the edit reply


PCR_EDIT_DIAG_CAP = 99


def _pcr_error_word(exc: BaseException) -> str:
    """The exception's class name only (e.g. ``TimeoutError``): never its message, which may quote page text."""
    name = type(exc).__name__
    return name if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,40}", name) else "Error"


def _pcr_edit_snapshot(page: Any) -> dict[str, str]:
    """Counts-only picture of the Edit Account dialog when the edit stops (owner request 2026-12-14, CO-0895: the post-create
    edit has stopped on every live run and nothing said why). Each value is a small number, "true"/"false" or "?" (unreadable);
    never a label, a value, an option text or page text."""
    from integration.onboarding import production_create_live as live

    def count(make: Any) -> str:
        try:
            return str(min(int(make().count()), PCR_EDIT_DIAG_CAP))
        except Exception:
            return "?"

    def flag(make: Any) -> str:
        try:
            located = make()
            return "true" if located.count() and located.first.is_visible() else "false"
        except Exception:
            return "?"

    def expanded() -> str:
        try:
            value = page.locator(OPERATOR_ACCOUNT_INPUT_SELECTOR).first.get_attribute("aria-expanded")
        except Exception:
            return "?"
        return value if value in ("true", "false") else "none"

    return {
        "dialogs": count(lambda: page.get_by_role("dialog")),
        "edit_titles": count(lambda: page.get_by_text(PCR_EDIT_TITLE_PATTERN)),
        "listboxes": count(lambda: page.get_by_role("listbox")),
        "options_all": count(lambda: page.get_by_role("option")),
        "operator_inputs": count(lambda: page.locator(OPERATOR_ACCOUNT_INPUT_SELECTOR)),
        "operator_expanded": expanded(),
        "advanced_buttons": count(lambda: page.get_by_text(production_dry_run.ADVANCED_BUTTON_TEXT, exact=True)),
        "advanced_visible": flag(lambda: page.get_by_text(production_dry_run.ADVANCED_BUTTON_TEXT, exact=True)),
        "scan_labels": count(lambda: page.get_by_text(production_dry_run.MAX_SCAN_DURATION_LABEL, exact=True)),
        "cancel_buttons": count(lambda: page.get_by_role("button", name="Cancel", exact=True)),
        "confirm_buttons": count(lambda: page.get_by_role("button", name=live.CONFIRM_LABEL, exact=True)),
    }


def _pcr_selected_operators(page: Any) -> list[str] | None:
    """The chip labels of the Operator Account select (``react-select``), or None when they cannot be read."""
    try:
        labels = page.locator(OPERATOR_ACCOUNT_INPUT_SELECTOR).first.evaluate(
            """el => {
                const box = el.closest('[class*="container"]') || el.parentElement;
                if (!box) return null;
                const chips = box.querySelectorAll('[class*="multiValue"], [class*="multi-value"]');
                const out = [];
                chips.forEach(chip => {
                    if (chip.parentElement && chip.parentElement.closest('[class*="multiValue"], [class*="multi-value"]')) return;
                    out.push((chip.innerText || '').replace(/\\u00d7\\s*$/, '').trim());
                });
                return out;
            }""")
    except Exception:
        return None
    return [" ".join(str(label).split()) for label in labels] if isinstance(labels, list) else None


def _pcr_option_labels(page: Any) -> list[str]:
    """The labels of the Operator Account options currently listed (react-select ``role=option``); [] when none load."""
    options = page.get_by_role("option")
    labels: list[str] = []
    for _ in range(PCR_EDIT_OPTION_POLLS):
        try:
            labels = [" ".join(str(text).split()) for text in options.all_inner_texts()]
        except Exception:
            labels = []
        if labels:
            break
        page.wait_for_timeout(500)
    return labels


def _pcr_candidate_labels(page: Any, candidates: list[str]) -> list[str]:
    """The candidate labels shown exactly once on the page while the list is open (polled while the options load)."""
    found: list[str] = []
    for _ in range(PCR_EDIT_OPTION_POLLS):
        found = []
        for label in candidates:
            try:
                if page.get_by_text(label, exact=True).count() == 1:
                    found.append(label)
            except Exception:
                continue
        if found:
            break
        page.wait_for_timeout(500)
    return found


def _pcr_pick_operator(page: Any, operator: str, diag: dict[str, str] | None = None) -> tuple[str | None, str | None]:
    """Select the one option that is the same person as ``operator`` (the Technical Advisor, owner decision 2026-11-13: accents,
    case, punctuation and the word "Operator" ignored) in the empty Operator Account select.

    ``(picked label, None)`` when selected; ``(None, code)`` otherwise. ``edit_operator_not_found`` / ``edit_operator_ambiguous``
    leave the select empty (the caller may still save the other value); any other code stops the edit."""
    from integration.onboarding import production_case3_edit as edit

    control = page.locator(OPERATOR_ACCOUNT_INPUT_SELECTOR)
    try:
        if control.count() != 1:
            return None, "edit_operator_control_absent"
    except Exception:
        return None, "edit_operator_control_absent"
    if _verify_operator_account_empty(page) is not None:
        return None, "edit_operator_not_empty"
    def expanded() -> str:
        try:
            value = control.first.get_attribute("aria-expanded")
        except Exception:
            return "?"
        return value if value in ("true", "false") else "none"

    def close_menu() -> bool:
        """Close the operator list without choosing anything; True unless it is proven still open.

        CO-0839 2026-11-13: never Tab (it can SELECT the focused option) and never Escape (it could close the form).
        CO-0895 2026-12-14 (diagnostics + owner HAR): the title click never happened (no exact "EDIT ACCOUNT" in the DOM), the
        list stayed open (aria-expanded true) and covered "Advanced options" and Cancel. Now: blur the search input first (the
        react-select closes its menu on blur and selects nothing), then the title, matched case-insensitively."""
        outcome = "not_tried"
        try:
            control.first.evaluate("el => el.blur()")
            outcome = "blurred"
        except Exception as exc:
            outcome = "blur_failed_" + _pcr_error_word(exc)
        state = expanded()
        if state != "false":  # open, or not proven closed: the title click too (it selects nothing)
            try:
                title = page.get_by_text(PCR_EDIT_TITLE_PATTERN)
                titles = title.count()
                if titles == 1:
                    title.first.click(timeout=FIELD_TIMEOUT_MS)
                    outcome += "_title_clicked"
                else:
                    outcome += "_titles_" + str(min(titles, PCR_EDIT_DIAG_CAP))
            except Exception as exc:
                outcome += "_title_failed_" + _pcr_error_word(exc)
            state = expanded()
        if diag is not None:  # 2026-12-14 diagnostics: did the list close (counts and fixed words only)
            diag["menu_close"] = outcome
            diag["menu_after_close"] = state
            try:
                diag["listboxes_after_close"] = str(min(page.get_by_role("listbox").count(), PCR_EDIT_DIAG_CAP))
            except Exception:
                diag["listboxes_after_close"] = "?"
        return state != "true"

    try:
        control.first.click(timeout=FIELD_TIMEOUT_MS)
        label, code, by_role = None, "edit_operator_not_found", True
        typed = edit.search_text(operator)
        for term in dict.fromkeys((typed, typed.split(" ")[0] if typed else "")):  # full name, then the first name only
            if not term:
                continue
            control.first.fill(term, timeout=FIELD_TIMEOUT_MS)
            # CO-0839 2026-11-13: 99+ role=option items that were not the operator list (another select's hidden options):
            # only labels that name an operator count, and the exact candidate labels are tried when they do not match.
            shown_all = _pcr_option_labels(page)
            listed = [text for text in shown_all if "operator" in text.casefold()]
            if diag is not None:
                diag["option_items"] = str(min(len(listed), 99))
                diag["option_items_all"] = str(min(len(shown_all), PCR_EDIT_DIAG_CAP))  # before the "operator" filter
                diag["search_terms"] = str(int(diag.get("search_terms", "0")) + 1)
            label, code = edit.pick_operator(listed, operator)
            by_role = label is not None
            if label is None and code != "edit_operator_ambiguous":
                shown = _pcr_candidate_labels(page, edit.label_candidates(operator))
                if diag is not None:
                    diag["candidate_labels"] = str(len(shown))
                label, code = edit.pick_operator(shown, operator)
            if label is not None or code == "edit_operator_ambiguous":
                break
        if label is None:
            control.first.fill("", timeout=FIELD_TIMEOUT_MS)
            # An open list would cover "Advanced options" and Cancel: stop rather than click behind it.
            return (None, code) if close_menu() else (None, "edit_operator_menu_open")
        options = (page.get_by_role("option", name=label, exact=True) if by_role
                   else page.get_by_text(label, exact=True))
        if options.count() != 1:
            control.first.fill("", timeout=FIELD_TIMEOUT_MS)
            return (None, "edit_operator_ambiguous") if close_menu() else (None, "edit_operator_menu_open")
        options.first.click(timeout=FIELD_TIMEOUT_MS)
        if not close_menu():
            return None, "edit_operator_menu_open"
    except Exception as exc:
        if diag is not None:
            diag["operator_error"] = _pcr_error_word(exc)
        close_menu()
        return None, "edit_operator_select_failed"
    chips = _pcr_selected_operators(page)
    if chips is not None and chips != [label]:
        return None, "edit_operator_select_failed"  # unreadable chips are left to the row re-read after the save
    return label, None


def _pcr_case3_edit(page: Any, guard: Any, intended: dict[str, Any], expected_row: dict[str, Any], account_id: str,
                    operator: str | None, record: Any, diag: dict[str, str] | None = None,
                    scan_hours: int | None = None, note: Any = None) -> str:
    """The one Edit Account after a verified Case 3 create (owner go 2026-11-02): Operator "<Technical Advisor> Operator" and
    Maximum scan Duration 90, then ONE Confirm and a row re-read (``production_case3_edit``).

    Same tenant only: the row is found by name and domain and must carry the verified Account ID; the guard lets exactly one
    ``POST /account/{that id}/edit`` through. Nothing else in the form is touched. Every stop before the Confirm cancels the
    form (nothing saved); after it the result is recorded and never repeated. ``record(result)`` writes the result line."""
    from integration.onboarding import production_case3_edit as edit
    from integration.onboarding import production_create_live as live

    name = intended["tenant_name"]
    hours = edit.SCAN_HOURS if scan_hours is None else scan_hours  # owner 2026-11-13: CE-only 24, with Surface 90

    def mark(step: str, outcome: str = "ok") -> None:  # progress bar milestones (owner request 2026-11-13); never raises
        if note is not None:
            try:
                note(step, outcome)
            except Exception:
                pass

    def read() -> Any:
        return _pdr_reader(page, in_app=False).readback(name)

    try:
        before = edit.before_edit(read(), intended, account_id, operator, hours)
    except Exception:
        before = "edit_row_unavailable"
    if before != "ok":
        return before

    stage = {"at": "open_row"}  # 2026-12-14 diagnostics: the last action started before a stop (a fixed word)

    def stop(code: str, exc: BaseException | None = None) -> str:
        if diag is not None:  # owner request 2026-12-14 (CO-0895): say why, counts and fixed words only
            diag["stop_stage"] = stage["at"]
            if exc is not None:
                diag["stop_error"] = _pcr_error_word(exc)
                # Owner request 2026-12-18 (CO-0906 stopped at open_row with no detail): which of the row / menu / Edit
                # clicks failed and the row and menu-button COUNTS _open_row_action attached (fixed words and integers only).
                click = getattr(exc, "row_action_stage", None)
                if click in ("row", "menu", "item"):
                    diag["stop_row_click"] = click
                counts = getattr(exc, "row_action_counts", None)
                if isinstance(counts, dict):
                    for key in ("rows", "matching_rows", "menu_buttons"):
                        if type(counts.get(key)) is int:
                            diag["stop_" + key] = str(counts[key])
            try:
                diag.update({"stop_" + key: value for key, value in _pcr_edit_snapshot(page).items()})
            except Exception:
                diag["stop_snapshot"] = "?"
        closed = _spycloud_cancel(page)
        if diag is not None:
            diag["cancel"] = "closed" if closed else "not_proven"
        return code if closed else code + "_form_left_open"

    try:
        _open_row_action(page, name, SPYCLOUD_EDIT_SELECTOR)
    except Exception as exc:
        return stop("edit_form_unavailable", exc)
    stage["at"] = "wait_form"
    confirm = page.get_by_role("button", name=live.CONFIRM_LABEL, exact=True)
    try:
        for _ in range(PCR_EDIT_OPTION_POLLS):
            if confirm.count() == 1 and page.locator(OPERATOR_ACCOUNT_INPUT_SELECTOR).count() == 1:
                break
            page.wait_for_timeout(500)
        else:
            if diag is not None:  # CO-0841 2026-11-05: which part never showed (counts only, never page text)
                try:
                    diag.update(confirm_buttons=str(confirm.count()),
                                operator_inputs=str(page.locator(OPERATOR_ACCOUNT_INPUT_SELECTOR).count()),
                                dialogs=str(page.get_by_role("dialog").count()))
                except Exception:
                    pass
            return stop("edit_form_unavailable")
    except Exception as exc:
        return stop("edit_form_unavailable", exc)
    mark("op_form_open")
    picked = None
    if not operator:
        mark("op_operator", "none")
    if operator:
        stage["at"] = "operator"
        picked, problem = _pcr_pick_operator(page, operator, diag)
        mark("op_operator", "picked" if picked else "unmatched" if problem in ("edit_operator_not_found",
                                                                               "edit_operator_ambiguous") else "failed")
        if problem in ("edit_operator_not_found", "edit_operator_ambiguous"):
            # Owner decision 2026-11-13: no single matching operator never blocks the rest; the owner assigns it by hand.
            if diag is not None:
                diag["operator"] = "unmatched"
        elif problem:
            return stop(problem)
    label = production_dry_run.MAX_SCAN_DURATION_LABEL
    try:
        stage["at"] = "scan_lookup"
        control = _pdr_advanced_text(page, label)
        # Owner request 2026-12-18 (max scan field): the CE-only Edit form has no Maximum scan Duration even with "Advanced
        # options" open (CO-0843, 2026-11-13) and its own value is already 24, so a CE-only edit no longer clicks "Advanced
        # options" at all: that click was the only step left that could stop it (CO-0895 timed out there behind the operator
        # list). Case 3 (90 h) still opens it; the re-read after the save stays strict for both.
        if control is None and hours != edit.CE_ONLY_SCAN_HOURS:  # open "Advanced options" (one or two sections) until the duration control shows
            expanders = page.get_by_text(production_dry_run.ADVANCED_BUTTON_TEXT, exact=True)
            for index in range(min(expanders.count(), 2)):
                stage["at"] = "advanced_click_" + str(index + 1)
                expanders.nth(index).click(timeout=FIELD_TIMEOUT_MS)
                stage["at"] = "scan_lookup_after_" + str(index + 1)
                control = _pdr_advanced_text(page, label)
                if control is not None:
                    break
        if control is None and hours == edit.CE_ONLY_SCAN_HOURS:
            # CO-0843 2026-11-13: the CE-only Edit form shows no Maximum scan Duration; the owner's CO-0845 edit still sent
            # campaignsTimeoutInHours 24 (the form's own value). Nothing to type; the re-read after the save must show 24.
            if diag is not None:
                diag["scan_control"] = "absent_form_default"
            mark("op_scan", "form_default")
        elif control is None or not control.first.is_enabled():
            mark("op_scan", "absent")
            return stop("edit_scan_control_absent")
        else:
            stage["at"] = "scan_fill"
            control.first.fill(str(hours), timeout=FIELD_TIMEOUT_MS)
            if control.first.input_value() != str(hours):
                mark("op_scan", "mismatch")
                return stop("edit_fill_mismatch")
            mark("op_scan", "set")
        stage["at"] = "chips"
        chips = _pcr_selected_operators(page)
        # A chip reader that sees nothing ([] / None) is not proven on this form, so it never blocks; any chip that is not
        # exactly ours does. The re-read after the save is strict both ways (production_case3_edit.after_edit).
        if chips and chips != ([picked] if picked else []):
            # CO-0839 2026-11-13: never save an operator we did not choose (or any operator when none matched).
            if diag is not None:
                diag["chips_before_confirm"] = "unreadable" if chips is None else str(len(chips))
            return stop("edit_operator_unexpected")
        stage["at"] = "confirm_check"
        if confirm.count() != 1 or not confirm.first.is_enabled():
            if diag is not None:
                try:
                    diag.update(confirm_buttons=str(confirm.count()),
                                confirm_enabled=str(bool(confirm.count() == 1 and confirm.first.is_enabled())).lower())
                except Exception:
                    pass
            return stop("edit_confirm_unavailable")
    except Exception as exc:
        return stop("edit_scan_control_absent", exc)
    try:
        record("write_started")
    except Exception:
        return stop("edit_record_failed")
    guard.arm_edit(account_id)
    try:
        with page.expect_response(lambda r: live.edit_request_id(r.request.method, r.url) is not None,
                                  timeout=PCR_EDIT_RESPONSE_MS) as info:
            confirm.first.click(timeout=FIELD_TIMEOUT_MS)
        response = info.value
    except Exception:
        return "edit_id_mismatch" if guard.edit_blocked else "edit_save_no_signal"  # never clicked again
    finally:
        guard.disarm_edit()
    problem = edit.edit_response_problem(response.request.method, live.edit_request_id(response.request.method, response.url),
                                         response.status, account_id)
    mark("op_saved", "ok" if not problem else problem)
    if problem:
        return problem
    verdict = "edit_saved_unverified"
    for _ in range(PCR_EDIT_REREADS):
        page.wait_for_timeout(2_000)
        try:
            verdict = edit.after_edit(read(), intended, expected_row, account_id, picked, hours)
        except Exception:
            verdict = "edit_saved_unverified"
        if verdict not in ("edit_saved_unverified", "edit_values_not_kept"):
            break
    if verdict == "edit_values_not_kept" and diag is not None:  # CO-0920 2026-12-30: the result line did not say which value it was
        try:
            diag.update(edit.kept_words(read(), intended, account_id))
        except Exception:
            pass
    mark("op_verified", verdict)
    return verdict


def _pcr_case3_edit_step(page: Any, guard: Any, parent: Path, reference: str, intended: dict[str, Any],
                         strict_state: dict[str, Any], source: Any, stamp: Any, scan_hours: int | None = None,
                         technical_advisor: str | None = None) -> str:
    """Run ``_pcr_case3_edit`` once after a verified create and record its result (never raises; never repeated: the run ends
    after it, and a new run needs a new approval and an uncreated CO). Case 3: 90 h; CE-only (owner 2026-11-13): 24 h with
    ``technical_advisor`` read by ``_pcr_technical_advisor``."""
    from integration.onboarding import case3_followup
    from integration.onboarding import production_case3_edit as edit

    advisor = technical_advisor if technical_advisor is not None else getattr(source, "technical_advisor", "")
    operator = edit.operator_name(advisor)
    detail = {"operator": "named" if operator else "unknown"}

    def record(result: str) -> None:
        case3_followup._record(parent, reference, edit.STEP, result, stamp(), detail)

    account_id = strict_state.get("account_id")
    if not isinstance(account_id, str) or not re.fullmatch(SURFACE_ACCOUNT_ID_PATTERN, account_id):
        result = "edit_account_id_unknown"
    else:
        diag: dict[str, str] = {}
        clock = stamp if callable(stamp) else (lambda: datetime.now(timezone.utc))
        _op_note(reference, "op_start", "after_create", clock)
        _op_note(reference, "op_tenant_found", "ok", clock)
        try:
            result = _pcr_case3_edit(page, guard, intended, strict_state["expected"], account_id, operator, record, diag,
                                     scan_hours, lambda step, outcome: _op_note(reference, step, outcome, clock))
        except Exception:
            result = "edit_failed"
        detail.update(diag)
    if result == edit.VERIFIED and operator is None:
        result = "edit_operator_unknown"  # the hours are set; the operator is left for the Technical Advisor
    elif result == edit.VERIFIED and detail.get("operator") == "unmatched":
        result = edit.UNMATCHED  # the hours are set; no single BackOffice operator matched: assign it by hand
    try:
        record(result)
    except Exception:
        pass
    _op_note(reference, "op_result", result, lambda: datetime.now(timezone.utc))
    return result


PCR_SCAN_NOW_RESPONSE_MS = 20_000
PCR_SCAN_NOW_REREADS = 8


def _pcr_case3_scan_now(page: Any, guard: Any, intended: dict[str, Any], account_id: str, record: Any,
                        diag: dict[str, str]) -> str:
    """The one "Scan now" after a verified Case 3 create (owner request 2026-11-05, CO-0841): the tenant's row menu item
    "Scan now", exactly like the owner's manual start. Same tenant only (row found by name and domain, carrying the verified
    Account ID); the guard lets exactly one ``POST /account/{that id}/campaign/executeReconCampaign`` through. Skipped when the
    row already shows a scan. Never clicked twice; the result is recorded."""
    from integration.onboarding import production_case3_scan_now as scan_now
    from integration.onboarding import production_contract
    from integration.onboarding import production_create_live as live

    name = intended["tenant_name"]

    def row() -> Any:
        reply = _pdr_reader(page, in_app=False).readback(name)
        status = reply.get("status") if isinstance(reply, dict) else None
        if status in (401, 403):
            raise RuntimeError("scan_now_session_expired")
        rows = reply.get("rows") if isinstance(reply, dict) else None
        if status != 200 or not isinstance(rows, list):
            raise RuntimeError("scan_now_row_unavailable")
        found, _code = production_contract.select_unique_row(rows, str(name), str(intended.get("primary_domain") or ""))
        if found is None or found.get("id") != account_id:
            raise RuntimeError("scan_now_row_not_found")
        return found

    try:
        if scan_now.started(row()):
            return scan_now.ALREADY
    except RuntimeError as error:
        return str(error)
    except Exception:
        return "scan_now_row_unavailable"
    label = re.compile(r"^\s*" + re.escape(scan_now.MENU_LABEL) + r"\s*$", re.IGNORECASE)
    try:  # the row, its menu, then exactly one item whose text is "Scan now" and whose token names nothing destructive
        page.locator("tr, [role='row']").filter(has_text=name).first.click(timeout=FIELD_TIMEOUT_MS)
        page.locator(SCAN_EXEC_ROW_MENU_SELECTOR).first.click(timeout=FIELD_TIMEOUT_MS)
        items = page.locator(ROW_MENU_ITEMS_SELECTOR).filter(has_text=label)
        for _ in range(6):
            if items.count():
                break
            page.wait_for_timeout(500)
        count = items.count()
        if count != 1:
            try:
                tokens = [token for token in page.locator(ROW_MENU_ITEMS_SELECTOR).evaluate_all(
                    "els => els.map(e => e.getAttribute('data-am'))") if scan_now.menu_token_allowed(token)]
                diag["menu_items"] = ",".join(tokens)[:300]  # grid tokens only (Button-Grid_...), never row text
            except Exception:
                pass
            page.keyboard.press("Escape")
            return "scan_now_item_not_found" if count == 0 else "scan_now_item_ambiguous"
        token = items.first.get_attribute("data-am")
        diag["menu_item"] = token if isinstance(token, str) and scan_now.MENU_TOKEN.fullmatch(token) else "unreadable"
        if not scan_now.menu_token_allowed(token):
            page.keyboard.press("Escape")
            return "scan_now_item_not_allowed"
    except Exception:
        return "scan_now_menu_unavailable"
    try:
        record("write_started")
    except Exception:
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
        return "scan_now_record_failed"
    guard.arm_scan_now(account_id)
    try:
        with page.expect_response(lambda r: live.scan_now_request_id(r.request.method, r.url) is not None,
                                  timeout=PCR_SCAN_NOW_RESPONSE_MS) as info:
            items.first.click(timeout=FIELD_TIMEOUT_MS)
        response = info.value
    except Exception:
        try:  # CO-0920 2026-12-30: one click, no request. Which window stood there (counts only), so the next run explains it
            diag["dialogs_after_click"] = str(page.get_by_role("dialog").count())
            diag["confirm_buttons_after_click"] = str(page.get_by_role("button", name=re.compile(
                r"^\s*(confirm|yes|start|scan now|run|ok)\s*$", re.IGNORECASE)).count())
        except Exception:
            pass
        return "scan_now_id_mismatch" if guard.scan_blocked else "scan_now_no_signal"  # never clicked again
    finally:
        guard.disarm_scan_now()
    problem = scan_now.response_problem(response.request.method, live.scan_now_request_id(response.request.method, response.url),
                                        response.status, account_id)
    if problem:
        return problem
    for _ in range(PCR_SCAN_NOW_REREADS):
        page.wait_for_timeout(2_000)
        try:
            if scan_now.started(row()):
                return scan_now.VERIFIED
        except Exception:
            continue
    return "scan_now_unverified"


PCR_DISCARD_SETTLE_MS = 1_000


def _pcr_discard_open_form(page: Any) -> bool:
    """Close an Edit Account form the edit step left open WITHOUT saving it (owner request 2026-12-14, CO-0895: the scan was
    skipped because the form stayed open, and the owner had to start it by hand). The BackOffice page is reloaded: a reload
    is a GET, the unsaved form is discarded, and the edit is no longer armed in the guard, so no edit request can go out.
    True only when afterwards neither the dialog's title nor a Confirm button is on the page (a reload that was held back,
    e.g. by a "leave page?" prompt that Playwright dismisses, leaves the form there: False, nothing else happens)."""
    from integration.onboarding import production_create_live as live

    try:
        page.reload(wait_until="domcontentloaded", timeout=SEARCH_RESPONSE_TIMEOUT_MS)
        page.wait_for_timeout(PCR_DISCARD_SETTLE_MS)
        return (page.get_by_text(PCR_EDIT_TITLE_PATTERN).count() == 0
                and page.get_by_role("button", name=live.CONFIRM_LABEL, exact=True).count() == 0)
    except Exception:
        return False


def _pcr_case3_scan_now_step(page: Any, guard: Any, parent: Path, reference: str, intended: dict[str, Any],
                             strict_state: dict[str, Any], edit_result: str, stamp: Any) -> str:
    """Run ``_pcr_case3_scan_now`` once after the post-create Edit Account and record its result (never raises). When the
    edit left its form open, the form is first discarded by a page reload (``_pcr_discard_open_form``, owner request
    2026-12-14); only when that cannot be proven is the scan skipped (recorded): a click could then land in that form."""
    from integration.onboarding import case3_followup
    from integration.onboarding import production_case3_scan_now as scan_now

    detail: dict[str, str] = {}

    def record(result: str) -> None:
        case3_followup._record(parent, reference, scan_now.STEP, result, stamp(), detail)

    account_id = strict_state.get("account_id")
    form_left_open = str(edit_result).endswith("_form_left_open")
    if form_left_open:
        detail["edit_form"] = "discarded_by_reload" if _pcr_discard_open_form(page) else "still_open"
    if not isinstance(account_id, str) or not re.fullmatch(SURFACE_ACCOUNT_ID_PATTERN, account_id):
        result = "scan_now_account_id_unknown"
    elif form_left_open and detail.get("edit_form") != "discarded_by_reload":
        result = "scan_now_skipped_form_open"
    else:
        try:
            result = _pcr_case3_scan_now(page, guard, intended, account_id, record, detail)
        except Exception:
            result = "scan_now_failed"
    try:
        record(result)
    except Exception:
        pass
    return result


def _pcr_finish_line(result: Any) -> str:
    """The one printed line of a live run: a result word or reason from the fixed enums and a record name only."""
    from integration.onboarding import production_create_live as live
    from integration.onboarding import production_create_ui as create_ui

    name = result.record_path.name if result.record_path else None
    word = create_ui.ui_status(result.outcome, result.reason)
    shown = word if word and word != create_ui.DRY_RUN_PASSED else live.live_known_reason(result.reason or "unexpected_error")
    line = _pcr_line(shown, outcome=result.outcome, record=name, record_error=result.record_error)
    return line if production_dry_run.line_problem(line) is None else _pcr_line("dry_run_line_not_redacted")


def _launch_os_name() -> str:
    """``os.name`` for the launch gate (tests patch this, never ``os.name`` itself)."""
    return os.name


def _read_production_executions(page: Any, tenant_name: str, account_id: str) -> dict[str, Any]:
    """Production: the same read-only Details > Duration Per Scan read (row, row menu, Details, tab; never a hazard item),
    capturing the app's own executions reply on the exact production origin for the verified account id."""
    return read_scan_executions(page, tenant_name, account_id, origin=production_probe.PRODUCTION_ORIGIN)


def _scan_check_line(result: str) -> str:
    return json.dumps({"result": result, "production_write": "not_performed", "salesforce_writeback": "not_performed"},
                      separators=(",", ":"))


# --- Case 3 primary user (owner request + HAR 2026-11-06, CO-0841) ------------------------------------------------------------
PRIMARY_USER_RESPONSE_MS = 20_000
PRIMARY_USER_SIGNED_IN = ("primary_user_ready",)


class PrimaryUserGuard(production_dry_run.DryRunRequestGuard):
    """Reads pass (dry-run rules) plus, for ONE tenant: its take-control GET, the Users table read, ONE add POST whose body
    equals the plan exactly (while armed), and giveUpControl (only ever gives privileges back). Every other write is
    aborted and counted; a second or different add is aborted (``add_mismatch``)."""

    def __init__(self, account_id: str, user: Any) -> None:
        super().__init__()
        self.account_id, self.user = account_id, user
        self.add_armed = self.add_used = False
        self.add_mismatch = self.add_blocked = self.control_other = 0

    def handle(self, route: Any) -> None:
        from integration.onboarding import production_case3_primary_user as primary

        try:
            method, url = str(route.request.method).upper(), str(route.request.url)
            body = getattr(route.request, "post_data", None)
        except Exception:
            route.abort()
            return
        if production_probe.url_origin(url) != production_probe.PRODUCTION_ORIGIN:
            super().handle(route)
            return
        path = production_probe.url_path(url) or ""
        target = primary.control_id(method, path)
        if target is not None:
            if target == self.account_id:
                route.continue_()
            else:
                self.control_other += 1
                route.abort()
            return
        if method == "POST" and path == primary.USERS_PATH and primary.users_list_body_ok(body):
            route.continue_()
            return
        if method == "POST" and path == primary.GIVE_UP_PATH:
            route.continue_()
            return
        if method == "POST" and path == primary.ADD_PATH:
            if self.add_armed and not self.add_used and primary.body_matches(body, self.user):
                self.add_used, self.add_armed = True, False  # disarmed before it continues: a repeat is aborted
                route.continue_()
            else:
                self.add_blocked += 1
                if self.add_armed and not primary.body_matches(body, self.user):
                    self.add_mismatch += 1
                route.abort()
            return
        super().handle(route)


def _primary_user_line(result: str, wrote: bool = False) -> str:
    return json.dumps({"result": result, "production_write": "performed" if wrote else "not_performed",
                       "salesforce_writeback": "not_performed"}, separators=(",", ":"))


def _pu_note(reference: str, step: str, outcome: str, clock: Any) -> None:
    """One milestone of the primary-user run for the dashboard bar (owner request 2026-11-11). Fixed step and result/state
    words only, never a name or an email. Best effort: a progress file that cannot be written never changes the run."""
    from integration.onboarding import primary_user_progress as pu_progress

    try:
        run_progress.record_milestone(PROGRESS_PATH, reference, {"t": clock().strftime(PDR_STAMP), "step": step,
                                                                 "outcome": pu_progress.safe_word(outcome)})
    except Exception:
        pass


def _pu_run_active(reference: str, moment: datetime) -> bool:
    """True while an earlier primary-user run of this CO recorded its start but no result, less than STALE_SECONDS ago
    (single-flight across a dashboard restart: the second click must not open a second BackOffice window)."""
    from integration.onboarding import primary_user_progress as pu_progress

    try:
        run = pu_progress.current_run(run_progress.read_milestones(PROGRESS_PATH, reference))
        if not run or any(e.get("step") == "pu_result" for e in run):
            return False
        started = datetime.strptime(str(run[0].get("t")), PDR_STAMP).replace(tzinfo=timezone.utc)
        return 0 <= (moment - started).total_seconds() < pu_progress.STALE_SECONDS
    except Exception:
        return False


def _pu_users_state(page: Any, user: Any, trigger: Any) -> str | None:
    """Run ``trigger`` and read the Users table reply it causes (in memory only): the user's state or None."""
    from integration.onboarding import production_case3_primary_user as primary

    def is_users(r: Any) -> bool:
        return (r.request.method.upper() == "POST" and production_probe.url_origin(r.url) == production_probe.PRODUCTION_ORIGIN
                and production_probe.url_path(r.url) == primary.USERS_PATH)

    with page.expect_response(is_users, timeout=PRIMARY_USER_RESPONSE_MS) as info:
        trigger()
    response = info.value
    if response.status != 200:
        return None
    try:
        return primary.user_state(response.json(), user)
    except Exception:
        return None


USER_MENU_SELECTOR = '[data-am="button-User_Icon"]'  # tenant app header (read 2026-11-11)
ADD_USER_MODAL_SELECTOR = ".administration-users-add-user"  # the Add User box (no role=dialog; read 2026-11-11)
ROLE_SELECT_SELECTOR = "select#roleNames"  # native select: Admin = "admin", Restricted Operator, Read Only
ROLE_ADMIN_VALUE = "admin"


def _pu_release(page: Any, diag: dict[str, str]) -> bool:
    """Give the tenant back (the page's own Give up control); True when giveUpControl answered 200."""
    from integration.onboarding import production_case3_primary_user as primary

    def is_give_up(r: Any) -> bool:
        return (r.request.method.upper() == "POST" and production_probe.url_path(r.url) == primary.GIVE_UP_PATH)

    # 2026-11-11 (CO-0844, read in the owner's controlled session): there is no "Give up control" button. In controlled mode
    # the tenant app's user menu (data-am button-User_Icon) offers "User Profile" and "Log Out", and the 2026-11-06 HAR shows
    # giveUpControl sent from /administration/users and then the BackOffice tenant list: Log Out gives control back. The click
    # counts only when giveUpControl answers 200; any other write it might cause is aborted by the guard (fail closed).
    try:
        page.locator(USER_MENU_SELECTOR).first.click(timeout=FIELD_TIMEOUT_MS)
        page.wait_for_timeout(600)
        control = page.locator(".hover-menu-item").filter(has_text=re.compile(r"^\s*log\s*out\s*$", re.I))
        diag["release_controls"] = str(min(control.count(), 9))
        if control.count() != 1:
            page.keyboard.press("Escape")
            return False
        with page.expect_response(is_give_up, timeout=PRIMARY_USER_RESPONSE_MS) as info:
            control.first.click(timeout=FIELD_TIMEOUT_MS)
            # 2026-11-11 (CO-0844 run 22:22Z): Log Out opens a "Log out of your account" box (Cancel / Log out); without its
            # confirm no giveUpControl is sent. Click that box's one "Log out" button only.
            page.wait_for_timeout(800)
            confirm = page.get_by_role("button", name=re.compile(r"^\s*log\s*out\s*$", re.I))
            diag["release_confirm"] = str(min(confirm.count(), 9))
            if confirm.count() == 1:
                confirm.first.click(timeout=FIELD_TIMEOUT_MS)
        return info.value.status == 200
    except Exception:
        return False


def _pu_fill_and_add(page: Any, guard: Any, user: Any, diag: dict[str, str], record: Any) -> str:
    """Open Add user, fill the person, click the form's one submit; the guard lets only the exact planned body through."""
    from integration.onboarding import production_case3_primary_user as primary

    try:
        page.get_by_role("button", name=re.compile(r"add\s*user", re.I)).first.click(timeout=FIELD_TIMEOUT_MS)
        page.wait_for_timeout(800)
        modal = page.locator(ADD_USER_MODAL_SELECTOR)
        diag["modal"] = str(min(modal.count(), 9))
        scope = modal.first if modal.count() == 1 else (page.get_by_role("dialog") if page.get_by_role("dialog").count() == 1
                                                         else page)
        for pattern, value, key in ((r"first\s*name", user.first_name, "first"), (r"last\s*name", user.last_name, "last"),
                                    (r"e-?mail", user.email, "email")):
            box = scope.get_by_label(re.compile(pattern, re.I))
            if box.count() != 1:
                box = scope.get_by_placeholder(re.compile(pattern, re.I))
            diag["field_" + key] = str(min(box.count(), 9))
            if box.count() != 1:
                raise LookupError("field")
            box.first.fill(value, timeout=FIELD_TIMEOUT_MS)
        # 2026-11-11: Roles is a native <select id="roleNames"> (empty first option; Admin = "admin"); the submit is "Confirm",
        # disabled until the form is valid. The guard still lets only the exact planned body (roleNames USER_ACCOUNT_ADMIN) out.
        role = scope.locator(ROLE_SELECT_SELECTOR)
        diag["role_controls"] = str(min(role.count(), 9))
        if role.count() != 1:
            raise LookupError("role")
        role.first.select_option(value=ROLE_ADMIN_VALUE, timeout=FIELD_TIMEOUT_MS)
        if role.first.input_value(timeout=FIELD_TIMEOUT_MS) != ROLE_ADMIN_VALUE:
            raise LookupError("role")
        submit = scope.get_by_role("button", name=re.compile(r"^\s*(confirm|add|add\s*user|save|create|invite)\s*$", re.I))
        diag["submit_buttons"] = str(min(submit.count(), 9))
        if submit.count() != 1:
            raise LookupError("submit")
        page.wait_for_timeout(300)
        if not submit.first.is_enabled(timeout=FIELD_TIMEOUT_MS):
            diag["submit_disabled"] = "1"
            raise LookupError("submit")
    except Exception:
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
        return "add_form_unavailable"
    try:
        record("write_started")
    except Exception:
        page.keyboard.press("Escape")
        return "primary_user_record_failed"

    def is_add(r: Any) -> bool:
        return r.request.method.upper() == "POST" and production_probe.url_path(r.url) == primary.ADD_PATH

    guard.add_armed = True
    try:
        with page.expect_response(is_add, timeout=PRIMARY_USER_RESPONSE_MS) as info:
            submit.first.click(timeout=FIELD_TIMEOUT_MS)
        response = info.value
    except Exception:
        return "add_body_mismatch" if guard.add_mismatch else "add_no_signal"
    finally:
        guard.add_armed = False
    return "add_accepted" if response.status == 200 else "add_rejected"


def run_production_primary_user(reference: str, *, environ: Any | None = None, now: datetime | None = None,
                                records_parent: Path | None = None, open_page: Any = None, read_co: Any = None,
                                wait_seconds: float = MAX_WAIT_SECONDS) -> str:
    """Owner click (CO page, owner request 2026-11-06): create the Case 3 primary user as Admin in the tenant, the way the
    owner did by hand (HAR 2026-11-06), or confirm it is already there. ONE add at most, guarded by its exact body; the
    tenant is always given back (Give up control). The Salesforce stage move (User Created) is the dashboard's follow-up.

    Gates before any browser: desktop, a verified Case 3 create (tenant name + account id), a fresh fixed CO read (route,
    stage Scan Completed Successfully or User Created, Primary User contact with a valid email on the CO's own domain), and
    no earlier primary-user attempt that needs review."""
    from integration.onboarding import case3_followup
    from integration.onboarding import production_case3_primary_user as primary
    from integration.onboarding import production_create_ui as create_ui

    environ = dict(os.environ if environ is None else environ)
    clock = (lambda: now) if now is not None else (lambda: datetime.now(timezone.utc))
    if not isinstance(reference, str) or not REFERENCE.fullmatch(reference):
        return _primary_user_line("invalid_co_reference")
    runtime = str(environ.get("SURFACE_ONBOARDING_RUNTIME", "desktop")).strip().casefold()
    if _launch_os_name() != "nt" or runtime != "desktop":
        return _primary_user_line("browser_launch_not_allowed")
    # 2026-11-11 (owner, CO-0844): one run per CO at a time, also across a dashboard restart; then the milestones of THIS run
    # (pu_start ... pu_result) for the dashboard's progress bar and final banner.
    if _pu_run_active(reference, clock()):
        return _primary_user_line("primary_user_already_running")

    def note(step: str, outcome: str = "ok") -> None:
        _pu_note(reference, step, outcome, clock)

    def finish(result: str, wrote: bool = False) -> str:
        note("pu_result", result)
        return _primary_user_line(result, wrote=wrote)

    note("pu_start")
    parent = records_parent or _pdr_records_parent()
    last = case3_followup.last_primary_user(parent, reference)
    if primary.is_done(last):
        return finish("already_done")
    # A stop before any add (the "+control_not_released" suffix only says the tenant was left in control, 2026-11-11 CO-0844)
    # may be retried: the next run takes control again and gives it back. A started / unverified / no-signal add never is.
    base = last.split("+", 1)[0] if isinstance(last, str) else last
    if last is not None and base not in ("add_form_unavailable", "control_item_not_found", "control_failed",
                                         "users_list_unavailable", "row_not_found", "session_expired", "add_rejected",
                                         "add_body_mismatch", "user_exists_other_role"):
        return finish("primary_user_needs_review")  # started / unverified / no signal: never repeated
    try:
        history = create_ui.load_co_records(parent, reference)
    except Exception:
        return finish("records_unreadable")
    verified = [r for r in history if r.get("outcome") == "readback_verified" and r.get("route") in (CASE3_ENGINE, SURFACE_ENGINE)]
    account_id = verified[-1].get("account_id") if verified else None
    tenant = verified[-1].get("tenant_name") if verified else None
    if (create_ui.co_status(history)["code"] != create_ui.CREATED_VERIFIED or not isinstance(account_id, str)
            or not re.fullmatch(r"[0-9a-f]{24}", account_id) or not isinstance(tenant, str) or not tenant.strip()):
        return finish("no_verified_case3_create")
    try:
        rows = (read_co or _sf_records)("SELECT " + primary.SOQL_FIELDS + " FROM Customer_Onboarding__c WHERE Name = '"
                                        + reference + "' LIMIT 2")
        row = rows[0] if len(rows) == 1 and rows[0].get("Name") == reference else None
    except Exception:
        row = None
    user, problem = primary.plan(row)
    if user is None:
        return finish(problem)
    stage = primary.stage_problem(row)
    if stage is not None:
        return finish(stage)
    diag: dict[str, str] = {}

    def record(result: str) -> None:
        case3_followup.record_primary_user(parent, reference, result, clock(), user.domain, diag)

    result, released, in_control = "control_failed", True, False
    opener = open_page or (_kept_browser_page if production_window_kept() else _pdr_browser_page)
    try:
        with opener(production_probe.probe_target(), KEPT_SIGN_IN_SECONDS if opener is _kept_browser_page else wait_seconds) as page:
            note("pu_signed_in")
            guard = PrimaryUserGuard(account_id, user)
            guard.install(page)
            try:  # the verified tenant row (by name, then the exact account id)
                reply = _pdr_reader(page, in_app=False).readback(tenant)
                status = reply.get("status") if isinstance(reply, dict) else None
                found = [r for r in (reply.get("rows") or []) if isinstance(r, dict) and r.get("id") == account_id] \
                    if status == 200 else []
                if status in (401, 403):
                    raise LookupError("session_expired")
                if len(found) != 1:
                    raise LookupError("row_not_found")
                note("pu_tenant_found")
                page.locator("tr, [role='row']").filter(has_text=tenant).first.click(timeout=FIELD_TIMEOUT_MS)
                page.locator(SCAN_EXEC_ROW_MENU_SELECTOR).first.click(timeout=FIELD_TIMEOUT_MS)
                page.wait_for_timeout(500)
                tokens = [t for t in page.locator(ROW_MENU_ITEMS_SELECTOR).evaluate_all(
                    "els => els.map(e => e.getAttribute('data-am'))") if isinstance(t, str)
                    and re.fullmatch(r"Button-Grid_[A-Za-z0-9_]{1,40}", t)]
                # 2026-11-11 (CO-0844): the take-control item is "Access" (Button-Grid_Access), not a "control" text.
                token = primary.control_item_token(tokens)
                items = page.locator('[data-am="' + token + '"]') if token else None
                diag["control_items"] = str(min(items.count(), 9)) if items is not None else "0"
                if items is None or items.count() != 1:
                    diag["menu_items"] = ",".join(tokens)[:300]
                    page.keyboard.press("Escape")
                    raise LookupError("control_item_not_found")
                with page.expect_response(lambda r: primary.control_id(r.request.method, production_probe.url_path(r.url) or "")
                                          == account_id, timeout=PRIMARY_USER_RESPONSE_MS) as info:
                    items.first.click(timeout=FIELD_TIMEOUT_MS)
                in_control = True
                if info.value.status != 200:
                    raise LookupError("control_failed")
                note("pu_control_taken")
                page.wait_for_timeout(1500)
                origin = production_probe.PRODUCTION_ORIGIN
                state = _pu_users_state(page, user, lambda: page.goto(origin + primary.USERS_PAGE, wait_until="domcontentloaded",
                                                                       timeout=30_000))
                note("pu_users_read", state or "unreadable")
                if state is None:
                    raise LookupError("users_list_unavailable")
                if state == "present_admin":
                    result = primary.ALREADY
                elif state == "present_other_role":
                    result = "user_exists_other_role"
                else:
                    added = _pu_fill_and_add(page, guard, user, diag, record)
                    note("pu_add_sent", added)
                    if added != "add_accepted":
                        result = added
                    else:
                        try:
                            after = _pu_users_state(page, user, lambda: page.reload(wait_until="domcontentloaded",
                                                                                    timeout=30_000))
                        except Exception:
                            after = None
                        note("pu_add_verified", after or "unreadable")
                        result = primary.CREATED if after == "present_admin" else "user_created_unverified"
            except LookupError as stop:
                result = str(stop)
            finally:
                if in_control:
                    released = _pu_release(page, diag)
                    note("pu_control_released", "ok" if released else "failed")
    except RuntimeError as error:
        result = {"production_dry_run_login_timeout": "production_sign_in_timeout",
                  "production_window_signed_out": "production_window_signed_out"}.get(str(error), "primary_user_failed")
    except Exception:
        result = "primary_user_failed"
    final = result if released else result + "+" + primary.CONTROL_NOT_RELEASED
    try:
        if result not in ("production_sign_in_timeout", "production_window_signed_out", "primary_user_failed") or in_control:
            record(final)
    except Exception:
        pass
    return finish(final, wrote=result in (primary.CREATED, "user_created_unverified", "add_no_signal"))


OPERATOR_EDIT_STABLE_FIELDS = ("accountName", "accountDomain", "accountType", "scanningInterval",
                               "leakedCredentialsScanningInterval", "accountLicense.expirationDate", "accountLicense.startDate",
                               "accountLicense.licenseType", "accountLicense.enabled", "enabled")
# A previous run whose Confirm may have been sent without a known result: never repeated automatically.
OPERATOR_EDIT_REVIEW = frozenset({"write_started", "edit_save_no_signal", "edit_saved_unverified", "edit_id_mismatch",
                                  "write_uncertain"})


def run_production_operator_edit(reference: str, *, environ: Any | None = None, now: datetime | None = None,
                                 records_parent: Path | None = None, open_page: Any = None, advisor: Any = None,
                                 wait_seconds: float = MAX_WAIT_SECONDS) -> str:
    """Owner click "Set Operator from Technical Advisor" (owner decision 2026-11-13, CO-0845 HAR) on a CO this dashboard
    onboarded: ONE Edit Account of exactly the verified tenant that picks the Account Technical Advisor's operator (accents,
    case and the word "Operator" ignored; exactly one option) and sets Maximum scan Duration (CE-only 24 h, Case 3 90 h).

    Gates before any browser: desktop, a verified CE-only or Case 3 create (tenant name + account id), a Technical Advisor on
    the Account (fresh fixed read), no earlier run that needs review. In the browser: the row by name and the exact id; an
    operator already on the tenant that is someone else is never replaced; a missing match saves only the hours. The guard
    lets exactly one ``POST /account/{that id}/edit`` through and never a create. The result is recorded (step ``bo_edit``)."""
    from integration.onboarding import case3_followup
    from integration.onboarding import production_case3_edit as edit
    from integration.onboarding import production_contract
    from integration.onboarding import production_create_live as live
    from integration.onboarding import production_create_ui as create_ui

    environ = dict(os.environ if environ is None else environ)
    clock = (lambda: now) if now is not None else (lambda: datetime.now(timezone.utc))

    def note(step: str, outcome: str = "ok") -> None:
        _op_note(reference, step, outcome, clock)

    def line(result: str, wrote: bool = False) -> str:
        note("op_result", result)
        return json.dumps({"result": result, "production_write": "performed" if wrote else "not_performed",
                           "salesforce_writeback": "not_performed"}, separators=(",", ":"))

    if not isinstance(reference, str) or not REFERENCE.fullmatch(reference):
        return json.dumps({"result": "invalid_co_reference", "production_write": "not_performed",
                           "salesforce_writeback": "not_performed"}, separators=(",", ":"))
    note("op_start", "button")
    runtime = str(environ.get("SURFACE_ONBOARDING_RUNTIME", "desktop")).strip().casefold()
    if _launch_os_name() != "nt" or runtime != "desktop":
        return line("browser_launch_not_allowed")
    parent = records_parent or _pdr_records_parent()
    last = case3_followup._last(parent, reference, edit.STEP)  # noqa: SLF001
    if last in OPERATOR_EDIT_REVIEW:
        return line("operator_edit_needs_review")
    try:
        history = create_ui.load_co_records(parent, reference)
    except Exception:
        return line("records_unreadable")
    verified = [r for r in history if r.get("outcome") == "readback_verified" and r.get("route") in edit.ROUTE_SCAN_HOURS]
    account_id = verified[-1].get("account_id") if verified else None
    tenant = verified[-1].get("tenant_name") if verified else None
    if (create_ui.co_status(history)["code"] != create_ui.CREATED_VERIFIED or not isinstance(account_id, str)
            or not re.fullmatch(r"[0-9a-f]{24}", account_id) or not isinstance(tenant, str) or not tenant.strip()):
        return line("no_verified_create")
    hours = edit.ROUTE_SCAN_HOURS[verified[-1]["route"]]
    name = advisor(reference) if callable(advisor) else _pcr_technical_advisor(reference)
    operator = edit.operator_name(name)
    if operator is None:
        return line("technical_advisor_missing")
    detail = {"operator": "named", "trigger": "owner_button"}

    def record(result: str) -> None:
        case3_followup._record(parent, reference, edit.STEP, result, clock(), detail)  # noqa: SLF001

    result = "operator_edit_failed"
    opener = open_page or (_kept_browser_page if production_window_kept() else _pdr_browser_page)
    try:
        with opener(production_probe.probe_target(),
                    KEPT_SIGN_IN_SECONDS if opener is _kept_browser_page else wait_seconds) as page:
            note("op_signed_in")
            guard = live.RenewalEditGuard()
            guard.install(page)
            reply = _pdr_reader(page, in_app=False).readback(tenant)
            status = reply.get("status") if isinstance(reply, dict) else None
            rows = reply.get("rows") if isinstance(reply, dict) and isinstance(reply.get("rows"), list) else []
            found = [r for r in rows if isinstance(r, dict) and r.get("id") == account_id] if status == 200 else []
            if status in (401, 403):
                result = "edit_session_expired"
            elif len(found) != 1:
                result = "edit_row_not_found"
            else:
                row = found[0]
                note("op_tenant_found")
                intended = {"tenant_name": tenant, "primary_domain": str(row.get("accountDomain") or "")}
                # The fields this edit must not change, as they are now (compared again after the save).
                expected = {}
                for field_name in OPERATOR_EDIT_STABLE_FIELDS:
                    value = production_contract._lookup(row, field_name)  # noqa: SLF001
                    if value is not None:
                        expected[field_name] = value
                diag: dict[str, str] = {}
                result = _pcr_case3_edit(page, guard, intended, expected, account_id, operator, record, diag, hours, note)
                detail.update(diag)
                if result == edit.VERIFIED and detail.get("operator") == "unmatched":
                    result = edit.UNMATCHED
    except RuntimeError as error:
        result = {"production_dry_run_login_timeout": "production_sign_in_timeout",
                  "production_window_signed_out": "production_window_signed_out"}.get(str(error), "operator_edit_failed")
    except Exception:
        result = "operator_edit_failed"
    try:
        if result not in ("production_sign_in_timeout", "production_window_signed_out"):
            record(result)
    except Exception:
        pass
    return line(result, wrote=result in edit.WRITE_OUTCOMES)


def run_production_scan_check(reference: str, *, environ: Any | None = None, now: datetime | None = None,
                              records_parent: Path | None = None, open_page: Any = None,
                              wait_seconds: float = MAX_WAIT_SECONDS, kept_only: bool = False) -> str:
    """Build 3 (owner decision 2026-10-19): READ-ONLY CE scan check of one tenant created by a verified production create.

    Bound to the CO's own verified create record (its Account UUID and tenant name); no approval and no lock constant,
    because nothing is written. Opens tenantManagement in the dedicated profile (SSO + MFA by the owner), installs the
    read-only request guard, reads the tenant's OWN row through the page's own table request and records only scan field
    names with safe values (production_scan_check). The VM and unknown runtimes never open a browser.

    ``kept_only`` (the dashboard's automatic check, owner request 2026-10-30): only a new tab in the kept, signed-in
    production window; no launch, no sign-in wait, nothing brought to the front; otherwise nothing is read or recorded.
    """
    from integration.onboarding import post_onboard_audit as audit
    from integration.onboarding import production_create_ui as create_ui
    from integration.onboarding import production_scan_check as scan

    environ = dict(os.environ if environ is None else environ)
    now = now or datetime.now(timezone.utc)
    audit_facts: dict[str, Any] = {}
    if not isinstance(reference, str) or not REFERENCE.fullmatch(reference):
        return _scan_check_line("invalid_co_reference")
    runtime = str(environ.get("SURFACE_ONBOARDING_RUNTIME", "desktop")).strip().casefold()
    if _launch_os_name() != "nt" or runtime != "desktop":  # the dashboard's rule: the Windows attended desktop only
        return _scan_check_line("browser_launch_not_allowed")
    parent = records_parent or _pdr_records_parent()
    try:
        history = create_ui.load_co_records(parent, reference)
    except Exception:
        return _scan_check_line("records_unreadable")
    verified = [r for r in history if r.get("outcome") == "readback_verified"]
    uuid = verified[-1].get("account_uuid") if verified else None
    tenant = verified[-1].get("tenant_name") if verified else None
    account_id = verified[-1].get("account_id") if verified else None
    if (create_ui.co_status(history)["code"] != create_ui.CREATED_VERIFIED or not isinstance(uuid, str)
            or not re.fullmatch(ACCOUNT_UUID_PATTERN, uuid) or not isinstance(tenant, str) or not tenant.strip()):
        return _scan_check_line("no_verified_create")
    reply = {"state": "read_unavailable", "found": False, "fields": {}}
    result = None
    opener = open_page or (_kept_browser_page if kept_only else _pdr_browser_page)
    try:
        with opener(production_probe.probe_target(), KEPT_SIGN_IN_SECONDS if kept_only else wait_seconds) as page:
            guard = production_probe.RequestGuard(require_read_body=True)
            guard.install(page)
            try:
                worker = page.evaluate(production_dry_run.SERVICE_WORKER_JS)
            except Exception:
                worker = None
            problem = production_dry_run.service_worker_verdict(worker)
            if problem:
                result = problem
            else:
                status, body = _pdr_reader(page, in_app=False).table(tenant, mode=production_probe.REWRITE_STRICT)
                reply = scan.scan_reply(status, body, uuid)
                audit_facts = audit.live_row_facts(scan.matched_row(status, body, uuid))  # masked: no identity leaves
                # Live 2026-10-19: the row holds no CE result; the Duration Per Scan executions list decides.
                if reply["found"] and isinstance(account_id, str) and account_id:
                    try:
                        parsed = _read_production_executions(page, tenant, account_id)
                        reply = {**reply, "state": scan.executions_state(parsed),
                                 "executions": list((parsed or {}).get("executions") or [])}
                    except LeonardoSessionExpired:
                        reply = {**reply, "state": "production_session_expired"}
                    except Exception as error:
                        reply = {**reply, "state": "executions_unavailable",
                                 "executions_problem": getattr(error, "step", "other"),
                                 "executions_stage": getattr(error, "stage", None),
                                 "executions_counts": getattr(error, "counts", None),
                                 "executions_menu_items": getattr(error, "menu_items", None)}
    except RuntimeError as error:
        result = {"production_dry_run_login_timeout": "production_sign_in_timeout",
                  "production_window_not_kept": "production_window_not_kept",
                  "production_window_signed_out": "production_window_signed_out"}.get(str(error), "scan_check_failed")
    except Exception:
        result = "scan_check_failed"
    if result is not None:
        return _scan_check_line(result)
    try:
        scan.record(parent, reference, reply, now)
    except Exception:
        return _scan_check_line("scan_record_failed")
    if reply.get("found"):  # post-onboarding audit (owner go 2026-11-06): one masked line per live read; never fails the check
        try:
            audit.append(parent, audit.log_line(reference, now, reply["state"], audit_facts, reply.get("executions")))
        except Exception:
            pass
    return _scan_check_line(reply["state"])


# The routes with a guarded live production create. The dashboard offers its button for exactly these (and the Surface renewal edit).
PRODUCTION_CREATE_ROUTES = (CE_ENGINE, CASE3_ENGINE, SURFACE_ENGINE)


def run_production_create(reference: str, acknowledged_revision: str, *, owner_go: bool = False,
                          environ: Any | None = None, now: datetime | None = None, records_parent: Path | None = None,
                          approval_path: Path | None = None, wait_seconds: float = MAX_WAIT_SECONDS,
                          load_source: Any = None, clone_facts: Any = None, open_page: Any = None,
                          fill_date: Any = None, date_kept: Any = None, clock: Any = None,
                          run_day: date | None = None, ticket_parent: Path | None = None, org_probe: Any = None,
                          route: str = CE_ENGINE) -> str:
    """One guarded LIVE production create for one CO (CE-only; Case 3 with ``route=CASE3_ENGINE``, path B, owner go 2026-10-22;
    Surface-only with ``route=SURFACE_ENGINE``, owner request 2026-12-30, CO-0920). Returns the printed line (result word, record
    name only).

    Surface-only is the Case 3 run with Leaked Credentials OFF: the Surface source and fill plan, ``production_surface_contract`` for
    the create body and the readback, no email domain anywhere; approval bound to the tenant name, duplicate check over the name, the
    main and every alternate domain, the same post-create Edit Account and Scan now.

    Case 3 differs from CE-only only where the contract does: the Case 3 source and fill plan, the intended values built by
    ``production_case3_contract.case3_intended`` (tier rule), the approval bound to the exact tenant name, a duplicate check over the
    name and both domains, the create body and the readback compared with the Case 3 contract. The gates, the single Confirm click and
    the approval consume are the same code.

    Order: arguments; the dry-run constant; the live production target (runner constant, sessions flag, approval
    reference, exact origin); Salesforce source and clone; the ordered gate (approval bound to CO, route and the CURRENT
    revision) before any browser; then in the signed-in page the service-worker check, the session check, the early live
    duplicate check, and ``production_create.run`` live: owner go, prior dry run, no unreviewed attempt, then (in the fill)
    the LIVE duplicate pre-check with the form CLOSED right before it opens, the form fill and verification (the form stays
    open, nothing is read while it is), fresh gate, the pre-form result and its age (``PCR_PRE_FORM_MAX_AGE``), the
    Salesforce re-read, the read-only form re-check, the intent record, the approval consume, ONE Confirm click, the
    bounded readback and the compare against docs/49. Every external step is injectable (tests).
    """
    from integration.onboarding import production_create_live as live
    from integration.onboarding import session_readiness as readiness

    environ = dict(os.environ if environ is None else environ)
    given_now = now
    now = now or datetime.now(timezone.utc)
    if (not isinstance(reference, str) or not REFERENCE.fullmatch(reference)
            or not production_dry_run.revision_ok(acknowledged_revision)):
        return _pcr_line("production_create_arguments_invalid")
    if route not in PRODUCTION_CREATE_ROUTES:
        return _pcr_line("production_create_arguments_invalid")
    case3, surface_new = route == CASE3_ENGINE, route == SURFACE_ENGINE
    with_surface = case3 or surface_new
    row_contract, body_contract = (
        (surface_contract.expected_surface_readback_row, surface_contract.expected_surface_create_payload) if surface_new
        else (case3_contract.expected_case3_readback_row, case3_contract.expected_case3_create_payload))  # with Surface only
    if environ.get("SURFACE_SF_TARGET_ORG") not in (None, "", PINNED_SF_ALIAS):  # the env override is ignored: refuse instead
        return _pcr_line("salesforce_alias_not_pinned")
    parent = records_parent or _pdr_records_parent()
    approval_file = approval_path or _pdr_approval_path()
    extras: dict[str, Any] = {}
    reference_value = environ.get(production_create.SESSION_REF_ENV, "")

    def stamp() -> datetime:
        return given_now or datetime.now(timezone.utc)

    def write_record(data: dict[str, Any]) -> Path:
        merged = {**data, **extras}
        if "refusal_reason" in merged:
            merged["refusal_reason"] = live.live_known_reason(str(merged["refusal_reason"]).replace(":", "_"))
        return production_create_record.record(parent, merged, stamp())

    def refused(reason: str) -> str:
        data = {"co_reference": reference, "route": route, "outcome": production_create.OUTCOME_REFUSED,
                "refusal_reason": live.live_known_reason(str(reason).replace(":", "_")),
                "salesforce_revision": acknowledged_revision}
        if production_approval.REFERENCE_PATTERN.fullmatch(reference_value):
            data["approval_ref"] = reference_value
        try:
            name = write_record(data).name
        except Exception:
            name = None
        return _pcr_line(data["refusal_reason"], outcome="refused", record=name)

    # 1. Both locks first: while either constant is False nothing below runs (no read, no browser, no network).
    if readiness.PRODUCTION_DRY_RUN_SUPPORTED is not True:
        return refused("production_locked_production_dry_run_not_supported")
    if reference_value and not (environ.get(PDR_ENV_ISSUED) and environ.get(PDR_ENV_EXPIRES)):
        record = production_approval.record_for(approval_file, reference_value)
        if record is not None:
            try:
                for key, value in production_approval.unlock_environ(record).items():
                    environ.setdefault(key, value)
            except production_approval.ApprovalRefused:
                pass
    try:
        production_target(environ, now)
    except ProductionLocked as locked:
        return refused(f"production_locked_{locked.reason}")
    except ValueError as error:
        return refused(str(error))

    # 1b. The dashboard-only gates, enforced HERE: a flag, argument or environment value is never proof. Only a valid
    #     file-backed one-time launch ticket (bound to this CO, revision and approval, minted for the approval's issuer)
    #     lets the run continue; it is consumed now whatever happens next.
    from integration.onboarding import production_create_ui as create_ui
    from integration.onboarding import production_launch_ticket as launch_ticket

    try:
        ticket_folder = ticket_parent or launch_ticket.ticket_root()  # the dashboard mints under the SAME helper
    except launch_ticket.TicketRootError:
        return refused("launch_ticket_invalid")
    operator, ticket_reason = launch_ticket.consume(ticket_folder, reference, acknowledged_revision, reference_value, now)
    if operator is None:
        return refused(ticket_reason)
    if org_probe is None and load_source is None:  # the org pin and the CO's own reads do not depend on each other: begin them together
        read_ahead.start(("sf_records", ORG_ID_QUERY), lambda: _sf_records(ORG_ID_QUERY))
        begin_source_reads(route, reference, environ.get(READ_AHEAD_ACCOUNT_ENV))
    org_problem = _pcr_org_problem(environ, org_probe)
    if org_problem:
        return refused(org_problem)
    approval_record = production_approval.record_for(approval_file, reference_value)
    if approval_record is None or not create_ui._owner_ok(operator, approval_record):
        return refused("operator_not_owner")
    # Owner decision 2026-10-29 (CO-0801): the CSM early-activation exception is ONLY the owner's flag on this CE-only
    # approval. It opens the timing gate (csm_request_recorded) and lets the one Pending Core Plus term stand in when no
    # Active term exists. The licence still starts on the run day and ends on that term's end.
    # Owner decision 2026-12-14 (CO-0895): the flag on a Case 3 approval opens the timing gate only; the Case 3 source read is
    # unchanged (Active terms required, no Pending stand-in) and the licence starts on the run day as every Case 3 create does.
    early_activation = approval_record.get("early_activation") is True
    read_source = load_source or ((lambda ref: ce_fill_source(ref, early_activation=True)) if early_activation and not with_surface
                                  else ROUTES[route].load_source)

    # 2. Intended values: the fixed Salesforce reads of the Dev runner; start date = the day of creation.
    day = run_day or _run_day()
    try:
        source = read_source(reference)
        from integration.onboarding import production_match as _region_rule

        # Owner 2026-11-04: only EU (blank = EU) tenants are created here (https://app.pentera.io); US / IL are refused
        # before any browser opens.
        region_problem = _region_rule.region_problem(getattr(source, "tenant_region", ""))
        if region_problem:
            raise production_dry_run.MappingError(region_problem)
        if with_surface and getattr(source, "tenant_name_unconfirmed", False):
            raise production_dry_run.MappingError("tenant_name_not_confirmed")  # docs/60: the owner confirms a long name first
        plan = _pdr_plan(route, source, day) if with_surface else build_ce_only_fill(source, day)
        intended = production_dry_run.map_plan(plan, SELECT_NAMES, EARLY_SELECTS)
        if with_surface:
            contract_intended = (surface_live_intended if surface_new else case3_live_intended)(source, plan, day)
            row_contract(contract_intended)  # validates the intended values
        else:
            contract_intended = ce_production_intended(source, day)
            production_contract.expected_readback_row(contract_intended)  # validates the intended values; the STRICT row (exact
            # country code read from the filled form) is built after the fill
        production_contract.build_readback_body(contract_intended["tenant_name"])  # validates the search value
    except production_dry_run.MappingError as error:
        return refused(str(error))
    except ValueError as error:
        return refused(str(error) if str(error) in production_dry_run.KNOWN_REASONS else "intended_unavailable")
    except RuntimeError as error:
        return refused(_pdr_reason(str(error)))
    except Exception:
        return refused("salesforce_fill_source_unavailable")
    # The Salesforce email domains the gate judges: none for Surface-only (that tenant has no Credential Exposure).
    email_domains = () if surface_new else (source.ce_email_domain,) if case3 else ce_scanned_domains(source)
    # The domains the live duplicate check searches besides the name: the CE email domains for CE-only (owner 2026-11-03); the
    # main domain, the single CE email domain (Case 3) and every typed alternate domain with Surface (deduplicated).
    live_domains = (tuple(dict.fromkeys((contract_intended["primary_domain"], *email_domains,
                                         *contract_intended["alternate_domains"]))) if with_surface else email_domains)
    siblings = ce_only_sibling_names(source) if surface_new else ()
    if len(live_domains) > PCR_MAX_LIVE_DOMAINS:
        return refused("duplicate_check_too_many_domains")
    # What is searched again right before the form when the other domains were searched first (see PCR_SINGLE_PASS_DOMAINS).
    near_domains = (tuple(dict.fromkeys((contract_intended["primary_domain"], *email_domains))) if with_surface
                    else live_domains[:1])
    try:
        facts = (clone_facts or ((lambda src, moment: _pdr_clone_facts(src, moment, route)) if with_surface
                                 else _pdr_clone_facts))(source, now)
    except Exception:
        facts = {}
    facts = facts if isinstance(facts, dict) else {}
    inputs = production_create.CreateInputs(
        co_reference=reference, route=route, approval_ref=reference_value, approval_path=approval_file,
        source_revision=acknowledged_revision, source_revision_now=source.source_revision, now=now, environ=environ,
        sf_email_domains=email_domains, sf_source_consistent=True,
        prior_account_uuid="present" if source.salesforce_id_present else None,
        clone_collected_at=facts.get("collected_at"), clone_matches=facts.get("clone_matches") is True,
        duplicate_found=facts.get("duplicate_found") is not False,
        live_paid_tenant_count=facts.get("live_paid_tenant_count", 99),
        timing_allowed=onboarding_allowed_now(source.subscription_start, now.date(), environment="prod"),
        csm_request_recorded=early_activation, sessions_ready=True, schema_ok=True,
        expected_tenant_name=source.tenant_name,
        expected_domains=(contract_intended["primary_domain"],) if with_surface else (source.email_domain,),
        plan_summary=("Surface-only create" if surface_new else "Surface and Credential Exposure (Case 3) create" if case3
                      else "Credential Exposure CE-only create"))
    prior = _pcr_prior_records(parent, reference)
    # No dry-run requirement (owner decision 2026-10-23): the approval and the readback after the create are the gates.
    cleared = bool(prior) and create_ui.review_cleared(prior)  # only an owner-reviewed NOT_CLICKED attempt
    pre_form: dict[str, Any] = {}  # the live duplicate check run with the form CLOSED right before it opens

    def no_fill(_inputs: Any) -> Any:
        raise RuntimeError("production_dry_run_form_not_reached")

    def no_duplicate_check(_inputs: Any) -> str | None:
        return "duplicate_check_unavailable"

    def source_check(_inputs: Any) -> tuple[str, bool]:
        """Re-read the CO from Salesforce (the guarded fixed read): current revision and whether an Account UUID exists."""
        if load_source is None:
            begin_source_reads(route, reference, environ.get(READ_AHEAD_ACCOUNT_ENV))  # both begun now: as fresh as before
        again = read_source(reference)
        return again.source_revision, bool(again.salesforce_id_present)

    def run_live(candidate: Any, fill: Any, click: Any, read: Any, duplicate_check: Any, recheck: Any = None) -> Any:
        return production_create.run(candidate, False, fill, click, read, write_record, owner_go=owner_go is True,
                                     prior_records=prior, prior_review_cleared_by_owner=cleared, clock=clock or stamp,
                                     live_duplicate_check=duplicate_check, live_source_check=source_check,
                                     live_form_recheck=recheck, case3_create=case3, surface_create=surface_new)

    # 3. The ordered gate BEFORE any browser: a refusal here opens nothing.
    if production_create.evaluate_gate(inputs, production_target, case3_create=case3, surface_create=surface_new) is not None:
        return _pcr_finish_line(run_live(inputs, no_fill, live_unreached_click, live_unreached_readback, no_duplicate_check))

    # 4. The browser. ``clicks`` counts the Confirm click; ``guard`` allows exactly one armed create POST.
    try:
        target = production_target(environ, now)
        with (open_page or _pdr_browser_page)(target, wait_seconds) as page:
            guard = live.LiveRequestGuard()
            guard.install(page)
            clicks = live.LiveClickLog()
            _pdr_reader(page, click_log=clicks)
            try:
                worker = page.evaluate(production_dry_run.SERVICE_WORKER_JS)
            except Exception:
                worker = None
            worker_problem = production_dry_run.service_worker_verdict(worker)
            if worker_problem:
                return refused(worker_problem)
            _pcr_note(reference, "pcr_signed_in", "ok", stamp)
            control = facts.get("control")
            # Owner request 2026-12-14 (CO-0895): ONE live duplicate check per run, the one right before the form opens
            # (``fill``); it refuses before the form is touched. Here only the signed-in check (one table read) still runs.
            early = _pdr_session_problem(page)
            searches = "ok_" + str(1 + len(live_domains))  # the tenant name, then each domain
            session_codes = ("production_session_expired", "production_session_not_ready")
            if early in session_codes:
                extras["form_fields_checked"] = _pdr_session_stage_fields(page)  # names which read stage failed
            final = dataclasses.replace(inputs, sessions_ready=early not in session_codes,
                                        duplicate_found=early is not None and early not in session_codes,
                                        precheck_reason=early or "")

            strict_state: dict[str, Any] = {"expected": None, "code": None, "overrides": {}}

            def fill(_inputs: Any) -> dict[str, str]:
                # Owner decision 2026-10-18: the live BackOffice reads (session, control, name, domain, demo list) run HERE,
                # with the form closed, immediately before it opens; none runs while it is open.
                started = (clock or stamp)()  # stamped BEFORE the reads: the age covers the oldest of them
                problem, last_domains = None, live_domains
                if len(live_domains) > PCR_SINGLE_PASS_DOMAINS:  # many domains: the others first, then the last check again
                    pre_form["wide_at"] = started
                    print("Checking " + str(len(live_domains)) + " domains for duplicates in BackOffice, about "
                          + str(max(1, round(len(live_domains) * 6 / 60))) + " min. Leave the window open.", flush=True)
                    problem = _pcr_live_duplicate_problems(
                        page, source.tenant_name, tuple(d for d in live_domains if d not in near_domains), control, extras, siblings)
                    last_domains = near_domains
                    started = (clock or stamp)()
                if problem is None:
                    problem = _pcr_live_duplicate_problems(page, source.tenant_name, last_domains, control, extras, siblings)
                pre_form.update(at=started, problem=problem)
                _pcr_note(reference, "pcr_dup_preform", problem or searches, stamp)
                if problem is not None:
                    raise production_create.FormRefusal(problem, _pdr_session_stage_fields(page)
                                                        if problem in session_codes else None)
                fields = _pdr_fill_and_verify(page, guard, clicks, intended, extras, fill_date or _fill_license_date,
                                              date_kept or _license_date_kept, keep_open=True, confirm_preflight=True,
                                              form_state=strict_state)
                _pcr_note(reference, "pcr_form", "ok", stamp)
                code = _pcr_selected_country_code(page)  # the exact value the form submits, compared exactly in the readback
                strict_state["code"] = code
                try:
                    strict_state["expected"] = (
                        row_contract({**contract_intended, "country_code": code}) if with_surface
                        else production_contract.expected_readback_row({**contract_intended, "country_code": code}, strict=True))
                except ValueError:
                    raise production_create.FormRefusal("country_code_unavailable", fields) from None
                try:  # docs/49 s.1: what the one create POST body must contain (the guard compares it after the click)
                    guard.expected_payload = (
                        body_contract({**contract_intended, "country_code": code}) if with_surface
                        else production_contract.expected_create_payload({**contract_intended, "country_code": code}))
                except ValueError:
                    guard.expected_payload = None  # payload_expectation_unavailable: never verifies, nothing pre-send aborted
                return fields

            def pre_form_fresh() -> bool:
                try:
                    moment = (clock or stamp)()
                    age = moment - pre_form["at"]
                    wide_age = moment - pre_form["wide_at"] if "wide_at" in pre_form else timedelta(0)
                except Exception:
                    return False
                return timedelta(0) <= age <= PCR_PRE_FORM_MAX_AGE and timedelta(0) <= wide_age <= PCR_WIDE_MAX_AGE

            def duplicate_check(_inputs: Any) -> str | None:  # the form is OPEN: no read here, only the pre-form result
                if "at" not in pre_form:
                    return "duplicate_check_unavailable"
                if pre_form["problem"] is not None:
                    return pre_form["problem"]
                if not pre_form_fresh():
                    return "duplicate_check_stale"  # the fill took too long: the reads are no longer right before the click
                # No dry-run age to judge here any more (owner decision 2026-10-23); the records must still be readable.
                again = _pcr_prior_records(parent, reference)
                if again is None:
                    return "prior_records_invalid"
                return None

            def form_recheck(_inputs: Any) -> dict[str, str]:  # the last hook before the intent record and the consume
                fields = _pdr_recheck_form(page, intended, date_kept or _license_date_kept, strict_state["overrides"],
                                           strict_state["code"], strict_state.get("info_controls"),
                                           strict_state.get("form_signature"))
                # Review fix 2026-10-18: the pre-form reads must still be within the bound HERE (after the Salesforce re-read
                # and this DOM re-check), not only at the duplicate hook; a fail refuses form_changed_during_checks.
                fields["pre_form_age"] = "pass" if "at" in pre_form and pre_form_fresh() else "fail"
                return fields

            def click(_inputs: Any) -> str:
                return live.click_confirm_once(page, guard, clicks, locate=_locate_confirm_button,
                                               wait_enabled=_confirm_enabled)

            def read(_inputs: Any) -> Any:
                def fetch() -> Any:  # the page's own table request, body rewritten; after the click a reload is allowed
                    return _pdr_reader(page).readback(contract_intended["tenant_name"])
                found = live.poll_readback(fetch, contract_intended, strict_state["expected"], page.wait_for_timeout)
                if isinstance(found, dict):  # names only; a non-empty list makes the result created_mismatch, never verified
                    found["payload_mismatches"] = guard.payload_mismatches()
                    strict_state["account_id"] = found.get("account_id")  # the post-create Case 3 edit targets only this id
                # A popup, new page or service worker that appeared AFTER the click (even after the poll window) means the
                # outcome cannot be trusted: returning None records ``created_unverified`` / ``readback_unavailable``, which the
                # dashboard shows and treats as create_outcome_unknown (CO blocked, no VERIFIED record).
                # Pre-unlock review 2026-10-18: any OTHER write attempt the guard aborted (a follow-up call by the app after
                # the create) may leave a half-provisioned tenant: never VERIFIED, and the record names it (method + path).
                writes = guard.blocked_api_write_names()
                if writes:
                    extras["blocked_requests"] = writes
                if found is not None and (guard.create_blocked or writes
                                          or live.post_click_problem(page, guard) is not None):
                    return None
                return found

            result = run_live(final, fill, click, read, duplicate_check, form_recheck)
            if not with_surface and result.outcome == production_create.OUTCOME_VERIFIED:
                # Owner decision 2026-11-13 (CO-0845): the CE-only tenant also gets the Technical Advisor's operator, with
                # Maximum scan Duration 24 h, by the same one Edit Account (a missing or unmatched operator never blocks).
                from integration.onboarding import production_case3_edit as _edit
                _pcr_case3_edit_step(page, guard, parent, reference, contract_intended, strict_state, None, stamp,
                                     scan_hours=_edit.CE_ONLY_SCAN_HOURS,
                                     technical_advisor=_pcr_technical_advisor(reference))
            if with_surface and result.outcome == production_create.OUTCOME_VERIFIED:
                edit_result = _pcr_case3_edit_step(page, guard, parent, reference, contract_intended, strict_state, source,
                                                   stamp)
                _pcr_case3_scan_now_step(page, guard, parent, reference, contract_intended, strict_state, edit_result, stamp)
            if clicks.confirm_clicks == 0 and production_dry_run.CLICK_OPEN_CREATE_FORM in clicks.kinds:
                # Nothing was confirmed: leave no half-filled form behind (Cancel, never Confirm).
                if not _pdr_close_form(page, clicks):
                    print("FORM LEFT OPEN: close the Add Account window in the production browser yourself (Cancel). "
                          "Nothing was submitted.", flush=True)
            return _pcr_finish_line(result)
    except production_dry_run.ClickRefused:
        return refused("production_create_click_not_allowed")
    except RuntimeError as error:
        return refused(_pdr_reason(str(error)))
    except Exception:
        return refused("production_create_crashed")


# ---- Production Surface renewal (owner go 2026-11-03, first CO-0829 Royal Reesink) -------------------------------------------
# Surface + Renewal of Existing Product: ONE Edit Account on the existing tenant changes only the Scanning interval (tier: Prime
# weekly, Go monthly) and the Expiration date (DealHub Surface term end); every other value stays (``production_surface_renewal``).
# The tenant is the one row whose name and primary domain equal the CO's (a renewal CO carries no IDs); the guard lets exactly one
# ``POST /account/{that id}/edit`` through and never a create. After a verified edit the run writes the row's Account ID and UUID
# to the CO and moves it to User Created (``surface_renewal_followup``), the IDs held in memory only.
# Not live-proven yet (first run = CO-0829): the production Edit form's interval select and expiration picker (the create's
# controls, same names), the edit reply, and which row path shows the new interval; any difference stops before Confirm or is
# caught by the row re-read.

def surface_renewal_intended(reference: str, run_day: date | None = None) -> tuple[Any, dict[str, Any]]:
    """(intended values, CO row) from one fixed CO read and one DealHub read; ``RenewalRefused(code)`` otherwise."""
    from integration.onboarding import production_surface_renewal as psr

    if not REFERENCE.fullmatch(reference):
        raise psr.RenewalRefused("renewal_source_unavailable")
    try:
        rows = _sf_records(
            "SELECT Id, Name, LastModifiedDate, Account__c, Account_Name__c, Main_Domain__c, Onboarding_Product__c, "
            "Onboarding_Type__c, Onboarding_Approval_Status__c, Onboarding_Stage__c, Surface_Account_ID__c, Account_UUID__c, "
            "Surface_Tenant_Region__c FROM Customer_Onboarding__c WHERE Name = '" + reference + "' LIMIT 2")
        if len(rows) != 1 or not isinstance(rows[0], dict) or rows[0].get("Name") != reference:
            raise ValueError()
        row = rows[0]
        from integration.onboarding import production_match as _region_rule

        if _region_rule.region_problem(row.get("Surface_Tenant_Region__c")):  # owner 2026-11-04: EU (blank) only
            raise psr.RenewalRefused("surface_region_not_supported")
        account = row.get("Account__c")
        if not isinstance(account, str) or not re.fullmatch(r"[A-Za-z0-9]{15,18}", account):
            raise ValueError()
        subscriptions = _sf_records(
            "SELECT Product_Full_Name__c, DealHub_Status__c, DealHub_Subscription_Start_Date__c, "
            "DealHub_Subscription_End_Date__c FROM DealHub_Subscription__c WHERE DealHub_Account__c = '" + account + "' LIMIT 100")
    except psr.RenewalRefused:  # a ValueError subclass: the region refusal keeps its own code
        raise
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
        raise psr.RenewalRefused("renewal_source_unavailable") from None
    day = run_day or _run_day()
    plan = build_renewal_plan(row.get("Onboarding_Product__c"), row.get("Onboarding_Type__c"), subscriptions, day)
    return psr.intended_from(row, plan, day), row


def _psr_followup_row(reference: str) -> dict[str, Any] | None:
    """Fresh fixed-field read of the one CO for the guarded ID write and stage move (None on any problem)."""
    try:
        rows = _sf_records(
            "SELECT Id, Name, LastModifiedDate, Onboarding_Product__c, Onboarding_Type__c, Surface_Account_ID__c, "
            "Account_UUID__c, Onboarding_Stage__c FROM Customer_Onboarding__c WHERE Name = '" + reference + "' LIMIT 2")
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None
    if len(rows) != 1 or not isinstance(rows[0], dict) or rows[0].get("Name") != reference:
        return None
    return {key: value for key, value in rows[0].items() if key != "attributes"}


def _psr_run_sf(argv: list[str]) -> bool | None:
    """Run one fixed Salesforce CLI write argument list (no shell). True only on exit code 0; None when the outcome is unknown."""
    try:
        done = subprocess.run([sf_command(), *argv[1:]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              stdin=subprocess.DEVNULL, timeout=35, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return True if done.returncode == 0 else None


def _psr_edit(page: Any, guard: Any, intended: Any, record: Any, consume: Any, fill_date: Any,
              date_kept: Any) -> tuple[str, dict[str, str] | None]:
    """The one Edit Account of a production Surface renewal: (result code, the verified row's IDs or None).

    The row is found by name and domain (``before_edit``); the open form must show the row's own interval and expiration;
    only the Scanning interval and the Expiration date are set and re-read, the start date must not move; then the approval
    is consumed, the intent line written, ONE Confirm, the app's own edit reply and the row re-read (``after_edit``). Every stop
    before the Confirm cancels the form (nothing saved)."""
    from integration.onboarding import production_create_live as live
    from integration.onboarding import production_surface_renewal as psr

    def read() -> Any:
        return _pdr_reader(page, in_app=False).readback(intended.tenant_name)

    try:
        before, row = psr.before_edit(read(), intended)
    except Exception:
        before, row = "renewal_row_unavailable", None
    if row is None:
        return before, None
    ids = {"account_id": str(row["id"]), "account_uuid": str(row["accountUuid"])}
    if before == psr.ALREADY_CURRENT:
        return before, ids
    account_id, kept, current = ids["account_id"], psr.fingerprint(row), psr.current_values(row)

    def stop(code: str) -> tuple[str, None]:
        return (code if _spycloud_cancel(page) else code + "_form_left_open"), None

    try:
        _open_row_action(page, intended.tenant_name, SPYCLOUD_EDIT_SELECTOR)
    except Exception:
        return stop("renewal_edit_unavailable")
    confirm = page.get_by_role("button", name=live.CONFIRM_LABEL, exact=True)
    interval = SELECT_NAMES[psr.INTERVAL_LABEL]
    try:
        for _ in range(PCR_EDIT_OPTION_POLLS):
            if confirm.count() == 1 and page.locator(f'select[name="{interval}"]').count() == 1:
                break
            page.wait_for_timeout(500)
        else:
            return stop("renewal_edit_unavailable")
        # The same tenant: the form shows the row's interval and expiration (the picker's time zone may shift one day).
        shown = _pdr_read_selected(page, interval)
        if shown is None or _norm_enum(shown) != current["interval"]:
            return stop("renewal_form_mismatch")
        shown_end = _license_date_value(page, psr.EXPIRATION_KEY)
        if shown_end is None or abs((shown_end - date.fromisoformat(current["expiration"])).days) > 1:
            return stop("renewal_form_mismatch")
        start_before = _license_date_value(page, "license_start")
        if start_before is None:
            return stop("renewal_form_unreadable")
        failure, _target = _pdr_select_by_name(page, interval, intended.interval)
        if failure:
            return stop("renewal_value_mismatch" if failure == "fill_value_mismatch" else "renewal_field_unavailable")
        if not fill_date(page, psr.EXPIRATION_KEY, intended.expiration) or not date_kept(page, psr.EXPIRATION_KEY,
                                                                                         intended.expiration):
            return stop("renewal_value_mismatch")
        if _license_date_value(page, "license_start") != start_before:
            return stop("renewal_start_date_changed")
        if _pdr_read_selected(page, interval) != intended.interval:
            return stop("renewal_value_mismatch")
        if confirm.count() != 1 or not _confirm_enabled(page, confirm):
            return stop("renewal_confirm_unavailable")
        problem = live.pre_arm_problem(page, guard)
        if problem:
            return stop(problem)
    except Exception:
        return stop("renewal_form_unreadable")
    used = consume()
    if used is not None:
        return stop(str(used))
    try:
        record("write_started")
    except Exception:
        return stop("renewal_record_failed")
    guard.arm_edit(account_id)
    try:
        with page.expect_response(lambda r: live.edit_request_id(r.request.method, r.url) is not None,
                                  timeout=PCR_EDIT_RESPONSE_MS) as info:
            confirm.first.click(timeout=FIELD_TIMEOUT_MS)
        response = info.value
    except Exception:
        return ("renewal_save_id_mismatch" if guard.edit_blocked else "renewal_save_no_signal"), None  # never clicked again
    finally:
        guard.disarm_edit()
    problem = psr.edit_response_problem(response.request.method, live.edit_request_id(response.request.method, response.url),
                                        response.status, account_id)
    if problem:
        return problem, None
    verdict = "renewal_saved_unverified"
    for _ in range(PCR_EDIT_REREADS):
        page.wait_for_timeout(2_000)
        try:
            verdict = psr.after_edit(read(), intended, account_id, kept)
        except Exception:
            verdict = "renewal_saved_unverified"
        if verdict not in ("renewal_saved_unverified", "renewal_values_not_kept"):
            break
    if verdict == psr.VERIFIED and (guard.edit_blocked or live.post_click_problem(page, guard) is not None):
        verdict = "renewal_saved_unverified"  # another write was aborted, or an extra page appeared: never VERIFIED
    return verdict, (ids if verdict == psr.VERIFIED else None)


def run_production_surface_renewal(reference: str, acknowledged_revision: str, *, owner_go: bool = False,
                                   environ: Any | None = None, now: datetime | None = None, records_parent: Path | None = None,
                                   approval_path: Path | None = None, wait_seconds: float = MAX_WAIT_SECONDS,
                                   load_intended: Any = None, open_page: Any = None, fill_date: Any = None,
                                   date_kept: Any = None, run_day: date | None = None, ticket_parent: Path | None = None,
                                   org_probe: Any = None, read_row: Any = None, run_argv: Any = None) -> str:
    """One guarded LIVE production Surface renewal for one CO (owner go 2026-11-03). Returns the printed line.

    Order: arguments, owner go, both lock constants, the live production target, the one-time launch ticket, the pinned org,
    the approval (owner, CO, route, CURRENT revision), no earlier edit of this CO, the Salesforce source (CO + DealHub) and its
    revision; then in the signed-in page the service-worker check and ``_psr_edit`` (approval consumed right before the one
    Confirm); after a verified edit the Salesforce follow-up. Every external step is injectable (tests)."""
    from integration.onboarding import production_create_live as live
    from integration.onboarding import production_create_ui as create_ui
    from integration.onboarding import production_launch_ticket as launch_ticket
    from integration.onboarding import production_surface_renewal as psr
    from integration.onboarding import session_readiness as readiness
    from integration.onboarding import surface_renewal_followup as followup

    environ = dict(os.environ if environ is None else environ)
    given_now = now
    now = now or datetime.now(timezone.utc)
    route = production_approval.SURFACE_RENEWAL_ROUTE
    if (not isinstance(reference, str) or not REFERENCE.fullmatch(reference)
            or not production_dry_run.revision_ok(acknowledged_revision)):
        return _pcr_line("production_create_arguments_invalid")
    if environ.get("SURFACE_SF_TARGET_ORG") not in (None, "", PINNED_SF_ALIAS):
        return _pcr_line("salesforce_alias_not_pinned")
    parent = records_parent or _pdr_records_parent()
    approval_file = approval_path or _pdr_approval_path()
    reference_value = environ.get(production_create.SESSION_REF_ENV, "")

    def stamp() -> datetime:
        return given_now or datetime.now(timezone.utc)

    def refused(reason: str) -> str:
        data = {"co_reference": reference, "route": route, "outcome": production_create.OUTCOME_REFUSED,
                "refusal_reason": str(reason).replace(":", "_"), "salesforce_revision": acknowledged_revision}
        if production_approval.REFERENCE_PATTERN.fullmatch(reference_value):
            data["approval_ref"] = reference_value
        try:
            name = production_create_record.record(parent, data, stamp()).name
        except Exception:
            name = None
        return _pcr_line(data["refusal_reason"], outcome="refused", record=name)

    if owner_go is not True:
        return refused("owner_go_missing")
    if readiness.PRODUCTION_DRY_RUN_SUPPORTED is not True or readiness.PRODUCTION_RUNNER_SUPPORTED is not True:
        return refused("production_locked")
    if reference_value and not (environ.get(PDR_ENV_ISSUED) and environ.get(PDR_ENV_EXPIRES)):
        record = production_approval.record_for(approval_file, reference_value)
        if record is not None:
            try:
                for key, value in production_approval.unlock_environ(record).items():
                    environ.setdefault(key, value)
            except production_approval.ApprovalRefused:
                pass
    try:
        target = production_target(environ, now)
    except ProductionLocked as locked:
        return refused(f"production_locked_{locked.reason}")
    except ValueError as error:
        return refused(str(error))
    try:
        ticket_folder = ticket_parent or launch_ticket.ticket_root()
    except launch_ticket.TicketRootError:
        return refused("launch_ticket_invalid")
    operator, ticket_reason = launch_ticket.consume(ticket_folder, reference, acknowledged_revision, reference_value, now)
    if operator is None:
        return refused(ticket_reason)
    org_problem = _pcr_org_problem(environ, org_probe)
    if org_problem:
        return refused(org_problem)
    approval_record = production_approval.record_for(approval_file, reference_value)
    if approval_record is None or not create_ui._owner_ok(operator, approval_record):
        return refused("operator_not_owner")
    problem = production_approval.check(approval_file, reference_value, reference, route, acknowledged_revision, now)
    if problem is not None:
        return refused(problem)
    if followup.edit_attempted(parent, reference):
        return refused("renewal_already_attempted")
    try:
        intended, _row = (load_intended or surface_renewal_intended)(reference, run_day)
    except psr.RenewalRefused as error:
        return refused(str(error))
    except Exception:
        return refused("renewal_source_unavailable")
    if intended.revision != acknowledged_revision:
        return refused("approval_revision_drift")
    detail = {"interval": intended.interval, "expiration": intended.expiration.isoformat()}

    def record(result: str) -> None:
        followup.record(parent, reference, psr.STEP, result, stamp(), detail)

    def consume() -> str | None:
        return production_approval.consume(approval_file, reference_value, reference, route, acknowledged_revision, stamp())

    try:
        with (open_page or _pdr_browser_page)(target, wait_seconds) as page:
            guard = live.RenewalEditGuard()
            guard.install(page)
            try:
                worker = page.evaluate(production_dry_run.SERVICE_WORKER_JS)
            except Exception:
                worker = None
            worker_problem = production_dry_run.service_worker_verdict(worker)
            if worker_problem:
                return refused(worker_problem)
            try:
                result, ids = _psr_edit(page, guard, intended, record, consume, fill_date or _fill_license_date,
                                        date_kept or _license_date_kept)
            except Exception:
                result, ids = "renewal_failed", None
    except production_dry_run.ClickRefused:
        return refused("production_create_click_not_allowed")
    except RuntimeError as error:
        return refused(_pdr_reason(str(error)))
    except Exception:
        return refused("renewal_crashed")
    try:
        record(result)
    except Exception:
        pass
    if ids is None:
        return _pcr_line(result)
    follow = followup.after_verified_edit(parent, reference, ids, stamp(), read_row or (lambda: _psr_followup_row(reference)),
                                          run_argv or _psr_run_sf, PINNED_SF_ALIAS)
    return json.dumps({"result": result, "salesforce_writeback": follow.get("ids"), "stage": follow.get("stage")},
                      separators=(",", ":"))


def run_production_search_probe(*, environ: Any | None = None, now: datetime | None = None, report_base: Path | None = None,
                                clone_facts: Any = None, open_page: Any = None, wait_seconds: float = MAX_WAIT_SECONDS,
                                load_source: Any = None) -> str:
    """One attended READ-ONLY proof that the name search and the DOMAIN-only search return a known tenant (docs/53).

    Probe-class gate (SURFACE_ONBOARDING_PRODUCTION_PROBE and _REF). The control tenant is picked deterministically from the
    fresh Redash clone; the same two searches the live duplicate check relies on must each return it. Nothing is typed,
    clicked or created; the redacted report keeps pass/fail and a hash of the control name only.
    """
    import hashlib

    from integration.onboarding import production_create_live as live

    environ = os.environ if environ is None else environ
    now = now or datetime.now(timezone.utc)
    try:
        probe_reference = production_probe.probe_gate(environ)
        target = production_probe.probe_target()
    except (production_probe.ProbeRefused, ValueError):
        return json.dumps({"result": "production_search_probe_refused", "reason": "gate_missing"}, separators=(",", ":"))
    outcome: dict[str, Any] = {"result": "production_search_probe_refused", "reason": "search_control_unavailable",
                               "name_search_proven": False, "domain_search_proven": False}
    guard = None
    try:
        facts = (clone_facts or _pdr_clone_facts)(SimpleNamespace(tenant_name="-", email_domain="-.invalid"), now)
        control = facts.get("control") if isinstance(facts, dict) else None
        if control:
            with (open_page or _pdr_browser_page)(target, wait_seconds) as page:
                guard = production_probe.RequestGuard(require_read_body=True)
                guard.install(page)
                _pdr_reader(page, in_app=False)  # read-only command: every read is a reload, no click
                worker = production_dry_run.service_worker_verdict(page.evaluate(production_dry_run.SERVICE_WORKER_JS))
                if worker:
                    outcome["reason"] = worker
                else:
                    name_reply, domain_reply = _pcr_search(page, control["name"]), _pcr_search(page, control["domain"])
                    proven = [live.control_reply_problem(reply, control, field) is None
                              for reply, field in ((name_reply, "name"), (domain_reply, "domain"))]
                    outcome.update(name_search_proven=proven[0], domain_search_proven=proven[1],
                                   control_sha=hashlib.sha256(control["name"].casefold().encode("utf-8")).hexdigest()[:16])
                    ok = all(proven)
                    outcome.update(result="production_search_probe_complete" if ok else "production_search_probe_refused",
                                   reason="proven" if ok else "search_unproven")
    except Exception:
        outcome.update(result="production_search_probe_refused", reason="probe_crashed")
    report = {"schema": 1, "kind": "production_search_probe", "reference": probe_reference, "captured_at":
              now.astimezone(timezone.utc).isoformat(timespec="seconds"), "origin": production_probe.PRODUCTION_ORIGIN,
              **outcome, "clicks": 0, "api_calls": guard.api_report() if guard is not None else [],
              "blocked_requests": guard.blocked_report() if guard is not None else []}
    try:
        production_contract.write_readback_report(report_base or _probe_report_base(), report, now)
    except (ValueError, OSError):
        outcome.update(result="production_search_probe_refused", reason="report_unavailable")
    line = json.dumps({k: outcome[k] for k in ("result", "reason", "name_search_proven", "domain_search_proven")},
                      separators=(",", ":"))
    return line


def live_unreached_click(_inputs: Any) -> Any:
    raise RuntimeError("production_dry_run_form_not_reached")


def live_unreached_readback(_inputs: Any) -> Any:
    raise RuntimeError("production_dry_run_form_not_reached")


def _autopublish_vm_snapshot() -> None:
    """Optional desktop hook (docs/41, default OFF): after a run ends, start the snapshot publisher detached.

    Only with SURFACE_VM_SNAPSHOT_AUTOPUBLISH=1. Best effort: nothing here can change the run's result or exit code
    (every failure is swallowed), and the publisher only writes a zip into its own configured local folder.
    """
    if os.environ.get("SURFACE_VM_SNAPSHOT_AUTOPUBLISH") != "1":
        return
    try:
        tool = Path(__file__).resolve().with_name("publish_vm_snapshot.py")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        subprocess.Popen([sys.executable, str(tool), "--autopublish"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
    except Exception:  # noqa: BLE001 - never affects the run
        pass


if __name__ == "__main__":
    try:
        _exit_code = main()
    finally:
        _autopublish_vm_snapshot()
    raise SystemExit(_exit_code)
