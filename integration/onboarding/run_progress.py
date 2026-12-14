"""Operator-facing progress of one attended onboarding run (read-only, honest).

The runner records a few milestone events as it goes (``RunLog.event`` -> a small local progress file). This module
maps those events to an ordered list of human steps and one overall percentage. It never simulates progress:
a step is done only when its own event, or a later step's event, was really recorded. Unknown events are ignored.
Until a final result exists the percentage never exceeds 95; a recorded success is 100 and a recorded failure
marks the step that was running as failed. Only step labels, the percentage and the result code leave this module
(no payloads, names, domains or event details).
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

MAX_RUNNING_PERCENT = 95
START_PERCENT = 5
RENEWAL_ROUTES = frozenset({"renewal_run", "case_4_renew_surface_new_ce", "case_5_renew_ce_new_surface",
                              "case_6_renew_both"})

# (label, ((event step, accepted outcomes or None for any), ...)) in the order the runner emits them.
_CREATE_STEPS: tuple[tuple[str, tuple[tuple[str, frozenset[str] | None], ...]], ...] = (
    ("Reading the CO from Salesforce", (("source_read", frozenset({"ok"})), ("license_dates", None))),
    ("Checking production for duplicates", (("production_gate", None),)),
    ("Checking the Dev tenant inventory", (("inventory_precheck", None),)),
    ("Connecting to Leonardo Dev", (("browser_attach", frozenset({"ok"})),)),
    ("Checking Leonardo Dev for duplicates", (("duplicate_check", None),)),
    ("Opening the Add Account form", (("add_account_open", None),)),
    ("Filling and validating the form", (("confirm_enable", frozenset({"enabled"})),)),
    ("Creating the tenant (Confirm)", (("confirm_click", None),)),
    ("Checking the tenant exists", (("form_close_wait", None), ("post_create_search", None))),
    ("Reading the tenant back", (("readback", None),)),
)
_RENEWAL_STEPS: tuple[tuple[str, tuple[tuple[str, frozenset[str] | None], ...]], ...] = (
    ("Reading the renewal CO from Salesforce", (("source", frozenset({"ok"})),)),
    ("Preparing the Dev mirror tenant", (("mirror", None),)),
    ("Planning the renewal (dry run)", (("renewal_dry_run", None),)),
    ("Applying the renewal in Leonardo Dev", (("renewal_apply", None),)),
)

# The production DRY RUN of a Case 3 CO (owner decision 2026-10-20). Each step is done only when its own milestone was really
# recorded by the runner (tools/attended_ce_only_playwright.py ``_pdr_note``); the sign-in step is the one that waits for the human.
PRODUCTION_DRY_RUN_ROUTE = "production_dry_run_case3"
_PRODUCTION_DRY_RUN_STEPS: tuple[tuple[str, tuple[tuple[str, frozenset[str] | None], ...]], ...] = (
    ("Reading the CO from Salesforce and building the Case 3 values", (("pdr_source", None),)),
    ("Checking the approval, the clone and every gate", (("pdr_gate", None),)),
    ("Signing in to BackOffice production (SSO and MFA in the app.pentera.io window)", (("pdr_signed_in", None),)),
    ("Checking production for duplicates (tenant name and both domains)", (("pdr_duplicates", None),)),
    ("Filling and reading back the Add Account form (nothing is submitted)", (("pdr_form", None),)),
    ("Recording the result", (("pdr_recorded", None),)),
)

# The checks of a LIVE production create before its one Confirm (owner request 2026-11-03, CO-0814: the bar showed only
# "Signing in ... checking duplicates and the form" while they ran). Outcome "ok_<n>" (n = searches: the tenant name and
# each domain) or the refusal code; never a name or domain value.
# Owner request 2026-12-14 (CO-0895): one duplicate check per run, right before the form opens ("pcr_dup_early" is no longer
# written; it stays an accepted milestone so older runs' notes still load).
PRODUCTION_CREATE_CHECKS: tuple[tuple[str, str], ...] = (
    ("pcr_signed_in", "Signed in to BackOffice production"),
    ("pcr_dup_preform", "Duplicate check in production, right before the Add Account form opens: tenant name and every domain"),
    ("pcr_form", "Add Account form filled and every value read back"),
)
LEGACY_CREATE_CHECK_STEPS: tuple[str, ...] = ("pcr_dup_early",)

# The Case 3 primary-user run (owner request 2026-11-11): fixed step words; outcomes are fixed result/state words only
# (never a name or an email). Mapped to the card's steps by ``primary_user_progress``.
PRIMARY_USER_MILESTONES: tuple[str, ...] = ("pu_start", "pu_signed_in", "pu_tenant_found", "pu_control_taken", "pu_users_read",
                                            "pu_add_sent", "pu_add_verified", "pu_control_released", "pu_result")

# Owner request 2026-11-13 (CO-0843): the operator Edit Account (button run and the edit after a create).
OPERATOR_EDIT_MILESTONES: tuple[str, ...] = ("op_start", "op_signed_in", "op_tenant_found", "op_form_open", "op_operator",
                                             "op_scan", "op_saved", "op_verified", "op_result")

MILESTONE_STEPS = frozenset([*(step for table in (_CREATE_STEPS, _RENEWAL_STEPS, _PRODUCTION_DRY_RUN_STEPS)
                               for _label, matchers in table for step, _outcomes in matchers),
                             *(step for step, _label in PRODUCTION_CREATE_CHECKS), *LEGACY_CREATE_CHECK_STEPS,
                             *PRIMARY_USER_MILESTONES,
                             *OPERATOR_EDIT_MILESTONES])

PENDING, ACTIVE, DONE, FAILED = "pending", "active", "done", "failed"


@dataclass(frozen=True)
class ProgressStep:
    label: str
    state: str


@dataclass(frozen=True)
class RunProgress:
    steps: tuple[ProgressStep, ...]
    percent: int
    current: str  # label of the active (or failed) step, "Starting…" before the first event, "Done" when finished
    status: str  # running | done | failed


def _steps_for(route: str | None):
    if route == PRODUCTION_DRY_RUN_ROUTE:
        return _PRODUCTION_DRY_RUN_STEPS
    return _RENEWAL_STEPS if route in RENEWAL_ROUTES else _CREATE_STEPS


def _seen(events: Iterable[Any]) -> list[tuple[str, str]]:
    seen: list[tuple[str, str]] = []
    for event in events if isinstance(events, (list, tuple)) else ():
        if isinstance(event, dict) and isinstance(event.get("step"), str):
            outcome = event.get("outcome")
            seen.append((event["step"], outcome if isinstance(outcome, str) else ""))
    return seen


def build_progress(route: str | None, events: Any, result: str | None = None, success: bool = False) -> RunProgress:
    """Map one run's events (and its final ``result`` once recorded) to steps and a percentage."""
    table = _steps_for(route)
    seen = _seen(events)
    reached = [any(step == name and (outcomes is None or outcome in outcomes)
                   for step, outcome in seen for name, outcomes in matchers)
               for _label, matchers in table]
    # A step is done when it, or any later step, was recorded (a step the route skips never blocks the bar).
    last = max((index for index, hit in enumerate(reached) if hit), default=-1)
    total = len(table)
    done = last + 1
    if result:
        if success:
            return RunProgress(tuple(ProgressStep(label, DONE) for label, _m in table), 100, "Done", "done")
        failed_at = min(done, total - 1)
        steps = tuple(ProgressStep(label, DONE if i < done else FAILED if i == failed_at else PENDING)
                      for i, (label, _m) in enumerate(table))
        percent = min(MAX_RUNNING_PERCENT, START_PERCENT + (100 - START_PERCENT) * done // total)
        return RunProgress(steps, percent, table[failed_at][0], "failed")
    steps = tuple(ProgressStep(label, DONE if i < done else ACTIVE if i == done else PENDING)
                  for i, (label, _m) in enumerate(table))
    percent = min(MAX_RUNNING_PERCENT, START_PERCENT + (MAX_RUNNING_PERCENT - START_PERCENT) * done // total)
    current = table[done][0] if done < total else table[-1][0]
    return RunProgress(steps, percent, current if seen and last >= 0 else "Starting…", "running")


def production_create_checks(events: Any, *, running: bool) -> list[tuple[str, str]]:
    """``[(label, done|active|pending|failed)]`` of the live create's checks from its recorded milestones only (the newest
    outcome per step). A duplicate check shows how many searches it made; the first unrecorded check is active while the
    run is running and nothing failed."""
    found = dict(_seen(events))
    rows: list[tuple[str, str]] = []
    blocked = False
    for step, label in PRODUCTION_CREATE_CHECKS:
        outcome = found.get(step)
        if outcome is None:
            state = ACTIVE if running and not blocked and all(s != PENDING and s != ACTIVE for _l, s in rows) else PENDING
            blocked = True
        elif outcome == "ok" or outcome.startswith("ok_"):
            count = outcome[3:]
            if count.isdigit() and step != "pcr_signed_in":
                label += ": " + count + " searches, no match"
            state = DONE
        else:
            label, state, blocked = label + ": stopped (" + outcome + ")", FAILED, True
        rows.append((label, state))
    return rows


# --- the small local progress file (milestone events only; no details) -----------------------------------------

MAX_REFERENCES = 20
MAX_EVENTS_PER_REFERENCE = 60


def _load(path: Path) -> dict[str, list[dict[str, str]]]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    runs = data.get("runs") if isinstance(data, dict) else None
    return runs if isinstance(runs, dict) else {}


def record_milestone(path: Path, reference: str, entry: dict[str, str]) -> None:
    """Best effort: append one milestone (``t``, ``step``, ``outcome`` only) for ``reference``; never raises."""
    try:
        if entry.get("step") not in MILESTONE_STEPS:
            return
        runs = _load(path)
        events = runs.get(reference, [])
        events.append({key: str(entry.get(key, ""))[:64] for key in ("t", "step", "outcome")})
        runs[reference] = events[-MAX_EVENTS_PER_REFERENCE:]
        runs = dict(list(runs.items())[-MAX_REFERENCES:])
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, temp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump({"note": "Milestone steps of attended runs for the dashboard progress bar. No values.",
                       "runs": runs}, stream)
        os.replace(temp, path)
    except Exception:
        pass


def read_milestones(path: Path, reference: str, since: str = "") -> list[dict[str, str]]:
    """The recorded milestones of ``reference`` at or after ``since`` (an ISO timestamp); [] when unreadable."""
    events = _load(path).get(reference, [])
    if not isinstance(events, list):
        return []
    return [event for event in events if isinstance(event, dict) and str(event.get("t", "")) >= since]
