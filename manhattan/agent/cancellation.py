"""
Cooperative cancellation for a single agent turn.

The agent core must be cancellable without knowing anything about signals,
terminals or threads. The CLI owns the SIGINT handler and simply calls
:meth:`Cancellation.cancel`.

Two mechanisms are combined:

* a flag checked at every safe point in the agent loop and stream reader;
* *closers* -- callables registered by the transport so that cancelling a
  blocked socket read takes effect immediately instead of waiting for the
  next token. Without this, a wedged llama-server would make Ctrl+C feel
  dead.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Callable, Iterator

from .errors import TurnCancelled


class Cancellation:
    """A one-shot, thread-safe cancellation token."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.RLock()
        self._closers: list[Callable[[], None]] = []

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        """
        Request cancellation and release anything blocking on it.

        Safe to call from a signal handler: closers are expected to be cheap
        and exception-tolerant (typically ``response.close``).
        """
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
        """Clear the token so it can be reused for the next turn."""
        with self._lock:
            self._event.clear()
            self._closers.clear()

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise TurnCancelled()

    @contextmanager
    def attach(self, closer: Callable[[], None]) -> Iterator[None]:
        """
        Register ``closer`` for the duration of the context.

        If cancellation already happened, ``closer`` runs immediately so a
        late registration cannot leave a socket open.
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
