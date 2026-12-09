"""Dashboard background job: keep the production clone (Redash saved query 253) fresh without a manual command.

Owner request 2026-10-20: "Clone stale" kept coming back because the hourly Windows task failed whenever Redash was not
reachable (VPN off) and nothing retried afterwards. This job runs inside the desktop dashboard process:

* once at start (every restart collects; a start inside the reload window below collects right after it), then
* whenever the stored clone is older than ``REFRESH_AFTER`` (45 min) or unusable,
* after a failed attempt it waits ``RETRY_AFTER`` (5 min) before the next one, so reconnecting the VPN is picked up;
* catch-up (owner go 2026-11-05, twice a day from 2026-12-10): the Surface production clones (EU and US) load twice a day,
  at 03:00 and 15:00 Israel time (``LOAD_TIMES``, Asia/Jerusalem, so daylight saving is followed: 01:00 / 13:00 UTC in
  winter, 00:00 / 12:00 UTC in summer). From ``CATCHUP_FROM`` (15 min) after each load until the stored clone holds that
  load's data, it collects every ``CATCHUP_EVERY`` (15 min) instead of 45, so new tenants appear within about 15 min of
  Redash having them. The collector still re-runs Redash only when its cached result is older than 60 min; the extra
  passes are GETs of the latest result.
* reload window (Ishay Cohen 2026-12-09): each clone is unavailable for about 5 min between 15:00 and 15:15 Israel time
  (``QUIET_FROM`` - ``QUIET_UNTIL``). No collect is tried inside it, and an attempt that fails inside it is recorded as
  ``window`` (expected), not ``failed``. After the 15:00 load the EU data is as of 14:00 and the US data as of 12:00
  Israel time (``EXPECTED_AS_OF``; after the 03:00 load the EU data was seen as of about 02:00, the US one is not known).

If the Israel time zone cannot be loaded, there is no catch-up and no window skip: only the 45-min rule (a collect in
the window then fails and backs off). None of this changes a gate: the 6 h query age and the 36 h data age stay as they are.

It calls the same read-only collector as ``tools/redash_inventory_collector.py --collect --query-id 253`` (the approved
use of one saved query; no browser, no MFA, no Claude, never ``accept_shrink``). It does not touch the production lock
constants, never runs on the VM, and keeps only a fixed reason code: no exception text, key, row or payload is stored,
logged or printed. It cannot clear a stale clone whose newest cloned change is older than 36 h (``data_stale``): that is
the cloned database itself, which a Redash re-run does not change.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone, tzinfo
import re
from threading import Event, Lock
from typing import Any, Callable

QUERY_ID = 253
REFRESH_AFTER = timedelta(minutes=45)  # the collector itself only re-runs Redash when its cached result is older than 60 min
RETRY_AFTER = timedelta(minutes=5)
LOAD_TIMES = (time(3, 0), time(15, 0))  # Israel wall time of the two daily clone loads (from 2026-12-10)
CATCHUP_FROM = timedelta(minutes=15)  # after each load start: past the reload window, the load should be in Redash's copy
CATCHUP_EVERY = timedelta(minutes=15)
QUIET_FROM, QUIET_UNTIL = time(15, 0), time(15, 15)  # Israel time: the clone is briefly unavailable while it reloads
EXPECTED_AS_OF = {(time(15, 0), "EU"): time(14, 0), (time(15, 0), "US"): time(12, 0),  # Ishay Cohen 2026-12-09
                  (time(3, 0), "EU"): time(2, 0)}  # observed 2026-12-09 (newest change 00:02 UTC); US not known
LOOP_SECONDS = 60
ENV_SWITCH = "SURFACE_CLONE_AUTOREFRESH"  # "0" turns the job off
_REASON = re.compile(r"[a-z0-9_]{1,64}")
_FALLBACK_REASON = "redash_collector_unavailable"
_STILL_OLD = "redash_refresh_result_still_old"


def _load_israel() -> tzinfo | None:
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo("Asia/Jerusalem")
    except Exception:  # noqa: BLE001 - no zone data: no catch-up and no window skip (the 45-min rule still applies)
        return None


ISRAEL = _load_israel()

HINTS = {
    "redash_unreachable": "Redash cannot be reached from this PC: connect the Pentera VPN",
    "redash_key_unavailable": "the Redash key for query 253 is missing: run the collector with --store-key --query-id 253",
    "redash_results_stale": "Redash's own result is older than 36 h",
    "redash_refresh_not_permitted": "Redash did not allow a refresh",
    _STILL_OLD: "Redash returned a result that is still old",
}

class Refresher:
    """The attempt state of one region's clone (EU: the module functions below; US: ``US``, owner request 2026-11-09)."""

    def __init__(self) -> None:
        self.lock = Lock()
        self.state: dict[str, str] = {"state": "never", "at": "", "reason": ""}
        self.last_failure: datetime | None = None
        self.last_attempt: datetime | None = None

    def reset(self) -> None:
        self.last_failure = None
        self.last_attempt = None
        self.state.update({"state": "never", "at": "", "reason": ""})


