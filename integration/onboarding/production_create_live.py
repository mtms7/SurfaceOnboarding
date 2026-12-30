"""Pure building blocks of the guarded LIVE production CE-only create (docs/53, docs/45 D1-D3, docs/49).

Nothing here opens a connection, starts a process or reads a file. It is plain logic plus duck-typed page helpers:
the request guard that allows exactly ONE create POST, the click log that allows exactly ONE Confirm click, the
confirm click itself, the live duplicate pre-check verdict and the bounded post-create readback. Everything is
unreachable while ``session_readiness.PRODUCTION_RUNNER_SUPPORTED`` is False: the only caller is
``run_production_create`` in tools/attended_ce_only_playwright.py, whose first step is the live production target.

Result words (see ``production_create_ui.ui_status``): ``created_verified`` (readback matches docs/49 exactly),
``created_mismatch`` (a tenant exists but the readback differs: stop, record, never retry) and
``create_outcome_unknown`` (the click may or may not have created a tenant: block the CO for the owner, never retry).

Secrets and values: the readback keeps only the compared fields of ONE row; no token, cookie or header is read.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from typing import Any

from . import production_contract, production_dry_run, production_probe

CREATE_PATH = "/api/v1/backoffice/account/add"
# The one Edit Account after a verified Case 3 create (owner go 2026-11-02): only for the created tenant's id, only while armed.
EDIT_PATH = re.compile(r"/api/v1/backoffice/account/([0-9a-f]{24})/edit")
CONFIRM_LABEL = "Confirm"
CLICK_CONFIRM_CREATE = "confirm_create"
SUBMITTED = "submitted"           # same words as production_create (the orchestrator compares them)
UNCERTAIN = "uncertain"
NOT_CLICKED = "not_clicked"       # nothing was sent: the confirm control could not be used safely
RESPONSE_POLLS = 40               # x 500 ms: how long the one create response is awaited
RESPONSE_POLL_MS = 500
READBACK_ATTEMPTS = 6
READBACK_WAIT_MS = 3_000

LIVE_REASONS = frozenset({
    "live_duplicate_check_missing", "confirm_not_clicked", "production_create_arguments_invalid",
    "production_create_crashed", "production_create_click_not_allowed", "create_second_post_blocked",
    "owner_go_missing", "dry_run_required", "prior_attempt_needs_review", "prior_records_invalid",
    "production_locked_production_dry_run_not_supported", "launch_in_progress", "operator_not_owner",
    "readback_unavailable", "readback_contract_unchecked", "readback_contract_mismatch",
    "readback_name_mismatch", "readback_domains_mismatch", "readback_account_id_missing",
    "readback_account_id_mismatch", "readback_uuid_invalid", "uncertain_submit", "attempt_started",
    "approval_consume_failed", "approval_superseded", "approval_locked", "approval_locked_stale",
    "production_dry_run_login_timeout", "production_session_expired", "production_session_not_ready",
    "dry_run_old", "salesforce_org_not_pinned", "country_code_unavailable", "salesforce_alias_not_pinned", "intended_unavailable", "production_dry_run_form_not_reached", "search_unproven", "search_control_unavailable",
    "confirm_preflight_failed", "extra_pages_open", "launch_ticket_invalid", "source_recheck_unavailable",
    "approval_revision_drift", "salesforce_prior_uuid_present", "live_source_check_missing", "service_worker_present", "service_worker_check_failed",
    "readback_payload_mismatch", "readback_payload_unchecked", "form_changed_during_checks", "form_recheck_missing",
    "duplicate_check_stale",
    # Case 3 live create (path B, owner go 2026-10-22): the approval bound to the tenant name, the IDs, the tier rule.
    "approval_tenant_name_drift", "approval_tenant_name_missing", "tenant_name_not_confirmed", "surface_account_id_present",
    "approval_route_mismatch", "approval_co_mismatch", "approval_ref_mismatch", "case3_tier_values_mismatch", "tier_unknown",
    # Many domains (owner request 2026-12-30, CO-0920): more than one run can search live before its reads go stale.
    "duplicate_check_too_many_domains",
})


def live_known_reason(code: object) -> str:
    """``code`` when it is one of the fixed reason codes (dry run or live), else ``unexpected_error`` (never free text)."""
    if isinstance(code, str) and code in LIVE_REASONS:
        return code
    return production_dry_run.known_reason(code)


# --- The one create body, kept redacted -----------------------------------------------------------------------------------

MAX_BODY_CHARS = 200_000
MAX_KEPT_TEXT = 40
# String fields whose value is a setting, never a name, domain, address or token: kept as sent so a deviation is visible.
NON_IDENTIFYING_TEXT = frozenset({
    "accountType", "accountCountryCode", "scanningInterval", "leakedCredentialsScanningInterval", "license.licenseType",
    "license.assetsNumber", "license.domainsNumber", "license.startDate", "license.expirationDate"})


class _Redacted:
    """A value that was not kept (only its type name): never equal to anything the contract expects."""

    __slots__ = ("kind",)

    def __init__(self, kind: str) -> None:
        self.kind = kind

    def __repr__(self) -> str:
        return f"<{self.kind}>"


def _text_ok(want: Any, value: str) -> bool:
    if isinstance(want, production_contract._Shape):
        return want.matches(value)
    return isinstance(want, str) and value == want


def _identifying(name: str, value: Any, want: Any) -> tuple[bool, Any]:
    """(matched, kept) for a string or list-of-strings field outside NON_IDENTIFYING_TEXT. A match keeps NOTHING."""
    if isinstance(value, str):
        return _text_ok(want, value), _Redacted("str")
    if isinstance(want, list) and len(want) == len(value) and all(isinstance(v, str) for v in value):
        return all(_text_ok(w, v) for w, v in zip(want, value)), _Redacted("list")
    return False, _Redacted("list")


def redact_create_body(raw: Any, expected: Mapping[str, Any]) -> tuple[dict[str, Any], frozenset[str]] | None:
    """``(kept, matched)`` of the create body, or None when it is unreadable. ``kept`` is a flat {dotted name: value}.

    Booleans, numbers, null, empty lists and the NON_IDENTIFYING_TEXT settings are kept as sent. An identifying string
    (name, domain, email, person name) is never kept: when it equals what the runner expected its field NAME goes to
    ``matched`` (and is left out of ``kept``); a deviating one is kept as its type only.
    """
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = bytes(raw).decode("utf-8")
        except UnicodeDecodeError:
            return None
    if not isinstance(raw, str) or not raw.strip() or len(raw) > MAX_BODY_CHARS:
        return None
    try:
        body = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    kept: dict[str, Any] = {}
    matched: set[str] = set()
    for name, value in production_contract._flatten(body).items():
        if value is None or isinstance(value, (bool, int, float)) or (isinstance(value, (list, dict)) and not value):
            kept[name] = value
        elif name in NON_IDENTIFYING_TEXT and isinstance(value, str) and len(value) <= MAX_KEPT_TEXT:
            kept[name] = value
        elif isinstance(value, (str, list)) and all(isinstance(v, str) for v in ([value] if isinstance(value, str) else value)):
            ok, stand_in = _identifying(name, value, expected.get(name))
            if ok:
                matched.add(name)
            else:
                kept[name] = stand_in
        else:
            kept[name] = _Redacted(type(value).__name__)
    return kept, frozenset(matched)


# --- Request guard: reads plus exactly one armed create POST -------------------------------------------------------

def is_create_request(method: object, url: object) -> bool:
    """True only for POST on the exact production origin and the exact create path (no other path, query ignored)."""
    return (str(method).upper() == "POST" and production_probe.url_origin(url) == production_probe.PRODUCTION_ORIGIN
            and production_probe.url_path(url) == CREATE_PATH)


def edit_request_id(method: object, url: object) -> str | None:
    """The tenant id of a POST to the exact production edit path (query ignored), else None."""
    if str(method).upper() != "POST" or production_probe.url_origin(url) != production_probe.PRODUCTION_ORIGIN:
        return None
    found = EDIT_PATH.fullmatch(production_probe.url_path(url) or "")
    return found.group(1) if found else None


def scan_now_request_id(method: object, url: object) -> str | None:
    """The tenant id of a POST to the exact production "Scan now" path (query ignored), else None (owner request 2026-11-05)."""
    from . import production_case3_scan_now as scan_now

    if production_probe.url_origin(url) != production_probe.PRODUCTION_ORIGIN:
        return None
    return scan_now.request_id(method, production_probe.url_path(url) or "")


def live_request_decision(method: str, url: str, *, armed: bool, post_data: object = None) -> tuple[bool, str]:
    """(allowed, reason): the dry-run table (a table POST needs a validated read body), plus the create POST while ``armed``.
    Everything else is aborted."""
    if is_create_request(method, url):
        return (True, "armed_create_post") if armed else (False, "create_post_not_armed")
    return production_dry_run.request_decision(method, url, post_data)


class LiveRequestGuard(production_dry_run.DryRunRequestGuard):
    """The dry-run guard that lets ONE armed create POST through and aborts every other write, a second create included.

    ``arm()`` is called immediately before the one Confirm click. The first create request disarms the guard at once
    (before it is continued), so a repeated click, a retry by the page or a second fetch is aborted and counted.
    """

    def __init__(self) -> None:
        super().__init__()
        self.armed = False
        self.create_used = False
        self.create_blocked = 0
        self.popups = 0
        self.expected_payload: Mapping[str, Any] | None = None  # docs/49 s.1, set before the click
        self.create_body: dict[str, Any] | None = None          # the ONE allowed body, redacted (never persisted raw)
        self.create_matched: frozenset[str] = frozenset()       # identifying fields that equalled the expectation
        # The one post-create Edit Account (Case 3, owner go 2026-11-02): its own arm, one tenant id, one request.
        self.edit_target: str | None = None
        self.edit_armed = False
        self.edit_used = False
        self.edit_blocked = 0
        # The one "Scan now" after a verified Case 3 create (owner request 2026-11-05): its own arm, one tenant id, one request.
        self.scan_target: str | None = None
        self.scan_armed = False
        self.scan_used = False
        self.scan_blocked = 0

    def install(self, page: Any) -> None:
        """Route the PAGE exactly like the dry-run guard (``page.route("**/*")``, proven live in dry runs #5-#7) and count
        every popup / new page.

        2026-10-19: the first live create (00:11Z) used a CONTEXT-level route, never exercised live, and ended on about:blank
        with tenantManagement pending (``production_session_not_ready``). Popups and new pages are not covered by the page
        route; they stay fail closed: any extra page before the click refuses (``pre_arm_problem``) and any after it makes
        the outcome unknown (``post_click_problem``). A new page is also routed best effort. Raises when the page cannot be
        routed: the live create must not run unguarded.
        """
        page.route("**/*", self.handle)
        context = getattr(page, "context", None)
        for target, event, handler in ((page, "response", self.on_response), (context, "page", self._on_popup),
                                       (page, "popup", self._on_popup)):
            try:
                target.on(event, handler)
            except Exception:
                pass

    def _on_popup(self, new_page: Any) -> None:
        self.popups += 1
        try:
            new_page.route("**/*", self.handle)
        except Exception:
            pass  # still counted: an extra page refuses before the click and makes the outcome unknown after it

    def arm(self) -> None:
        if not self.create_used:
            self.armed = True

    def disarm(self) -> None:
        self.armed = False

    def handle(self, route: Any) -> None:
        try:
            method, url = str(route.request.method).upper(), str(route.request.url)
        except Exception:
            route.abort()
            return
        edit = edit_request_id(method, url)
        if edit is not None:
            self._handle_edit(route, method, url, edit)
            return
        scan = scan_now_request_id(method, url)
        if scan is not None:
            self._handle_scan_now(route, method, url, scan)
            return
        if not is_create_request(method, url):
            super().handle(route)
            return
        where = self._where(url)
        if not (self.armed and not self.create_used):
            self.blocked[(method, where)] = self.blocked.get((method, where), 0) + 1
            self.create_blocked += 1
            route.abort()
            return
        self.create_used, self.armed = True, False
        entry = self.api_calls.setdefault((method, where), {"count": 0, "statuses": set()})
        entry["count"] += 1
        try:  # capture must never stop the one allowed create: any failure leaves the body unreadable (a mismatch later)
            kept = redact_create_body(getattr(route.request, "post_data", None), self.expected_payload or {})
            self.create_body, self.create_matched = kept if kept is not None else (None, frozenset())
        except Exception:
            self.create_body, self.create_matched = None, frozenset()
        route.continue_()

    def arm_edit(self, account_id: str) -> None:
        """Allow ONE edit POST for ``account_id`` (only after the create was used; never a second edit)."""
        if self.create_used and not self.edit_used and isinstance(account_id, str):
            self.edit_target, self.edit_armed = account_id, True

    def disarm_edit(self) -> None:
        self.edit_armed = False

    def _handle_edit(self, route: Any, method: str, url: str, account_id: str) -> None:
        where = self._where(url)
        if not (self.edit_armed and not self.edit_used and account_id == self.edit_target):
            self.blocked[(method, where)] = self.blocked.get((method, where), 0) + 1
            self.edit_blocked += 1
            route.abort()
            return
        self.edit_used, self.edit_armed = True, False  # disarmed before it is continued: a repeat is aborted and counted
        entry = self.api_calls.setdefault((method, where), {"count": 0, "statuses": set()})
        entry["count"] += 1
        route.continue_()

    def arm_scan_now(self, account_id: str) -> None:
        """Allow ONE "Scan now" POST for ``account_id`` (only after the create was used; never a second one)."""
        if self.create_used and not self.scan_used and isinstance(account_id, str):
            self.scan_target, self.scan_armed = account_id, True

    def disarm_scan_now(self) -> None:
        self.scan_armed = False

    def _handle_scan_now(self, route: Any, method: str, url: str, account_id: str) -> None:
        where = self._where(url)
        if not (self.scan_armed and not self.scan_used and account_id == self.scan_target):
            self.blocked[(method, where)] = self.blocked.get((method, where), 0) + 1
            self.scan_blocked += 1
            route.abort()
            return
        self.scan_used, self.scan_armed = True, False  # disarmed before it is continued: a repeat is aborted and counted
        entry = self.api_calls.setdefault((method, where), {"count": 0, "statuses": set()})
        entry["count"] += 1
        route.continue_()

    def payload_mismatches(self) -> list[str]:
        """Field NAMES where the captured create body differs from ``expected_payload`` (docs/49 s.1); never values."""
        if not isinstance(self.expected_payload, Mapping):
            return ["payload_expectation_unavailable"]
        if self.create_body is None:
            return ["body_unreadable"]
        pending = {name: want for name, want in self.expected_payload.items() if name not in self.create_matched}
        return production_contract.compare_payload(pending, self.create_body)

    def create_statuses(self) -> list[int]:
        entry = self.api_calls.get(("POST", CREATE_PATH))
        return sorted(entry["statuses"]) if entry else []

    def create_requests(self) -> int:
        entry = self.api_calls.get(("POST", CREATE_PATH))
        return int(entry["count"]) if entry else 0

    def pre_click_create_attempts(self) -> int:
        """Create POSTs aborted because the guard was not armed (a stray submit during the fill)."""
        return self.create_blocked if not self.create_used else 0


class RenewalEditGuard(LiveRequestGuard):
    """The live guard of a production Surface renewal (owner go 2026-11-03): NO create is ever let through (``arm`` does
    nothing) and exactly ONE edit POST for the one tenant id armed just before its Confirm; every other write is aborted."""

    def arm(self) -> None:
        self.armed = False

    def arm_edit(self, account_id: str) -> None:
        if not self.create_used and not self.edit_used and isinstance(account_id, str):
            self.edit_target, self.edit_armed = account_id, True

    def arm_scan_now(self, account_id: str) -> None:
        self.scan_armed = False  # a renewal never starts a scan


# --- Click log: the one Confirm ----------------------------------------------------------------------------------------

class LiveClickLog(production_dry_run.ClickLog):
    """The dry-run click log plus exactly one ``confirm_create`` click on a control labelled exactly "Confirm"."""

    def __init__(self) -> None:
        super().__init__()
        self.confirm_clicks = 0

    def click(self, kind: str, locator: Any, label: str = "", **kwargs: Any) -> None:
        if kind != CLICK_CONFIRM_CREATE:
            super().click(kind, locator, label, **kwargs)
            return
        if kwargs.get("force") or label != CONFIRM_LABEL or self.confirm_clicks >= 1:
            raise production_dry_run.ClickRefused("production_create_click_not_allowed")
        self.confirm_clicks += 1  # counted BEFORE the click: even a click that raises can never be repeated
        locator.click(**kwargs)
        self.kinds.append(kind)


def pre_arm_problem(page: Any, guard: LiveRequestGuard) -> str | None:
    """Re-checked immediately before arming: no service worker, no popup opened, no second production page."""
    try:
        worker = page.evaluate(production_dry_run.SERVICE_WORKER_JS)
    except Exception:
        worker = None
    problem = production_dry_run.service_worker_verdict(worker)
    if problem:
        return problem
    if guard.popups:
        return "extra_pages_open"
    try:
        pages = list(page.context.pages)
    except Exception:
        return "extra_pages_open"
    same = [p for p in pages if p is not page and production_probe.url_origin(getattr(p, "url", "")) == production_probe.PRODUCTION_ORIGIN]
    return "extra_pages_open" if same else None


def post_click_problem(page: Any, guard: LiveRequestGuard) -> str | None:
    """After the click: ANY popup, new page or service worker (before or after the click) makes the outcome unknown."""
    return pre_arm_problem(page, guard)


def confirm_preflight(page: Any, *, locate: Callable[[Any], Any] | None = None,
                      wait_enabled: Callable[[Any, Any], bool] | None = None) -> str | None:
    """The locate / enabled / scroll / hit-test checks of the Confirm control WITHOUT clicking (also run by the dry run).

    None when the one exact "Confirm" control is present, enabled, visible and is the element under the pointer after
    scrolling it into view; else ``confirm_preflight_failed``.
    """
    try:
        found = locate(page) if locate is not None else page.get_by_role("button", name=CONFIRM_LABEL, exact=True)
        if found is None or production_probe._count(found) != 1:
            return "confirm_preflight_failed"
        button = found.first
        if wait_enabled is not None and not wait_enabled(page, found):
            return "confirm_preflight_failed"
        if not button.is_visible() or not button.is_enabled():
            return "confirm_preflight_failed"
        button.scroll_into_view_if_needed()
        if button.evaluate(production_dry_run.HIT_TEST_JS) is not True:
            return "confirm_preflight_failed"
    except Exception:
        return "confirm_preflight_failed"
    return None


def click_confirm_once(page: Any, guard: LiveRequestGuard, clicks: LiveClickLog, *, timeout_ms: int = 5_000,
                       locate: Callable[[Any], Any] | None = None,
                       wait_enabled: Callable[[Any, Any], bool] | None = None) -> str:
    """Click the one enabled "Confirm" control exactly once and judge the single create response.

    ``NOT_CLICKED`` when the control is missing, not unique, disabled or covered (nothing was sent). Otherwise the
    guard is armed, ONE click is made (no retry, no force), the guard is disarmed again and the result is
    ``SUBMITTED`` only for exactly one create request answered 200 and no blocked second create; every other case
    (no response, another status, a second create attempt, an exception during the click) is ``UNCERTAIN``.
    """
    # ``locate`` / ``wait_enabled`` are the Dev runner's proven helpers (``_locate_confirm_button``, ``_confirm_enabled``):
    # the single exact-name "Confirm" control and the bounded wait for it to enable (no date fallback, nothing changed).
    try:
        found = locate(page) if locate is not None else page.get_by_role("button", name=CONFIRM_LABEL, exact=True)
        if found is None or production_probe._count(found) != 1:
            return NOT_CLICKED
        button = found.first
        if wait_enabled is not None and not wait_enabled(page, found):
            return NOT_CLICKED
        if not button.is_visible() or not button.is_enabled():
            return NOT_CLICKED
        button.scroll_into_view_if_needed()  # the hit test must run on the control as the click will see it
        if button.evaluate(production_dry_run.HIT_TEST_JS) is not True:  # the element under the pointer must be Confirm
            return NOT_CLICKED
        if pre_arm_problem(page, guard) is not None:
            return NOT_CLICKED
    except Exception:
        return NOT_CLICKED
    guard.arm()
    try:
        clicks.click(CLICK_CONFIRM_CREATE, button, CONFIRM_LABEL, timeout=timeout_ms)
    except production_dry_run.ClickRefused:
        guard.disarm()
        return NOT_CLICKED
    except Exception:
        guard.disarm()
        return UNCERTAIN  # the click may have reached the page before the error: unknown, never repeated
    try:
        for _poll in range(RESPONSE_POLLS):
            if guard.create_statuses():
                break
            page.wait_for_timeout(RESPONSE_POLL_MS)
    except Exception:
        pass
    finally:
        guard.disarm()
    if guard.create_blocked or guard.create_requests() != 1 or guard.create_statuses() != [200]:
        return UNCERTAIN
    if post_click_problem(page, guard) is not None:
        return UNCERTAIN  # a page opened or a worker appeared around the click: never SUBMITTED-clean
    return SUBMITTED


# --- Live duplicate pre-check verdict ------------------------------------------------------------------------------------

def live_duplicate_problem(name_reply: object, domain_reply: object, demo_reply: object, tenant_name: str,
                           primary_domain: str) -> str | None:
    """None only when the name search, the domain search and the demo list are all readable and clear; else a reason.

    Stricter than the dry run on purpose: the DOMAIN search is a text search, so any row it returns refuses even when
    the row's own fields were not returned, unless that row is readable as retired (``production_dry_run.retired_row``,
    owner decision 2026-11-23) and does not carry the target name; a partial page (count above the rows) refuses. A missing
    match is never a clearance: an unreadable, partial, non-200 or odd reply is ``duplicate_check_unavailable`` /
    ``duplicate_ambiguous``.
    """
    problem = production_dry_run.search_verdict(name_reply, tenant_name, (primary_domain,))
    if problem is not None:
        return problem
    status = production_dry_run._status(domain_reply)
    if status in (401, 403):
        return "production_session_expired"
    rows = domain_reply.get("rows") if isinstance(domain_reply, Mapping) else None
    total = domain_reply.get("total") if isinstance(domain_reply, Mapping) else None
    if status != 200 or not isinstance(rows, list) or type(total) is not int or total < 0:
        return "duplicate_check_unavailable"
    if total != len(rows):
        return "duplicate_in_production"
    target = _norm(tenant_name)
    for row in rows:
        if not isinstance(row, Mapping) or _norm(row.get("name")) == target or not production_dry_run.retired_row(row):
            return "duplicate_in_production"
    return production_dry_run.demo_verdict(demo_reply)


def live_row_named(name_reply: object, names: tuple[str, ...]) -> bool:
    """The name search returned a tenant that is not retired and carries one of ``names`` exactly. It can only stop a create: an
    unreadable reply is judged by ``live_duplicate_problem``."""
    rows = name_reply.get("rows") if isinstance(name_reply, Mapping) else None
    wanted = {_norm(name) for name in names} - {""}
    return any(isinstance(row, Mapping) and _norm(row.get("name")) in wanted and not production_dry_run.retired_row(row)
               for row in (rows if isinstance(rows, list) else ()))


def _norm(value: object) -> str:
    return " ".join(value.casefold().split()) if isinstance(value, str) else ""


def clone_search_control(tenants: object) -> dict[str, str] | None:
    """Deterministic positive-control tenant from the fresh Redash clone: live (enabled, not deleted), a non-empty name and
    primary domain, each unique in the clone (so one row is expected back). Smallest SHA-256 of name|domain wins; None if no
    tenant qualifies. The name itself is never recorded (callers keep a hash)."""
    import hashlib

    if not isinstance(tenants, (list, tuple)):
        return None
    usable = []
    owners: dict[str, int] = {}  # how many clone tenants claim a domain (primary or alternate, deleted ones included)
    for tenant in tenants:
        if not isinstance(tenant, Mapping):
            continue
        claimed = {_norm(tenant.get("account_domain")), *(_norm(d) for d in (tenant.get("alternate_domains") or ())
                                                          if isinstance(d, str))}
        for domain in claimed - {""}:
            owners[domain] = owners.get(domain, 0) + 1
    for tenant in tenants:
        if (isinstance(tenant, Mapping) and tenant.get("enabled") is True and tenant.get("is_deleted") is not True
                and isinstance(tenant.get("account_name"), str) and isinstance(tenant.get("account_domain"), str)
                and tenant["account_name"].strip() and tenant["account_domain"].strip()):
            usable.append((_norm(tenant["account_name"]), _norm(tenant["account_domain"]), tenant))
    names = [u[0] for u in usable]

    def leaks(name: str, domain: str) -> bool:
        # A name that contains the domain (or its first label) would let the DOMAIN control pass through the name field.
        label = domain.split(".", 1)[0].strip()
        return domain in name or (bool(label) and label in name)

    unique = [u for u in usable if names.count(u[0]) == 1 and owners.get(u[1]) == 1 and not leaks(u[0], u[1])]
    if not unique:
        return None
    best = min(unique, key=lambda u: hashlib.sha256((u[0] + "|" + u[1]).encode("utf-8")).hexdigest())
    return {"name": best[2]["account_name"].strip(), "domain": best[2]["account_domain"].strip()}


def control_problem(control: object, name_reply: object, domain_reply: object) -> str | None:
    """RUNTIME POSITIVE CONTROL of the two searches, in the same session right before the real checks.

    ``control`` = {"name", "domain"} of a live tenant taken from the fresh Redash clone. The name search for its name and
    the domain search for its domain must each return a row of THAT tenant; otherwise the search is unproven and the
    run refuses (``search_control_unavailable`` without a control, ``search_unproven`` when it is not found). An empty
    reply therefore never counts as a clearance.
    """
    if not (isinstance(control, Mapping) and isinstance(control.get("name"), str) and control["name"].strip()
            and isinstance(control.get("domain"), str) and control["domain"].strip()):
        return "search_control_unavailable"
    for reply, field in ((name_reply, "name"), (domain_reply, "domain")):
        problem = control_reply_problem(reply, control, field)
        if problem is not None:
            return problem
    return None


def control_reply_problem(reply: object, control: Mapping[str, Any], field: str) -> str | None:
    """None only when ``reply`` PROVES the ``field`` search ("name" or "domain") for ``control``; else a reason code.

    The reply must be a readable 200 whose ``total`` is an int not larger than the rows returned (a server that ignored the
    filter reports more matches than rows: truncated, never a proof), and it must hold the control's own row: the exact
    normalised name for the name search, and for the domain search a row with the exact normalised primary domain AND the
    control's name (so a lookalike or an unfiltered page of rows cannot pass).
    """
    status = production_dry_run._status(reply)
    if status in (401, 403):
        return "production_session_expired"
    rows = reply.get("rows") if isinstance(reply, Mapping) else None
    total = reply.get("total") if isinstance(reply, Mapping) else None
    if status != 200 or not isinstance(rows, list) or type(total) is not int or total < 0 or total > len(rows):
        return "search_unproven"
    name = _norm(control.get("name"))
    domain = production_dry_run._norm_domain(control.get("domain"))
    if not name or not domain:
        return "search_unproven"
    for row in rows:
        if not isinstance(row, Mapping) or _norm(row.get("name")) != name:
            continue
        if field == "name" or production_dry_run._norm_domain(row.get("domain")) == domain:
            return None
    return "search_unproven"


def checked_duplicate_problem(control: object, control_replies: tuple[object, object], name_reply: object,
                              domain_reply: object, demo_reply: object, tenant_name: str, primary_domain: str) -> str | None:
    """The positive control first (it must pass), then ``live_duplicate_problem`` on the real target."""
    problem = control_problem(control, control_replies[0], control_replies[1])
    if problem is not None:
        return problem
    return live_duplicate_problem(name_reply, domain_reply, demo_reply, tenant_name, primary_domain)


# --- Post-create readback ---------------------------------------------------------------------------------------------------

def analyse_readback(reply: object, intended: Mapping[str, Any], expected_row: Mapping[str, Any]) -> tuple[str, dict[str, Any] | None]:
    """(state, found). states: ``session_expired``, ``unavailable``, ``not_found`` (poll again) or ``found``.

    ``found`` is the mapping ``production_create.run`` compares: tenant_name, domains (the primary domain), account_id,
    account_uuid and ``contract_mismatches`` (field NAMES from ``production_contract.compare_readback``; a UUID that is
    not 32 lowercase hex adds ``accountUuid``). A row problem (duplicate name, other domain, case variant) is reported
    as a mismatch name ``row_<code>`` with no identity fields, so it can never verify.
    """
    status = reply.get("status") if isinstance(reply, Mapping) else None
    if status in (401, 403):
        return "session_expired", None
    rows = reply.get("rows") if isinstance(reply, Mapping) else None
    total = reply.get("total") if isinstance(reply, Mapping) else None
    if status != 200 or not isinstance(rows, list) or type(total) is not int or total < 0:
        return "unavailable", None
    name, domain = str(intended.get("tenant_name") or ""), str(intended.get("primary_domain") or "")
    if total > len(rows):
        return "found", {"contract_mismatches": ["row_ambiguous_rows"]}
    row, code = production_contract.select_unique_row(rows, name, domain)
    if row is None:
        if code == "no_match":
            return "not_found", None
        return "found", {"contract_mismatches": [f"row_{code}"]}
    mismatches, uuid_ok = production_contract.compare_readback(expected_row, row)
    mismatches = list(mismatches) + ([] if uuid_ok else ["accountUuid"])
    found: dict[str, Any] = {"contract_mismatches": mismatches}
    for key, source in (("tenant_name", "accountName"), ("account_id", "id"), ("account_uuid", "accountUuid")):
        value = row.get(source)
        if isinstance(value, str):
            found[key] = value
    found["domains"] = [row["accountDomain"]] if isinstance(row.get("accountDomain"), str) else []
    return "found", found


def poll_readback(fetch: Callable[[], object], intended: Mapping[str, Any], expected_row: Mapping[str, Any],
                  wait: Callable[[int], None], *, attempts: int = READBACK_ATTEMPTS,
                  wait_ms: int = READBACK_WAIT_MS) -> dict[str, Any] | None:
    """Bounded, read-only polling: ``found`` as soon as the row exists, else None (never an invented success).

    ``fetch`` performs one page-context search and returns its reply; ``wait`` sleeps ``wait_ms`` between attempts.
    A session problem or an unreadable reply stops at once (None): nothing here ever clicks or retries a create.
    """
    for attempt in range(max(1, int(attempts))):
        try:
            state, found = analyse_readback(fetch(), intended, expected_row)
        except Exception:
            return None
        if state == "found":
            return found
        if state != "not_found":
            return None
        if attempt + 1 < attempts:
            try:
                wait(wait_ms)
            except Exception:
                return None
    return None
