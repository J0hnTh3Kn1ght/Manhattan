"""Cooperative cancellation for a single agent turn.

A flag is checked at every safe point, and *closers* registered by the
transport close a blocked socket read so cancellation takes effect at once
instead of at the next token.
"""

from __future__ import annotations

from threading import Event, RLock
from contextlib import contextmanager
from typing import Callable, Iterator

from .errors import TurnCancelled





class Cancellation:
    """A one-shot, thread-safe cancellation token."""

    def __init__(self) -> None:
        self._event = Event()
        self._lock = RLock()
        self._closers: list[Callable[[], None]] = []

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        """Request cancellation and run the registered closers. Signal-handler safe."""
        with self._lock:
            already = self._event.is_set()
            self._event.set()
            closers = list(self._closers)
            self._closers.clear()

        if already:
            return

        for closer in closers:
            try:
                closer()
            except Exception:
                pass

    def reset(self) -> None:
        with self._lock:
            self._event.clear()
            self._closers.clear()

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise TurnCancelled()

    @contextmanager
    def attach(self, closer: Callable[[], None]) -> Iterator[None]:
        """Register ``closer`` for the duration of the context.

        If cancellation already happened it runs immediately, so a late
        registration cannot leave a socket open.
        """
        with self._lock:
            if self._event.is_set():
                fire = True
            else:
                fire = False
                self._closers.append(closer)

        if fire:
            try:
                closer()
            except Exception:  # noqa: BLE001
                pass

            raise TurnCancelled()

        try:
            yield
        finally:
            with self._lock:
                if closer in self._closers:
                    self._closers.remove(closer)
