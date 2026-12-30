"""The read-only pages of the viewer role: Onboarding (next, in progress, done), Tenants (search) and Approvals (docs/72; owner
go 2026-12-28, Tenants and Approvals added on the owner's request of 2026-12-29).

Pure: no file, network, process or Salesforce access. The dashboard collects the facts and passes them in as ``CoFacts``,
``TenantFacts`` and ``ApprovalFacts``. Those classes ARE the allow-list: no field for who a primary user is, a comment, an e-mail
domain, an account UUID, an approval ID or an error text, so none of them can reach a viewer page. The tenant ID, quota and
alternate domains are only on the Tenants page (owner request 2026-12-29: viewers validate the tenant with the same details as the
operator). Every reason is a fixed phrase of this module.

Honesty rules: a missing or unreadable input is never green and never zero; "Ready" needs fresh Salesforce data, a clear tenant
check and readable dashboard records; "Done" is Salesforce's own stage Onboarding Completed, with Salesforce's own date.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from html import escape
from typing import Any

STAGES = ("New", "Request Approved", "Account Scanning", "Scan Completed Successfully", "User Created", "Onboarding Completed")
STAGE_HINTS = {
    "New": "Waiting for the approval in Salesforce.",
    "Request Approved": "Approved in Salesforce; the tenant is not created yet.",
    "Account Scanning": "The tenant exists; its first scan is pending or running.",
    "Scan Completed Successfully": "The first scan finished; the customer user is next.",
    "User Created": "The customer user exists; the onboarding is about to be closed.",
    "Onboarding Completed": "Closed in Salesforce.",
}
WAITING_STAGES = frozenset({"New", "Request Approved"})
TENANT_STAGES = frozenset({"Account Scanning", "Scan Completed Successfully", "User Created"})
COMPLETED_STAGE = "Onboarding Completed"
APPROVED, REJECTED = "Approved", "Rejected"

NEXT, PROGRESS, DONE = "next", "progress", "done"
OK, WARN, NEUTRAL = "chip-ok", "chip-warn", "chip-neutral"
TEAM, APPROVER, NOBODY = "Onboarding team", "Salesforce approver", "Nobody yet"

# What the dashboard's own create records say about a CO.
RECORD_VERIFIED, RECORD_UNCONFIRMED, RECORD_STOPPED = "verified", "unconfirmed", "stopped"
RECORD_NONE, RECORD_UNAVAILABLE = "none", "unavailable"
RECORD_TEXT = {
    RECORD_VERIFIED: (OK, "Tenant created and read back"),
    RECORD_UNCONFIRMED: (WARN, "Creation not confirmed"),
    RECORD_STOPPED: (NEUTRAL, "Attempt stopped before creation"),
    RECORD_NONE: (NEUTRAL, "No dashboard record"),
    RECORD_UNAVAILABLE: (WARN, "Records not available"),
}
# ``production_views.production_check`` codes. Any code not named here is "not verified".
CLEAR_CHECKS = frozenset({"clear", "duplicate_inactive"})
FOUND_CHECKS = frozenset({"onboarded", "tenant_found"})
MATCH_CHECKS = frozenset({"live_paid", "ambiguous", "duplicate", "other_tenants"})
CHECKING = "checking"

DONE_DAYS = 30
DONE_DAYS_ALL = 90  # what the Salesforce query covers
COMPLETED_LIMIT = 500
SEARCH_MAX = 60
TENANT_SEARCH_MIN = 2      # a search first: the page never lists every customer
TENANT_ROWS_MAX = 50
ALTERNATES_MAX = 20        # as on the operator's page
TENANTS_PATH, APPROVALS_PATH = "/prod/tenants", "/prod/approvals"
APPROVAL_STATES = {"valid": (OK, "Valid"), "expired": (WARN, "Expired"), "consumed": (NEUTRAL, "Used"),
                   "superseded": (NEUTRAL, "Replaced")}
SALESFORCE_ORIGIN = "https://pentera.my.salesforce.com"

CO_REFERENCE = re.compile(r"CO-[0-9]{4,10}")
_RECORD_ID = re.compile(r"[A-Za-z0-9]{15}(?:[A-Za-z0-9]{3})?")
_STAMP = "%Y-%m-%dT%H:%M:%SZ"
_STAMP_SHAPE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
ROW_KEYS = frozenset({"co", "account", "product", "type", "completed_at", "record_id"})
_PRODUCT = {"Surface & Credential Exposure": "Surface + CE"}
_TYPE = {"New Product Onboarding": "New", "Renewal of Existing Product": "Renewal",
         "Renewal of Surface + New Credential Exposure Module": "Renewal + new CE",
         "Renewal of Credential Exposure Module + New Surface Product": "Renewal CE + new Surface"}


@dataclass(frozen=True, slots=True)
class CoFacts:
    """Everything a viewer page may know about one CO (codes, dates and display names only)."""

    co: str
    account: str = ""
    product: str = ""
    kind: str = ""
    stage: str = ""
    approval: str = ""
    start: str = ""            # ISO date, "" = not available
    completed_at: str = ""     # UTC stamp, "" = not available
    route: bool = False        # the dashboard can onboard or renew it
    renewal: bool = False
    renewed: bool = False      # the tenant's licence already reaches the subscription end
    check: str = ""            # production check code, "" = not checked
    record: str = RECORD_NONE
    record_at: str = ""        # UTC stamp of that record
    uuid_written: bool = False
    stage_read_back: str = ""  # the newest stage move the dashboard re-read
    record_id: str = ""        # Salesforce record ID, only for the link


@dataclass(frozen=True, slots=True)
class TenantFacts:
    """Everything the viewer's Tenants page may know about one production tenant."""

    name: str
    region: str
    domain: str = ""           # the main domain only: it tells two similar names apart
    licence: str = ""
    start: str = ""            # ISO dates, "" = not available
    end: str = ""
    scan_at: str = ""          # UTC stamp of the last scan
    scan_status: str = ""
    primary_user: bool | None = None  # present or not; never who
    state: str = ""            # enabled / disabled / deleted
    # The "Details" of a row, the same facts as the operator's page (owner request 2026-12-29). "" = not available.
    tenant_id: str = ""
    has_uuid: bool = True      # whether the account UUID is filled in; never the UUID
    quota: str = ""            # assets / domains / subdomains
    alternates: tuple[str, ...] = ()
    interval: str = ""
    spycloud: bool | None = None
    scan_duration: str = ""
    live_status: str = ""      # the dashboard's own newer BackOffice read, when there is one
    live_at: str = ""


