"""Makes the approvals file fit the release that is being put in place (owner rule 2026-12-30: every release can be rolled back).

An approvals file is refused as a whole when one record names a route the running release does not know, so after a rollback a single
approval of a newer route would stop every route. ``fit_approvals`` moves such records to a side file (in the local backup folder that
every release keeps out of Git) and brings them back when a release that knows their route is put in place again. It decides by route only: a damaged record stays where it is and the file
stays refused, as before. Nothing is deleted.

``tools/pc_release.ps1`` runs this file by path, against the checkout given as argument, with THAT checkout's own approval rules:

    python release_data.py <checkout>        prints "approvals: <kept> kept, <n> set aside, <n> brought back"
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SIDE_FILE = Path("attended_reset_backups") / "production_create_approvals.set-aside.json"  # beside the approvals file


class ReleaseDataError(RuntimeError):
    """The file cannot be read or is in use: nothing was changed. The message is a fixed code."""


def _load(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise ReleaseDataError("approvals_unreadable") from None
    if not isinstance(raw, dict) or not all(isinstance(record, dict) for record in raw.values()):
        raise ReleaseDataError("approvals_unreadable")
    return raw


def _live(record: dict[str, Any], now: datetime) -> bool:
    try:
        expires = datetime.strptime(record["expires_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (KeyError, TypeError, ValueError):
        return False
    return not record.get("consumed_at") and not record.get("superseded_at") and now < expires


def fit_approvals(path: Path, approval: Any, now: datetime | None = None) -> tuple[int, int, int]:
    """(kept, set aside, brought back). ``approval`` is the ``production_approval`` module of the release being put in place.

    Only one CO may have a live approval: one that comes back while another CO has a live one is marked superseded."""
    now = now or datetime.now(timezone.utc)
    side = path.parent / SIDE_FILE
    if not path.exists() and not side.exists():
        return 0, 0, 0
    fd, _reason = approval._acquire_file_lock(path)  # noqa: SLF001 - the lock issue and consume take
    if fd is None:
        raise ReleaseDataError("approvals_in_use")
    try:
        current, waiting = _load(path), _load(side)
        if any(_live(record, now) for record in current.values()):
            waiting = {ref: {**record, "superseded_at": now.strftime("%Y-%m-%dT%H:%M:%SZ")} if _live(record, now) else record
                       for ref, record in waiting.items()}
        merged = {**waiting, **current}  # a record in the live file always wins
        known = {ref: record for ref, record in merged.items() if approval.scope_for(record.get("route")) is not None}
        unknown = {ref: record for ref, record in merged.items() if ref not in known}
        aside, back = len(set(unknown) & set(current)), len(set(known) - set(current))
        if aside or back:
            # The side file first when it gains records, last when it loses them: a stop in between leaves a copy too many, never none.
            steps = [(side, {**waiting, **unknown}), (path, known), (side, unknown)]
            for target, records in steps:
                approval._write(target, records)  # noqa: SLF001 - atomic, private
        return len(known), aside, back
    finally:
        os.close(fd)
        try:
            os.unlink(path.with_name(path.name + approval.LOCK_SUFFIX))
        except OSError:
            pass


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: release_data.py <checkout>")
        return 2
    root = Path(argv[0]).resolve()
    sys.path.insert(0, str(root))  # the rules of the checkout, not of the release this file came with
    from integration.onboarding import production_approval as approval

    if Path(approval.__file__).resolve().parents[2] != root:
        print("approvals: wrong_checkout, nothing changed")
        return 1
    try:
        kept, aside, back = fit_approvals(root / "integration" / approval.STATE_FILE_NAME, approval)
    except (ReleaseDataError, OSError) as error:
        print(f"approvals: {error if isinstance(error, ReleaseDataError) else 'write_failed'}, nothing changed")
        return 1
    print(f"approvals: {kept} kept, {aside} set aside, {back} brought back")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
