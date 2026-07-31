"""Tie the server's lifetime to the browser window using it.

A frozen build runs without a console (packaging/saveme.spec sets
`console=not IS_WIN`), so once the tab is closed there is nothing left to
Ctrl-C: the process survives with no window, no tray icon, and no way to stop
it short of Task Manager. This module makes the last UI connection going away
mean the same thing it means for a native app -- quit.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable

log = logging.getLogger(__name__)

# How often the watchdog re-checks. Well below any sane grace period; the loop
# is three comparisons, so the cost of checking often is nil.
_TICK_SECONDS = 1.0


class ClientRegistry:
    """Counts live UI connections and exits once the last one is gone.

    Liveness is a WebSocket rather than "time since the last HTTP request",
    because those are not the same question. app.js stops polling entirely
    while `document.hidden` is true, so a backgrounded tab and a closed tab
    look identical from request timestamps -- and quitting under someone who
    switched tabs for a minute is worse than not quitting at all. A socket
    closes when the window closes and stays open across hide and sleep.
    """

    def __init__(
        self,
        *,
        grace_seconds: float,
        is_busy: Callable[[], bool],
        request_exit: Callable[[], None] | None,
        enabled: bool = True,
    ) -> None:
        self._grace = grace_seconds
        self._is_busy = is_busy
        self._request_exit = request_exit
        # Two separate reasons to stay alive: the caller disabled the whole
        # mechanism, or there is no way to actually stop the server (the app is
        # running under an external uvicorn, so nobody handed us a hook).
        self._enabled = enabled and request_exit is not None
        self._count = 0
        self._idle_since: float | None = None
        self._task: asyncio.Task[None] | None = None
        self._exiting = False

    # -- connection accounting ---------------------------------------------

    @property
    def count(self) -> int:
        return self._count

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def can_quit(self) -> bool:
        """Whether an explicit quit request can actually stop the server."""
        return self._request_exit is not None

    def connect(self) -> None:
        self._count += 1
        self._idle_since = None
        log.debug("ui connected (%d open)", self._count)

    def disconnect(self) -> None:
        # Never below zero: a socket that fails during accept can reach the
        # disconnect path without having incremented.
        self._count = max(0, self._count - 1)
        if self._count == 0:
            self._idle_since = asyncio.get_running_loop().time()
        log.debug("ui disconnected (%d open)", self._count)

    # -- watchdog -----------------------------------------------------------

    async def start(self) -> None:
        if not self._enabled:
            return
        # No client has ever connected at this point. Start the clock now, so a
        # build that is launched but never reaches a browser (wrong port, the
        # browser failed to open) still exits instead of lingering forever.
        self._idle_since = asyncio.get_running_loop().time()
        self._task = asyncio.create_task(self._loop(), name="saveme-idle-watchdog")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(_TICK_SECONDS)
            try:
                if self._should_exit(asyncio.get_running_loop().time()):
                    log.info("no UI connected for %.0fs and nothing running; exiting", self._grace)
                    self.quit()
                    return
            except Exception:  # noqa: BLE001 - a watchdog must not kill the server
                log.exception("idle watchdog check failed")

    def _should_exit(self, now: float) -> bool:
        if self._count > 0 or self._idle_since is None:
            return False
        # A download outliving the window is the point: closing the browser
        # mid-download should finish the job, not abandon it. Holding the clock
        # here also means the grace period restarts once the queue drains, so
        # the last job finishing never trips an instant exit.
        if self._is_busy():
            self._idle_since = now
            return False
        return (now - self._idle_since) >= self._grace

    # -- shutdown -----------------------------------------------------------

    def quit(self) -> bool:
        """Ask the server to stop. False when nothing can act on the request."""
        if self._request_exit is None:
            return False
        if self._exiting:  # a second click, or the watchdog racing a click
            return True
        self._exiting = True
        self._request_exit()
        return True