@dataclass(frozen=True, slots=True)
class RegionFacts:
    """One region of the tenant list. ``loaded`` False = not available, which is never shown as "no tenants"."""

    name: str
    loaded: bool
    tenants: int = 0
    data_at: datetime | None = None
    stale: bool = False


@dataclass(frozen=True, slots=True)
class ApprovalFacts:
    """Everything the viewer's Approvals page may know about one create approval (never its ID)."""

    co: str
    customer: str = ""
    route: str = ""
    issued_by: str = ""
    issued_at: str = ""
    expires_at: str = ""
    state: str = ""            # valid / expired / consumed / superseded
    listed: bool = False       # the CO has a viewer page


@dataclass(frozen=True, slots=True)
class Status:
    bucket: str
    label: str
    tone: str
    reason: str
    actor: str


@dataclass(frozen=True, slots=True)
class Sources:
    """When each source was read (UTC) and which lists could be loaded."""

    now: datetime
    salesforce_at: datetime | None = None
    tenants_at: datetime | None = None
    records_at: datetime | None = None
    completed_at: datetime | None = None
    queue_ok: bool = False
    completed_ok: bool = False
    stale_hours: float = 6.0

    @property
    def stale(self) -> bool:
        return self.salesforce_at is None or self.now - self.salesforce_at > timedelta(hours=self.stale_hours)

    @property
    def completed_stale(self) -> bool:
        return self.completed_at is None or self.now - self.completed_at > timedelta(hours=self.stale_hours)


# --- Published data (viewer_data.json) ------------------------------------------------------------------------------------

def parse_stamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not _STAMP_SHAPE.fullmatch(value):
        return None
    try:
        return datetime.strptime(value, _STAMP).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def stamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime(_STAMP)


def utc_stamp(value: Any) -> str:
    """A Salesforce date-time (``2026-12-22T10:00:00.000+0000``) as a UTC stamp; "" when it is not one."""
    if not isinstance(value, str):
        return ""
    text = re.sub(r"([+-][0-9]{2})([0-9]{2})$", r"\1:\2", value.replace("Z", "+00:00"))
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return ""
    return "" if parsed.tzinfo is None else stamp(parsed)


def valid_record_id(value: Any) -> str:
    return value if isinstance(value, str) and _RECORD_ID.fullmatch(value) else ""


def _name(value: Any) -> str:
    return " ".join(value.split())[:160] if isinstance(value, str) else ""


def clean_row(raw: Any) -> dict[str, str]:
    """One completed CO, exactly ``ROW_KEYS``. Raises ValueError: a bad row makes the list unavailable, never shorter."""
    if not isinstance(raw, Mapping) or set(raw) != ROW_KEYS:
        raise ValueError("completed_row_shape")
    if not isinstance(raw["co"], str) or not CO_REFERENCE.fullmatch(raw["co"]) or parse_stamp(raw["completed_at"]) is None:
        raise ValueError("completed_row_value")
    return {"co": raw["co"], "completed_at": raw["completed_at"], "record_id": valid_record_id(raw["record_id"]),
            **{key: _name(raw[key]) for key in ("account", "product", "type")}}


