"""Interrupt handling for CLI commands that own Docker containers.

``asyncio.run`` cancels the main task on the first SIGINT but raises ``KeyboardInterrupt``
on the second and then cancels every remaining task directly. That abandons the engine's
shielded container cleanup. This runner cancels the main task exactly once, keeps the loop
running while the engine's own cleanup completes, and acknowledges further interrupts
without acting on them. Waiting is bounded; when the bound expires the caller reports
cleanup as unconfirmed rather than claiming success.

It cannot protect against SIGKILL, host crashes or Docker daemon failure.
"""

from __future__ import annotations

import asyncio
import signal
from collections.abc import Callable, Coroutine
from typing import Any

# SIGTERM is absent on some platforms; only signals that exist are handled.
SIGNALS = tuple(s for s in (signal.SIGINT, getattr(signal, "SIGTERM", None)) if s is not None)


class Interrupted(Exception):
    """The command was interrupted; ``completed`` says whether its cleanup finished."""

    def __init__(self, *, completed: bool, interrupts: int, error: BaseException | None) -> None:
        super().__init__("interrupted")
        self.completed = completed
        self.interrupts = interrupts
        self.error = error


def run_interruptible[T](
    coro: Coroutine[Any, Any, T],
    *,
    grace_seconds: float = 180.0,
    notify: Callable[[str], None] = lambda message: None,
    ignore_after_interrupt: bool = False,
) -> T:
    loop = asyncio.new_event_loop()
    main = loop.create_task(coro)
    interrupted = asyncio.Event()
    count = 0

    def on_signal() -> None:
        nonlocal count
        count += 1
        if count == 1:
            interrupted.set()
            main.cancel()
            notify(
                "Interrupt received: cancelling and removing this run's containers "
                f"(waiting up to {grace_seconds:.0f} s). Further interrupts are ignored "
                "until cleanup finishes."
            )
        else:
            notify("Cleanup still in progress; repeated interrupt ignored.")

    async def supervise() -> T:
        stop = asyncio.ensure_future(interrupted.wait())
        try:
            await asyncio.wait({main, stop}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            if not stop.done():
                stop.cancel()
        if not interrupted.is_set():
            return main.result()
        await asyncio.wait({main}, timeout=grace_seconds)
        if not main.done():
            raise Interrupted(completed=False, interrupts=count, error=None)
        if main.cancelled():
            # A cleanup failure is chained to the cancellation by the engine.
            try:
                main.result()
            except asyncio.CancelledError as cancelled:
                cause = cancelled.__cause__ or cancelled.__context__
                failure = cause if isinstance(cause, Exception) else None
                raise Interrupted(completed=failure is None, interrupts=count, error=failure)
        error = main.exception()
        raise Interrupted(completed=error is None, interrupts=count, error=error)

    installed = []
    try:
        asyncio.set_event_loop(loop)
        for sig in SIGNALS:
            try:
                loop.add_signal_handler(sig, on_signal)
                installed.append(sig)
            except (NotImplementedError, RuntimeError, ValueError):
                pass
        return loop.run_until_complete(supervise())
    finally:
        for sig in installed:
            loop.remove_signal_handler(sig)
            if count and ignore_after_interrupt:
                # The command is reporting and exiting; late interrupts must not kill it
                # before the cleanup outcome is printed.
                signal.signal(sig, signal.SIG_IGN)
        # Only work this run created remains; never cancel it while it may be cleaning up
        # beyond the bound, but do not block exit either.
        pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
        if not pending:
            loop.run_until_complete(loop.shutdown_asyncgens())
        asyncio.set_event_loop(None)
        loop.close()
