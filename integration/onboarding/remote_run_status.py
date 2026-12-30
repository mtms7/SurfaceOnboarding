"""Live status of an onboarding run, shown on the VM page (owner report 2026-12-30, CO-0920, docs/62).

The VM only asks; the run works on the onboarding PC. Until now the VM learned the result from the hourly records copy, so a click that
the PC refused, or a run that was working, both looked like "nothing happens". The PC now sends its state with the signed poll it makes
anyway. What crosses is fixed words, numbers and the CO reference: no name, no domain, no ID, no free text. The VM checks every field
and writes the labels itself, from the same code.

States: ``checking`` (the PC took the request and runs its checks), ``refused`` (nothing was created), ``running``, ``stopped`` (after the
create was sent: a person must look), ``done``. Stdlib only.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

RUN_FILE = "remote-start-run.json"  # VM side
STATES = ("checking", "refused", "running", "stopped", "done")
OPEN_STATES = ("checking", "running")
STEP_STATES = ("done", "active", "pending", "failed")
MAX_ITEMS = 12
SILENT_AFTER = timedelta(minutes=3)  # an open state that is not repeated for this long is shown as "no news", never as running
SHOWN_FOR = {"checking": timedelta(minutes=15), "refused": timedelta(hours=1), "running": timedelta(hours=2),
             "stopped": timedelta(hours=24), "done": timedelta(hours=24)}  # after that the records copy tells the result
_STAMP = "%Y-%m-%dT%H:%M:%SZ"
_REFERENCE = re.compile(r"CO-[0-9]{3,6}")
_WORD = re.compile(r"[a-z0-9_]{1,60}")
_NONCE = re.compile(r"[0-9a-f]{32}")


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime(_STAMP)


def parse(value: object) -> datetime | None:
    try:
        return datetime.strptime(value, _STAMP).replace(tzinfo=timezone.utc)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def word(value: object) -> str:
    """A result code as one plain word (``code:detail`` keeps the code); anything else becomes a fixed word."""
    text = str(value or "").split(":", 1)[0]
    return text if _WORD.fullmatch(text) else "unexpected_result"


def _pairs(items: object) -> bool:
    return (isinstance(items, list) and len(items) <= MAX_ITEMS
            and all(isinstance(item, list) and len(item) == 2 and all(isinstance(text, str) and _WORD.fullmatch(text) for text in item)
                    for item in items))


def clean(raw: object) -> dict[str, Any] | None:
    """The status with exactly the known fields, or None when any of them is not as expected (then nothing is shown or stored)."""
    if not isinstance(raw, dict):
        return None
    co, state, since = raw.get("co"), raw.get("state"), raw.get("since")
    code, route, request, percent = raw.get("code", ""), raw.get("route", ""), raw.get("request", ""), raw.get("percent", 0)
    steps, checks, after = raw.get("steps", []), raw.get("checks", []), raw.get("after", [])
    if (not isinstance(co, str) or not _REFERENCE.fullmatch(co) or state not in STATES or parse(since) is None
            or not all(isinstance(text, str) and (not text or _WORD.fullmatch(text)) for text in (code, route))
            or not isinstance(request, str) or (request and not _NONCE.fullmatch(request))
            or isinstance(percent, bool) or not isinstance(percent, int) or not 0 <= percent <= 100
            or not isinstance(steps, list) or len(steps) > MAX_ITEMS or any(step not in STEP_STATES for step in steps)
            or not _pairs(checks) or not _pairs(after)):
        return None
    return {"co": co, "state": state, "since": since, "code": code, "route": route, "request": request, "percent": percent,
            "steps": list(steps), "checks": [list(item) for item in checks], "after": [list(item) for item in after]}


def from_progress(co: str, since: str, route: str, progress: Mapping[str, Any], events: Iterable[Mapping[str, Any]],
                  after: Mapping[str, str | None] | None = None) -> dict[str, Any] | None:
    """The status of a run from the PC's own progress bar (recorded evidence only). A run that failed before its first step was done
    sent nothing to BackOffice: ``refused``. Later than that a person must look: ``stopped``. ``after``: the recorded result words of the
    two BackOffice steps after the create (operator and scan); before 2026-12-30 the VM said "Done" without them (CO-0920)."""
    steps = [state for _label, state in progress.get("steps") or ()]
    failed = progress.get("failed")
    state = "done" if progress.get("done") else ("stopped" if steps[:1] == ["done"] else "refused") if failed else "running"
    checks = [[word(event.get("step")), word(event.get("outcome"))] for event in events if str(event.get("step", "")).startswith("pcr_")]
    return clean({"co": co, "state": state, "since": since, "route": route, "code": word(failed) if failed else "",
                  "percent": int(progress.get("percent") or 0), "steps": steps, "checks": checks[-MAX_ITEMS:],
                  "after": [[word(step), word(result)] for step, result in (after or {}).items() if result]})


# ----- VM side -------------------------------------------------------------------------------------------------------------

def save(state_dir: Path, run: Mapping[str, Any], answers: str, now: datetime) -> bool:
    """Keep the newest status (one file). ``answers``: the time of the VM request that it is about, or "" (a run that was started on the
    PC, or an earlier request). The nonce is not kept."""
    path = Path(state_dir) / RUN_FILE
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    data = {**{key: value for key, value in run.items() if key != "request"}, "answers": answers, "at": _stamp(now)}
    try:
        temporary.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
        os.replace(temporary, path)
        return True
    except OSError:
        return False
    finally:
        temporary.unlink(missing_ok=True)


def load(state_dir: str | os.PathLike[str], now: datetime) -> dict[str, Any] | None:
    """The stored status with ``silent`` (an open state without news), or None: none, damaged, or older than it is shown."""
    try:
        raw = json.loads((Path(state_dir) / RUN_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    run = clean(raw)
    at = parse(raw.get("at")) if run is not None else None
    if run is None or at is None or (raw.get("answers") != "" and parse(raw.get("answers")) is None):
        return None
    if now - parse(run["since"]) > SHOWN_FOR[run["state"]]:  # type: ignore[operator]
        return None
    return {**run, "answers": raw["answers"], "at": raw["at"], "silent": run["state"] in OPEN_STATES and now - at > SILENT_AFTER}


# ----- PC side -------------------------------------------------------------------------------------------------------------

class Reporter:
    """What the PC tells the VM: the answer to the last request, or the newest run of this dashboard, whichever is later."""

    def __init__(self, newest_run: Callable[[], dict[str, Any] | None] | None = None) -> None:
        self._newest_run = newest_run
        self._last: dict[str, Any] | None = None

    def _set(self, co: str, nonce: str, state: str, code: str, now: datetime) -> dict[str, Any] | None:
        self._last = clean({"co": co, "state": state, "since": _stamp(now), "code": code, "request": nonce})
        return self._last

    def checking(self, co: str, nonce: str, now: datetime) -> dict[str, Any] | None:
        return self._set(co, nonce, "checking", "", now)

    def answered(self, co: str, nonce: str, result: str, now: datetime) -> None:
        """``launched`` stays "checking" until the run's own progress is there; every other word is a refusal."""
        self._set(co, nonce, "checking" if result == "launched" else "refused", "" if result == "launched" else word(result), now)

    def current(self) -> dict[str, Any] | None:
        try:
            run = clean(self._newest_run()) if self._newest_run is not None else None
        except Exception:  # noqa: BLE001 - a status is never worth a failed poll
            run = None
        last = self._last
        if run is None or (last is not None and last["since"] > run["since"]):
            return last
        if last is not None and last["co"] == run["co"] and last["state"] == "checking":
            run["request"] = last["request"]  # the run that this request started
        return run

    def is_open(self) -> bool:
        current = self.current()
        return current is not None and current["state"] in OPEN_STATES