def parse_data(raw: Any) -> dict[str, Any]:
    """``viewer_data.json`` checked again on every read: ``{"queue_read_at", "read_at", "rows", "record_ids"}``.

    ``rows`` is None when the completed list was never read or is malformed (the page then says so)."""
    empty: dict[str, Any] = {"queue_read_at": None, "read_at": None, "rows": None, "record_ids": {}}
    if not isinstance(raw, Mapping):
        return empty
    ids = raw.get("record_ids")
    result = {**empty, "queue_read_at": parse_stamp(raw.get("queue_read_at")),
              "record_ids": {co: value for co, value in ids.items() if isinstance(co, str) and CO_REFERENCE.fullmatch(co)
                             and valid_record_id(value)} if isinstance(ids, Mapping) else {}}
    read_at, rows = parse_stamp(raw.get("read_at")), raw.get("rows")
    if read_at is None or not isinstance(rows, list) or len(rows) > COMPLETED_LIMIT:
        return result
    try:
        cleaned = [clean_row(row) for row in rows]
    except ValueError:
        return result
    return {**result, "read_at": read_at, "rows": cleaned}


def merge_data(fresh: Mapping[str, Any], previous: Any) -> dict[str, Any]:
    """The file to publish: a failed read (``None``) keeps the last good value with its own time."""
    before = previous if isinstance(previous, Mapping) else {}
    merged = {"queue_read_at": fresh["queue_read_at"]}
    source = fresh if fresh.get("rows") is not None else before
    merged["read_at"], merged["rows"] = source.get("read_at"), source.get("rows")
    old_ids = before.get("record_ids") if isinstance(before.get("record_ids"), Mapping) else {}
    merged["record_ids"] = dict(fresh["record_ids"]) if fresh.get("record_ids") is not None else dict(old_ids)
    return merged


# --- Status -------------------------------------------------------------------------------------------------------------

def _parse_day(value: str) -> date | None:
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def day_text(value: str) -> str:
    day = _parse_day(value)
    return "" if day is None else f"{day.day} {day:%b %Y}"


def time_text(value: datetime | None) -> str:
    return "not available" if value is None else f"{value.day} {value:%b %H:%M} UTC"


def _next_status(f: CoFacts, today: date, days_before: int, ready_as_of: str) -> Status:
    def status(label: str, tone: str, reason: str, actor: str) -> Status:
        return Status(NEXT, label, tone, reason, actor)

    if f.stage not in WAITING_STAGES:
        return status("Check the stage in Salesforce", WARN, "This stage is not part of the usual onboarding steps.", TEAM)
    if f.approval == REJECTED:
        return status("Rejected in Salesforce", NEUTRAL, "It will not be onboarded unless it is approved.", APPROVER)
    if f.approval != APPROVED:
        return status("Waiting for Salesforce approval", NEUTRAL, "The onboarding starts only after the approval.", APPROVER)
    if not f.route:
        return status("Approved; needs manual onboarding", NEUTRAL, "The dashboard does not cover this product and type.", TEAM)
    if f.renewal:
        if f.check not in FOUND_CHECKS:
            return status("Not verified: tenant check unavailable" if f.check not in MATCH_CHECKS | {"tenant_missing"}
                          else "Needs attention: tenant to renew not confirmed", WARN,
                          "The team confirms the tenant before renewing.", TEAM)
        return (status("Was ready at " + ready_as_of, NEUTRAL, "The Salesforce data is old; the state may have changed.", TEAM)
                if ready_as_of else status("Ready to renew", OK, "Approved, and the tenant was found.", TEAM))
    if f.check in MATCH_CHECKS:
        return status("Needs attention: possible existing tenant", WARN,
                      "The team checks whether the customer already has a tenant.", TEAM)
    start = _parse_day(f.start)
    opens = start - timedelta(days=days_before) if start is not None else None
    if opens is not None and today < opens:
        return status("Approved; onboarding opens " + day_text(opens.isoformat()), NEUTRAL,
                      f"Onboarding opens {days_before} days before the start date.", NOBODY)
    if f.record == RECORD_UNAVAILABLE:
        return status("Not verified: dashboard records unavailable", WARN, "It is not known whether it was already started.", TEAM)
    if f.check == CHECKING:
        return status("Not verified: tenant check still running", WARN, "Reload the page in a minute.", TEAM)
    if f.check not in CLEAR_CHECKS:
        return status("Not verified: tenant check unavailable", WARN, "The team checks for an existing tenant first.", TEAM)
    if start is None:
        return status("Approved; start date not available", WARN, "The subscription start date could not be read.", TEAM)
    if ready_as_of:
        return status("Was ready at " + ready_as_of, NEUTRAL, "The Salesforce data is old; the state may have changed.", TEAM)
    return status("Ready to onboard", OK, "Approved, and no existing tenant was found."
                  + (" An earlier attempt stopped before creation." if f.record == RECORD_STOPPED else ""), TEAM)