EU = Refresher()
US = Refresher()
_state = EU.state  # the EU state dict (kept for readers of the former module global)


def reset() -> None:
    """Forget every attempt (tests, and a clean start); both regions."""
    EU.reset()
    US.reset()


def status() -> dict[str, str]:
    return dict(EU.state)


def enabled(environ: Any = None, vm: bool = False) -> bool:
    import os

    environ = os.environ if environ is None else environ
    return not vm and str(environ.get(ENV_SWITCH, "1")).strip() != "0"


def _safe_reason(value: object) -> str:
    return value if isinstance(value, str) and _REASON.fullmatch(value) else _FALLBACK_REASON


def _stamp(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- the twice-daily load schedule (pure; Israel time, so daylight saving is followed) ----------------------------------

def _israel_at(day: date, wall: time) -> datetime:
    """UTC instant of an Israel wall time (03:00, 15:00 and the as-of times are never in a DST gap or overlap)."""
    return datetime.combine(day, wall, tzinfo=ISRAEL).astimezone(timezone.utc)


def _loads_around(now: datetime) -> list[tuple[datetime, time]]:
    """(UTC start, Israel wall time) of every load from two days before to one day after ``now``, oldest first."""
    today = now.astimezone(ISRAEL).date()
    return sorted((_israel_at(today + timedelta(days=offset), wall), wall)
                  for offset in (-2, -1, 0, 1) for wall in LOAD_TIMES)


def last_load(now: datetime) -> datetime | None:
    """Start (UTC) of the newest clone load at or before ``now``; None without the Israel zone."""
    if ISRAEL is None:
        return None
    return [start for start, _ in _loads_around(now) if start <= now][-1]


def in_quiet_window(now: datetime) -> bool:
    """True from 15:00 to 15:15 Israel time, when the clone reloads and is briefly unavailable (False without the zone)."""
    if ISRAEL is None:
        return False
    return QUIET_FROM <= now.astimezone(ISRAEL).time() < QUIET_UNTIL


def waiting_for_load(now: datetime, data_age: int | None) -> bool:
    """True from 15 min after a load until the stored clone holds that load's data (pure).

    The previous load cannot hold a change newer than its own start, so a newest change after it means the latest load
    is in (whatever the region). It ends at the next load. An unknown data age is not a catch-up reason (the 45-min rule
    and the stale gates already cover it); without the Israel zone there is no catch-up."""
    if not isinstance(data_age, int) or isinstance(data_age, bool) or data_age < 0 or ISRAEL is None:
        return False
    starts = [start for start, _ in _loads_around(now) if start <= now]
    latest, previous = starts[-1], starts[-2]
    return now - latest >= CATCHUP_FROM and now - timedelta(seconds=data_age) <= previous


def waiting_for_daily_load(now: datetime, data_age: int | None) -> bool:
    """Former name (one load a day until 2026-12-10); same as ``waiting_for_load``."""
    return waiting_for_load(now, data_age)


def expected_data_as_of(now: datetime, region: str = "EU") -> datetime | None:
    """When the latest load's data is from (UTC): after 15:00, EU 14:00 and US 12:00 Israel time; after 03:00, EU 02:00.
    None when it is not known (the US morning load) or without the Israel zone."""
    if ISRAEL is None:
        return None
    start, wall = [item for item in _loads_around(now) if item[0] <= now][-1]
    as_of = EXPECTED_AS_OF.get((wall, region))
    return None if as_of is None else _israel_at(start.astimezone(ISRAEL).date(), as_of)


def _hhmm(moment: datetime, zone: tzinfo) -> str:
    return moment.astimezone(zone).strftime("%H:%M")


def catchup_note(now: datetime, region: str = "EU") -> str:
    """The strip's words while ``waiting_for_load`` (no trailing full stop), e.g. "The 15:00 Israel clone load (13:00 UTC)
    is not in this data yet; EU data is expected as of about 14:00 Israel (12:00 UTC)". Empty without the zone."""
    start = last_load(now)
    if start is None:
        return ""
    words = ("The " + _hhmm(start, ISRAEL) + " Israel " + ("US " if region == "US" else "") + "clone load ("
             + _hhmm(start, timezone.utc)
             + " UTC) is not in this data yet")
    as_of = expected_data_as_of(now, region)
    if as_of is not None:
        words += ("; " + region + " data is expected as of about " + _hhmm(as_of, ISRAEL) + " Israel ("
                  + _hhmm(as_of, timezone.utc) + " UTC)")
    return words


def window_note(now: datetime) -> str:
    """The strip's words inside the reload window (no trailing full stop); empty outside it."""
    if not in_quiet_window(now):
        return ""
    day = now.astimezone(ISRAEL).date()
    return ("Redash reloads the clone between 15:00 and 15:15 Israel time (" + _hhmm(_israel_at(day, QUIET_FROM), timezone.utc)
            + "-" + _hhmm(_israel_at(day, QUIET_UNTIL), timezone.utc) + " UTC today); it is unavailable for about 5 min of it")


# --- one pass ----------------------------------------------------------------------------------------------------------

def tick(now: datetime, *, age_seconds: Callable[[], int | None], collect_once: Callable[[], dict[str, Any]],
         force: bool = False, data_age_seconds: Callable[[], int | None] | None = None,
         refresher: Refresher | None = None, clock: Callable[[], datetime] | None = None) -> str:
    """One pass. Returns ``busy``, ``skipped_window``, ``skipped_backoff``, ``skipped_fresh``, ``refreshed``, ``failed``
    or ``window_failed`` (failed while the clone reloads: expected); never raises. ``refresher`` is the region's state
    (default EU); ``clock`` gives the time the attempt ended (default: ``now``)."""
    box = refresher or EU
    _state = box.state  # noqa: F841 - same name as before inside this function
    if not box.lock.acquire(blocking=False):
        return "busy"
    try:
        if in_quiet_window(now):
            return "skipped_window"  # even a forced pass: the clone is reloading
        if box.last_failure is not None and timedelta(0) <= now - box.last_failure < RETRY_AFTER:
            return "skipped_backoff"
        if not force:
            try:
                age = age_seconds()
            except Exception:  # noqa: BLE001 - an unreadable clone is a reason to collect
                age = None
            catchup = False
            if data_age_seconds is not None:
                try:
                    catchup = waiting_for_load(now, data_age_seconds())
                except Exception:  # noqa: BLE001 - no catch-up; the 45-min rule still applies
                    catchup = False
            due_catchup = catchup and (box.last_attempt is None or not timedelta(0) <= now - box.last_attempt < CATCHUP_EVERY)
            if isinstance(age, int) and not isinstance(age, bool) and 0 <= age <= REFRESH_AFTER.total_seconds() \
                    and not due_catchup:
                return "skipped_fresh"
            if catchup and not due_catchup:
                return "skipped_fresh"  # catch-up passes are at most every 15 min, whatever Redash's own result age
        box.last_attempt = now
        _state.update({"state": "running", "at": _stamp(now), "reason": ""})
        try:
            report = collect_once()
            if isinstance(report, dict) and report.get("result") in ("inventory_collected", "inventory_unchanged") \
                    and not report.get("refresh_failed"):
                reason = ""
            elif isinstance(report, dict) and report.get("refresh_failed"):
                reason = _safe_reason(report.get("refresh_reason") or _STILL_OLD)
            else:
                reason = _safe_reason(report.get("result") if isinstance(report, dict) else None)
        except Exception as error:  # noqa: BLE001 - only the fixed reason code of a collector error is kept
            reason = _safe_reason(getattr(error, "reason", None))
        if reason:
            box.last_failure = now
            try:
                ended = clock() if clock is not None else now
            except Exception:  # noqa: BLE001 - an unreadable clock: judge by the start only
                ended = now
            if in_quiet_window(now) or in_quiet_window(ended):
                _state.update({"state": "window", "at": _stamp(now), "reason": reason})
                return "window_failed"
            _state.update({"state": "failed", "at": _stamp(now), "reason": reason})
            return "failed"
        box.last_failure = None
        _state.update({"state": "ok", "at": _stamp(now), "reason": ""})
        return "refreshed"
    finally:
        box.lock.release()


def describe(refresher: Refresher | None = None) -> str:
    """One plain sentence for the clone strip; empty until the first attempt (and when the job is off)."""
    box = refresher or EU
    name = "US clone" if box is US else "Clone"
    state, at, reason = box.state["state"], box.state["at"], box.state["reason"]
    when = at[11:16] + " UTC" if len(at) >= 16 else ""
    if state == "running":
        return name + " auto-refresh is running now."
    if state == "ok":
        return name + " auto-refreshed at " + when + "."
    if state == "window":
        return (name + " auto-refresh at " + when + " met the clone reload (15:00-15:15 Israel time, " + reason
                + "): expected, not a failure. It tries again after 15:15.")
    if state == "failed":
        hint = HINTS.get(reason)
        if box is US and reason == "redash_key_unavailable":
            hint = "the Redash key for the US query is missing: run the collector with --store-key --region us"
        return (name + " auto-refresh failed at " + when + " (" + reason + ")" + (": " + hint if hint else "")
                + ". It retries every 5 min.")
    return ""


def _region_status(region: str) -> dict[str, Any]:
    from integration.onboarding import production_views
    from integration.onboarding.leonardo_inventory import clone_root

    return production_views.clone_status(clone_root(), datetime.now(timezone.utc), region=region)


def default_age_seconds(region: str = "EU") -> int | None:
    """Age of the stored clone (when Redash last ran the query); None when it is missing or unusable."""
    age = _region_status(region).get("age_seconds")
    return age if isinstance(age, int) else None


def default_data_age_seconds(region: str = "EU") -> int | None:
    """Age of the newest change in the stored clone (the cloned database's latest load); None when unknown."""
    age = _region_status(region).get("data_age_seconds")
    return age if isinstance(age, int) else None


def default_collect_once() -> dict[str, Any]:
    """The read-only collector for query 253 (what ``--collect --query-id 253`` does), in this process."""
    from tools import redash_inventory_collector as collector

    key = collector.load_key(query_id=QUERY_ID)
    return collector.collect(collector.build_opener(), key, query_id=QUERY_ID)


def us_enabled() -> bool:
    """True once the US saved query is pinned (``redash_inventory.US_QUERY_ID``); before that no US job runs."""
    from integration.onboarding import redash_inventory as redash

    return redash.region_configured("US")


def default_collect_once_us() -> dict[str, Any]:
    """The read-only collector for the pinned US query (what ``--collect --region us`` does), in this process."""
    from tools import redash_inventory_collector as collector

    query_id = collector.resolve_query_id(None, region="US")  # fails closed when the US query is not pinned
    key = collector.load_key(query_id=query_id)
    return collector.collect(collector.build_opener(), key, query_id=query_id)


def run_loop(stop: Event | None = None, *, clock: Callable[[], datetime] | None = None,
             age_seconds: Callable[[], int | None] | None = None,
             collect_once: Callable[[], dict[str, Any]] | None = None, wait_seconds: float = LOOP_SECONDS,
             data_age_seconds: Callable[[], int | None] | None = None, region: str = "EU") -> None:
    """Daemon loop: a forced pass at start, then a pass every ``wait_seconds`` until ``stop`` is set. Never dies.
    A start inside the reload window keeps the forced pass for the first pass after it.
    ``region`` "US" uses the US refresher, the US clone's ages and the US collector."""
    stop = stop or Event()
    clock = clock or (lambda: datetime.now(timezone.utc))
    us = region == "US"
    refresher = US if us else EU
    real_ages = age_seconds is None
    age_seconds = age_seconds or (lambda: default_age_seconds(region))
    collect_once = collect_once or (default_collect_once_us if us else default_collect_once)
    if data_age_seconds is None and real_ages:
        data_age_seconds = lambda: default_data_age_seconds(region)  # noqa: E731 - the real clone: catch up on each load
    force = True
    while True:
        result = ""
        try:
            result = tick(clock(), age_seconds=age_seconds, collect_once=collect_once, force=force,
                          data_age_seconds=data_age_seconds, refresher=refresher, clock=clock)
        except Exception:  # noqa: BLE001 - the loop never dies
            pass
        force = force and result == "skipped_window"
        if stop.wait(wait_seconds):
            return
