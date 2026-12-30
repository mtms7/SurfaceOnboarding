"""Independent Salesforce reads of one onboarding start, begun together instead of one after another (owner report 2026-12-30, CO-0920).

Every read starts the Salesforce CLI, which takes about 13 seconds on the onboarding PC; ten of them in a row kept BackOffice closed for
more than two minutes. The checks and their queries are unchanged. ``start`` only begins a read early, and ``get`` hands its result to the
check that asks for exactly the same read. The dashboard worker and the runner's own command open a scope; without one nothing begins early:

* only inside the start that began it (a context variable; no page and no other thread sees it),
* once: a check that reads the same thing again reads Salesforce again,
* for at most ``MAX_AGE_SECONDS``; an older or a failed early read is thrown away and the check reads for itself.

Nothing is stored. Stdlib only, no process execution here: the caller passes the read.
"""

from __future__ import annotations

import contextvars
import threading
from collections.abc import Callable, Hashable, Iterator
from concurrent.futures import Future
from contextlib import contextmanager
from time import monotonic
from typing import Any

MAX_AGE_SECONDS = 60.0


class ReadAhead:
    def __init__(self, clock: Callable[[], float] = monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._reads: dict[Hashable, list[tuple[float, Future]]] = {}

    def start(self, key: Hashable, read: Callable[[], Any]) -> None:
        future: Future = Future()
        with self._lock:
            self._reads.setdefault(key, []).append((self._clock(), future))

        def work() -> None:
            _CURRENT.set(None)
            try:
                future.set_result(read())
            except BaseException as error:  # noqa: BLE001 - the check that needs it reads again and reports its own failure
                future.set_exception(error)

        threading.Thread(target=work, name="read-ahead", daemon=True).start()

    def take(self, key: Hashable) -> Future | None:
        with self._lock:
            waiting = self._reads.get(key)
            started, future = waiting.pop(0) if waiting else (0.0, None)
        return future if future is not None and self._clock() - started <= MAX_AGE_SECONDS else None


_CURRENT: contextvars.ContextVar[ReadAhead | None] = contextvars.ContextVar("salesforce_read_ahead", default=None)


@contextmanager
def scope() -> Iterator[None]:
    """One start: the reads begun inside belong to it and to nothing else."""
    token = _CURRENT.set(ReadAhead())
    try:
        yield
    finally:
        _CURRENT.reset(token)


def begin() -> None:
    """``scope`` for a process that does one start and ends (the runner)."""
    _CURRENT.set(ReadAhead())


def start(key: Hashable, read: Callable[[], Any]) -> None:
    """Begin ``read`` now for the check that will ask for ``key``. Outside a scope nothing happens: the check reads for itself."""
    ahead = _CURRENT.get()
    if ahead is not None:
        ahead.start(key, read)


def get(key: Hashable, read: Callable[[], Any]) -> Any:
    """The early result for ``key``, or ``read()`` when there is none, it is too old, or it failed."""
    ahead = _CURRENT.get()
    future = ahead.take(key) if ahead is not None else None
    if future is None:
        return read()
    try:
        return future.result(timeout=MAX_AGE_SECONDS)
    except Exception:  # noqa: BLE001 - includes the timeout: the check then reads for itself, as before
        return read()