def _progress_status(f: CoFacts) -> Status:
    def status(label: str, tone: str, reason: str) -> Status:
        return Status(PROGRESS, label, tone, reason, TEAM)

    behind = "" if f.stage in TENANT_STAGES else "The Salesforce stage does not show it yet."
    hint = STAGE_HINTS.get(f.stage, "") if not behind else behind
    if f.record == RECORD_UNCONFIRMED:
        return status("Needs attention: creation not confirmed", WARN, "The team checks the tenant before anything else.")
    if f.record == RECORD_VERIFIED:
        return status("Tenant created and read back", OK, hint)
    if f.renewed:
        return status("Licence already renewed", OK, hint)
    if f.check in FOUND_CHECKS:
        return status("Tenant found in production", OK, hint)
    if f.check == "uuid_not_in_clone":
        return status("Tenant recorded in Salesforce, not in the production copy yet", WARN,
                      "The production copy may be older than the tenant.")
    if f.check in MATCH_CHECKS:
        return status("Needs attention: tenant not confirmed", WARN, "A possible tenant exists but is not confirmed as this one.")
    if f.check in CLEAR_CHECKS | {"tenant_missing"}:
        return status("Not verified: no tenant in the production copy", WARN,
                      "The production copy may be older than the tenant.")
    return status("Not verified: tenant check unavailable", WARN, hint)


def classify(f: CoFacts, today: date, days_before: int, ready_as_of: str = "") -> Status:
    """Exactly one list per CO. ``ready_as_of`` is the time of old Salesforce data ("" = fresh): old data is never "Ready"."""
    if f.stage == COMPLETED_STAGE:
        return Status(DONE, "Onboarding completed", OK, STAGE_HINTS[COMPLETED_STAGE], "")
    exists = (f.record in (RECORD_VERIFIED, RECORD_UNCONFIRMED) or f.renewed or f.check == "uuid_not_in_clone"
              or (f.check == "onboarded" and not f.renewal))
    if f.stage in TENANT_STAGES or exists:
        return _progress_status(f)
    return _next_status(f, today, days_before, ready_as_of)


def tenant_check(f: CoFacts) -> tuple[str, str]:
    """(tone, text) of the tenant check of a done CO."""
    if f.check in FOUND_CHECKS:
        return OK, "Found in production"
    if f.check == "uuid_not_in_clone":
        return WARN, "Not in the production copy yet"
    return NEUTRAL, "Not verified"


def record_text(f: CoFacts) -> tuple[str, str]:
    if f.renewal and f.record == RECORD_NONE:  # renewals are logged elsewhere: "no record" would be misleading
        return NEUTRAL, "Not tracked for renewals"
    return RECORD_TEXT.get(f.record, RECORD_TEXT[RECORD_UNAVAILABLE])


# --- HTML ---------------------------------------------------------------------------------------------------------------

def _chip(tone: str, text: str) -> str:
    return "<span class='chip " + tone + "'>" + escape(text) + "</span>"


def salesforce_link(f: CoFacts, text: str = "Salesforce") -> str:
    if not valid_record_id(f.record_id):
        return ""
    return ("<a href='" + SALESFORCE_ORIGIN + "/" + f.record_id + "' target='_blank' rel='noopener noreferrer' aria-label='Open "
            + escape(f.co, quote=True) + " in Salesforce (new tab)'>" + escape(text) + " &#8599;</a>")


def _co_cell(f: CoFacts) -> str:
    link = salesforce_link(f)
    return ("<td class='stick'><a class='co' href='/co/" + escape(f.co, quote=True) + "'>" + escape(f.co) + "</a>"
            + ("<span class='sub'>" + link + "</span>" if link else "") + "</td>")


def product_text(f: CoFacts) -> str:
    return _PRODUCT.get(f.product, f.product) or "Product not available"


def type_text(f: CoFacts) -> str:
    return _TYPE.get(f.kind, f.kind) or "Type not available"


def _text_cell(value: str) -> str:
    return "<td>" + (escape(value) if value else "<span class='muted'>—</span>") + "</td>"


