"""Which release a dashboard runs, so the PC and the VM can be compared at a glance (owner request 2026-12-30).

The owner's rule: what is released on the VM runs on the PC too, and the other way round. ``RELEASE`` is raised with every release;
``code_fingerprint`` is one hash over the runtime code (``integration/onboarding/*.py`` and ``tools/*.py``), the same on Windows and
Linux because line endings are normalised. Both dashboards show the pair of the code they LOADED at start. Read-only: no network,
no process, nothing written.

    python -m integration.onboarding.release_identity        prints "r54 <fingerprint>" of the files on disk
"""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

RELEASE = "r56"
ROOT = Path(__file__).resolve().parents[2]
CODE_FOLDERS = ("integration/onboarding", "tools")
UNKNOWN = "unknown"


def code_fingerprint(root: Path = ROOT) -> str:
    """12 hex characters over the name and text of every runtime module, or ``unknown`` when one cannot be read."""
    digest = sha256()
    try:
        for folder in CODE_FOLDERS:
            for path in sorted((root / folder).glob("*.py"), key=lambda item: item.name):
                body = path.read_bytes().replace(b"\r\n", b"\n")
                digest.update(f"{folder}/{path.name}\0{sha256(body).hexdigest()}\n".encode("utf-8"))
    except OSError:
        return UNKNOWN
    return digest.hexdigest()[:12]


LOADED = code_fingerprint()  # read when the dashboard starts: the code this process runs, whatever the disk holds later


def label(loaded: str = LOADED) -> str:
    return f"Release {RELEASE} · code {loaded}"


def restart_needed(loaded: str = LOADED, root: Path = ROOT) -> bool:
    """True when the files on disk are no longer the code this process loaded: a release or an edit without a restart."""
    current = code_fingerprint(root)
    return UNKNOWN not in (loaded, current) and current != loaded


if __name__ == "__main__":
    print(RELEASE, code_fingerprint())