def _product_cell(f: CoFacts) -> str:
    return "<td>" + escape(product_text(f)) + "<span class='sub'>" + escape(type_text(f)) + "</span></td>"


def _status_cell(status: Status) -> str:
    return "<td class='status'>" + _chip(status.tone, status.label) + ("<span class='sub'>" + escape(status.reason) + "</span>"
                                                       if status.reason else "") + "</td>"


def _stage_cell(f: CoFacts) -> str:
    hint = STAGE_HINTS.get(f.stage, "")
    return "<td>" + (escape(f.stage) if f.stage else "<span class='muted'>—</span>") + (
        "<span class='sub'>" + escape(hint) + "</span>" if hint else "") + "</td>"


def _section(key: str, title: str, count: str, headers: Iterable[str], rows: list[str], empty: str, note: str = "",
             pinned: bool = True) -> str:
    body = ("<div class='tbl-wrap'><table class='dense'><thead><tr>" + "".join(
        "<th scope='col'" + (" class='stick'" if index == 0 and pinned else "") + ">" + escape(label) + "</th>"
        for index, label in enumerate(headers)) + "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>"
        if rows else "<p class='note'>" + escape(empty) + "</p>")
    return ("<section class='card' aria-labelledby='list-" + key + "'><h2 id='list-" + key + "'>" + escape(title) + " ("
            + escape(count) + ")</h2>" + note + body + "</section>")


def matches(f: CoFacts, query: str) -> bool:
    """The search covers only what the lists show: the CO number and the account name."""
    needle = query.casefold()
    return not needle or needle in f.co.casefold() or needle in f.account.casefold()


def clean_query(value: Any) -> str:
    return " ".join(value.split())[:SEARCH_MAX] if isinstance(value, str) else ""


def freshness(sources: Sources) -> str:
    text = ("Salesforce " + time_text(sources.salesforce_at) + " &middot; Tenant check data " + time_text(sources.tenants_at)
            + " &middot; Last new dashboard record " + time_text(sources.records_at))
    if sources.stale:
        text = ("<strong>The Salesforce data " + ("is older than " + f"{sources.stale_hours:g}" + " hours"
                if sources.salesforce_at else "time is not available") + ": it may be out of date.</strong><br>" + text)
    return "<div class='snapbanner" + (" stale" if sources.stale else "") + "' role='status'>" + text + "</div>"


def render_overview(facts: Iterable[CoFacts], sources: Sources, *, days_before: int, query: str = "",
                    done_days: int = DONE_DAYS) -> str:
    """The one viewer page: three lists, a search and the data times."""
    query = clean_query(query)
    done_days = done_days if done_days in (DONE_DAYS, DONE_DAYS_ALL) else DONE_DAYS
    today = sources.now.date()
    as_of = time_text(sources.salesforce_at) if sources.stale else ""
    lists: dict[str, list[tuple[CoFacts, Status]]] = {NEXT: [], PROGRESS: [], DONE: []}
    since = today - timedelta(days=done_days)
    for f in facts:
        status = classify(f, today, days_before, as_of)
        completed = _parse_day(f.completed_at)
        if status.bucket == DONE and completed is not None and completed < since:
            continue
        if matches(f, query):
            lists[status.bucket].append((f, status))
    lists[NEXT].sort(key=lambda pair: (pair[0].start or "9999", pair[0].co))
    lists[PROGRESS].sort(key=lambda pair: (pair[1].tone != WARN, pair[0].start or "9999", pair[0].co))
    lists[DONE].sort(key=lambda pair: pair[0].co)
    lists[DONE].sort(key=lambda pair: pair[0].completed_at, reverse=True)  # no date last

    failed = "This list could not be loaded. It is not empty: the data is missing."
    nothing = "Nothing matches the search." if query else "Nothing here right now."

    next_rows = ["<tr>" + _co_cell(f) + _text_cell(f.account) + _product_cell(f) + _text_cell(day_text(f.start))
                 + _text_cell(f.approval) + _status_cell(status) + _text_cell(status.actor) + "</tr>"
                 for f, status in lists[NEXT]]
    progress_rows = ["<tr>" + _co_cell(f) + _text_cell(f.account) + _product_cell(f) + _stage_cell(f) + _status_cell(status)
                     + _text_cell(day_text(f.start)) + "</tr>" for f, status in lists[PROGRESS]]
    done_rows = ["<tr>" + _co_cell(f) + _text_cell(f.account) + _product_cell(f) + _text_cell(day_text(f.completed_at))
                 + "<td>" + _chip(*record_text(f)) + "</td><td>" + _chip(*tenant_check(f)) + "</td></tr>"
                 for f, _status in lists[DONE]]

    def count(key: str, loaded: bool) -> str:
        return str(len(lists[key])) if loaded else "—"

    carried = "&amp;q=" + _query_value(query) if query else ""
    other = (f"<a href='/?done={DONE_DAYS_ALL}{carried}'>Show the last {DONE_DAYS_ALL} days</a>" if done_days == DONE_DAYS
             else f"<a href='/?done={DONE_DAYS}{carried}'>Show the last {DONE_DAYS} days</a>")
    done_note = "<p class='note'>Closed in Salesforce. " + other + "</p>"
    if sources.completed_ok and sources.completed_stale:
        done_note += "<p class='note'><strong>This list was last read " + escape(time_text(sources.completed_at)) + ".</strong></p>"
    search = ("<form method='get' action='/' role='search' class='start-row'><label for='viewer-q'>Search CO or account</label>"
              "<input id='viewer-q' type='text' name='q' maxlength='" + str(SEARCH_MAX) + "' autocomplete='off' value='"
              + escape(query, quote=True) + "'><button type='submit' class='sm'>Search</button>"
              + ("<a href='/'>Clear</a>" if query else "") + "</form>")
    return (freshness(sources) + "<div class='page-head'><h1>Onboarding overview</h1></div>" + search
            + _section(NEXT, "Next to onboard", count(NEXT, sources.queue_ok),
                       ("CO", "Account", "Product / type", "Start date", "Salesforce approval", "Status", "Who acts next"),
                       next_rows, nothing if sources.queue_ok else failed)
            + _section(PROGRESS, "In progress", count(PROGRESS, sources.queue_ok),
                       ("CO", "Account", "Product / type", "Salesforce stage", "Status", "Start date"),
                       progress_rows, nothing if sources.queue_ok else failed)
            + _section(DONE, f"Done, last {done_days} days", count(DONE, sources.completed_ok),
                       ("CO", "Account", "Product / type", "Completed", "Dashboard record", "Tenant check"),
                       done_rows if sources.completed_ok else [], nothing if sources.completed_ok else failed, done_note)
            + "<p class='note'>View only. Questions: ask the Surface onboarding team.</p>")


def _query_value(value: str) -> str:
    """Percent-encoded for a link (this module may not import urllib: offline boundary)."""
    return "".join(chr(byte) if chr(byte).isascii() and chr(byte).isalnum() else f"%{byte:02X}" for byte in value.encode("utf-8"))


def _tracker(stage: str) -> str:
    if stage not in STAGES:
        return "<p class='note'>The Salesforce stage is " + (escape(stage) if stage else "not available") + ".</p>"
    at = STAGES.index(stage)
    completed = stage == COMPLETED_STAGE
    items = ""
    for index, name in enumerate(STAGES):
        state = "done" if index < at or completed else "current" if index == at else "todo"
        words = {"done": "done", "current": "current stage", "todo": "not reached"}[state]
        items += ("<li class='st " + state + "'" + (" aria-current='step'" if index == at else "") + "><span class='dot' "
                  "aria-hidden='true'>" + ("&#10003;" if state == "done" else str(index + 1)) + "</span><span class='lbl'>"
                  + escape(name) + "</span><span class='sr'>" + words + "</span></li>")
    return ("<div class='tracker'><ol class='stages'>" + items + "</ol><p class='tracker-note'>"
            + escape(STAGE_HINTS[stage]) + "</p></div>")


def render_co(f: CoFacts, sources: Sources, *, days_before: int) -> str:
    """The small page of one CO: Salesforce stages and the dated checks."""
    status = classify(f, sources.now.date(), days_before, time_text(sources.salesforce_at) if sources.stale else "")
    done = status.bucket == DONE
    rows = [("Status", _chip(status.tone, status.label) + " " + escape(status.reason))]
    if status.actor:
        rows.append(("Who acts next", escape(status.actor)))
    rows += [("Product / type", escape(product_text(f) + ", " + type_text(f)))]
    if f.approval or not done:
        rows.append(("Salesforce approval", escape(f.approval or "not available")))
    if f.start or not done:
        rows.append(("Start date", escape(day_text(f.start) or "not available")))
    if done:
        rows.append(("Completed", escape(day_text(f.completed_at) or "date not available")))
    recorded = parse_stamp(f.record_at)
    rows.append(("Dashboard record", _chip(*record_text(f)) + (" " + escape(time_text(recorded))
                                                              if recorded and f.record != RECORD_NONE else "")))
    if f.record == RECORD_VERIFIED:
        rows.append(("Surface Account ID" if f.product == "Surface" else "Account UUID",  # Surface-only has no Account UUID
                     "Written to Salesforce and re-read" if f.uuid_written
                     else "No confirmed write in the dashboard records"))
        rows.append(("Stage change", "Moved to " + escape(f.stage_read_back) + " and re-read" if f.stage_read_back
                     else "No confirmed stage change in the dashboard records"))
    if done:
        rows.append(("Tenant check", _chip(*tenant_check(f)) + " data from " + escape(time_text(sources.tenants_at))))
    else:
        rows.append(("Tenant check data", escape(time_text(sources.tenants_at))))
    link = " &middot; ".join(part for part in (
        salesforce_link(f, "Open in Salesforce"),
        "<a href='" + APPROVALS_PATH + "?q=" + escape(f.co, quote=True) + "'>Approvals of this CO</a>",
        "<a href='" + TENANTS_PATH + "?q=" + _query_value(clean_query(f.account)) + "'>Search this customer in Tenants</a>"
        if len(clean_query(f.account)) >= TENANT_SEARCH_MIN else "") if part)
    return (freshness(sources) + "<p><a href='/'>&#8592; Overview</a></p><div class='page-head'><h1>" + escape(f.co) + " "
            + escape(f.account) + "</h1></div>" + _tracker(f.stage) + "<section class='card'><dl>"
            + "".join("<dt>" + escape(label) + "</dt><dd>" + value + "</dd>" for label, value in rows) + "</dl>"
            + ("<p>" + link + "</p>" if link else "") + "</section>")


def _search_form(path: str, label: str, query: str) -> str:
    return ("<form method='get' action='" + path + "' role='search' class='start-row'><label for='viewer-q'>" + escape(label)
            + "</label><input id='viewer-q' type='text' name='q' maxlength='" + str(SEARCH_MAX) + "' autocomplete='off' value='"
            + escape(query, quote=True) + "'><button type='submit' class='sm'>Search</button>"
            + ("<a href='" + path + "'>Clear</a>" if query else "") + "</form>")


def tenant_matches(tenant: TenantFacts, query: str) -> bool:
    needle = query.casefold()
    return (needle in tenant.name.casefold() or needle in tenant.domain.casefold() or needle == tenant.tenant_id.casefold()
            or any(needle in domain.casefold() for domain in tenant.alternates))


def _scan_text(value: str) -> str:
    """'2026-12-28T14:05:00Z' as '28 Dec 2026 14:05 UTC'; a bare date stays a date; "" when it is neither."""
    at = parse_stamp(value)
    return day_text(value[:10]) + (f" {at:%H:%M} UTC" if at else "")


def _tenant_details(t: TenantFacts) -> str:
    """The native <details> of one row: the same facts, in the same order, as the operator's Tenants page."""
    shown = ", ".join(t.alternates[:ALTERNATES_MAX]) + (
        f" and {len(t.alternates) - ALTERNATES_MAX} more" if len(t.alternates) > ALTERNATES_MAX else "")
    facts = [("Tenant ID", ("<code>" + escape(t.tenant_id) + "</code>" if t.tenant_id else "—")
              + ("" if t.has_uuid else " <span class='tm-warn'>no UUID</span>")),
             ("Quota", "<abbr title='Assets / domains / subdomains in the licence'>" + escape(t.quota or "—") + "</abbr>"),
             ("Alternate domains", escape(shown or "—")),
             ("Scan interval", escape(t.interval or "—")),
             ("SpyCloud", {True: "ON", False: "<span class='tm-warn'>OFF</span>"}.get(t.spycloud, "—")),
             ("Account", escape(t.state or "—")),
             ("Licence start", escape(day_text(t.start) or "—")),
             ("Last scan", escape(_scan_text(t.scan_at) or "Never")),
             ("Last scan duration", escape(t.scan_duration or "—"))]
    if t.live_status:
        facts.append(("BackOffice check", escape(t.live_status.title() + (", " + _scan_text(t.live_at) if _scan_text(t.live_at) else ""))))
    return ("<details class='tm-more'><summary>Details</summary><dl>"
            + "".join("<dt>" + name + "</dt><dd>" + value + "</dd>" for name, value in facts) + "</dl></details>")


def render_tenants(tenants: Iterable[TenantFacts], regions: Iterable[RegionFacts], *, query: str = "") -> str:
    """The production tenant search. Nothing is listed before a search, and at most ``TENANT_ROWS_MAX`` rows after one."""
    query, regions = clean_query(query), list(regions)
    parts = [escape(r.name) + (" not available" if not r.loaded else f" {r.tenants:,} tenants, data from "
                               + escape(time_text(r.data_at)) + (" (old)" if r.stale else "")) for r in regions]
    missing = [r.name for r in regions if not r.loaded]
    warn = bool(missing) or any(r.stale for r in regions)
    banner = ("<div class='snapbanner" + (" stale" if warn else "") + "' role='status'>"
              + ("<strong>" + escape(" and ".join(missing)) + " tenants could not be loaded: a tenant can exist there and not show "
                 "here.</strong><br>" if missing else "") + " &middot; ".join(parts) + "</div>")
    if len(query) < TENANT_SEARCH_MIN:
        result = ("<section class='card'><p>Search a customer to see whether a production tenant exists. Type at least "
                  + str(TENANT_SEARCH_MIN) + " characters of the tenant name or a domain, or paste the "
                  "whole tenant ID.</p></section>")
    elif len(missing) == len(regions):
        result = "<section class='card'><p>The tenant list could not be loaded. It is not empty: the data is missing.</p></section>"
    else:
        found = sorted((t for t in tenants if tenant_matches(t, query)), key=lambda t: (t.name.casefold(), t.region))
        yes_no = {True: (OK, "Present"), False: (WARN, "Missing"), None: (NEUTRAL, "Not available")}
        rows = ["<tr><td class='tm-tenant'>" + escape(t.name) + _tenant_details(t) + "</td>" + _text_cell(t.region)
                + _text_cell(t.domain)
                + "<td>" + escape(t.licence or "Not available") + "<span class='sub'>" + escape(day_text(t.start) or "?") + " to "
                + escape(day_text(t.end) or "?") + "</span></td>"
                + "<td>" + escape(_scan_text(t.scan_at) or "Never") + ("<span class='sub'>" + escape(t.scan_status.title()) + "</span>"
                                                                    if t.scan_status else "") + "</td>"
                + "<td>" + _chip(*yes_no[t.primary_user]) + "</td>" + _text_cell(t.state) + "</tr>"
                for t in found[:TENANT_ROWS_MAX]]
        note = ("<p class='note'><strong>Only the first " + str(TENANT_ROWS_MAX) + " are shown.</strong> Type more of the name.</p>"
                if len(found) > TENANT_ROWS_MAX else "")
        result = _section("tenants", "Tenants found", f"{len(found):,}",
                          ("Tenant", "Region", "Main domain", "Licence", "Last scan", "Primary user", "Account"),
                          rows, "No tenant matches in the regions that were loaded.", note, pinned=False)
    return (banner + "<div class='page-head'><h1>Tenants</h1></div>" + _search_form(TENANTS_PATH, "Search tenant, domain or ID", query)
            + result + "<p class='note'>View only. A copy of the production tenant list, not a live read: a new tenant can take a "
              "few hours to show.</p>")


def render_approvals(approvals: Iterable[ApprovalFacts], *, state: str, query: str = "") -> str:
    """The dashboard's create approvals. ``state`` is ``production_views.list_approvals``'s: "ok", "unavailable", "unreadable"."""
    query = clean_query(query)
    needle = query.casefold()
    kept = [a for a in approvals if not needle or any(needle in value.casefold() for value in (
        a.co, a.customer, a.route, a.issued_by, APPROVAL_STATES.get(a.state, (NEUTRAL, a.state))[1]))]
    rows = ["<tr><td class='stick'>" + ("<a class='co' href='/co/" + escape(a.co, quote=True) + "'>" + escape(a.co) + "</a>"
                                        if a.listed else "<span class='co'>" + escape(a.co) + "</span>") + "</td>"
            + _text_cell(a.customer) + _text_cell(a.route) + _text_cell(a.issued_by)
            + _text_cell(time_text(parse_stamp(a.issued_at)) if parse_stamp(a.issued_at) else "")
            + _text_cell(time_text(parse_stamp(a.expires_at)) if parse_stamp(a.expires_at) else "")
            + "<td>" + _chip(*APPROVAL_STATES.get(a.state, (NEUTRAL, "Not available"))) + "</td></tr>" for a in kept]
    loaded = state == "ok"
    return ("<div class='page-head'><h1>Approvals</h1></div>" + _search_form(APPROVALS_PATH, "Search CO, customer or approver", query)
            + _section("approvals", "Create approvals", str(len(kept)) if loaded else "—",
                       ("CO", "Customer", "Route", "Approved by", "Approved", "Expires", "Status"), rows if loaded else [],
                       ("Nothing matches the search." if query else "No approvals recorded.") if loaded
                       else "This list could not be loaded. It is not empty: the data is missing.",
                       "<p class='note'>The dashboard's own approval before a tenant is created: valid 7 days, one use. The approval "
                       "in Salesforce is on the Onboarding page.</p>")
            + "<p class='note'>View only: approvals cannot be given or changed here.</p>")


def render_message(title: str, text: str) -> str:
    return ("<div class='page-head'><h1>" + escape(title) + "</h1></div><section class='card'><p>" + escape(text)
            + "</p><p><a href='/'>Back to the overview</a></p></section>")
