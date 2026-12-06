import asyncio
import os
import signal

import pytest

from perfpilot.cli.interrupts import Interrupted, run_interruptible
from perfpilot.execution.exceptions import ContainerLifecycleError


def interrupt_after(loop, seconds):
    loop.call_later(seconds, os.kill, os.getpid(), signal.SIGINT)


async def work_with_cleanup(
    log,
    *,
    cleanup_seconds=0.4,
    extra_interrupts=(0.05, 0.1, 0.2),
    fail=False,
    signal_name=signal.SIGINT,
):
    """Mimics the engine: shielded cleanup that survives repeated cancellation."""
    loop = asyncio.get_running_loop()
    loop.call_later(0.05, os.kill, os.getpid(), signal_name)
    try:
        await asyncio.sleep(30)
    except asyncio.CancelledError as cancelled:
        for delay in extra_interrupts:
            interrupt_after(loop, delay)

        async def cleanup():
            log.append("cleanup started")
            await asyncio.sleep(cleanup_seconds)
            if fail:
                raise ContainerLifecycleError("Cleanup unconfirmed for abc; check Docker")
            log.append("cleanup finished")

        task = asyncio.create_task(cleanup())
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
        try:
            task.result()
        except Exception as failure:
            raise cancelled from failure
        log.append("cancellation recorded")
        raise
    return "unreachable"


def test_repeated_interrupts_do_not_abandon_cleanup():
    log, notices = [], []
    previous = signal.getsignal(signal.SIGINT)
    with pytest.raises(Interrupted) as raised:
        run_interruptible(work_with_cleanup(log), notify=notices.append)
    assert log == ["cleanup started", "cleanup finished", "cancellation recorded"]
    assert raised.value.completed and raised.value.error is None
    assert raised.value.interrupts == 4
    assert len(notices) == 4 and "ignored" in notices[-1]
    assert signal.getsignal(signal.SIGINT) == previous


def test_sigterm_is_handled_like_the_first_interrupt():
    log = []
    with pytest.raises(Interrupted) as raised:
        run_interruptible(work_with_cleanup(log, extra_interrupts=(), signal_name=signal.SIGTERM))
    assert raised.value.completed and log[-1] == "cancellation recorded"


def test_cleanup_failure_is_reported_not_hidden():
    log = []
    with pytest.raises(Interrupted) as raised:
        run_interruptible(work_with_cleanup(log, fail=True))
    assert not raised.value.completed
    assert isinstance(raised.value.error, ContainerLifecycleError)
    assert "cancellation recorded" not in log


def test_cleanup_wait_is_bounded():
    log = []
    with pytest.raises(Interrupted) as raised:
        run_interruptible(
            work_with_cleanup(log, cleanup_seconds=5, extra_interrupts=()), grace_seconds=0.3
        )
    assert not raised.value.completed and raised.value.error is None
    assert log == ["cleanup started"]


def test_normal_completion_and_errors_pass_through():
    async def value():
        return 7

    async def broken():
        raise ValueError("engine error")

    assert run_interruptible(value()) == 7
    with pytest.raises(ValueError, match="engine error"):
        run_interruptible(broken())
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler


def test_cli_mode_keeps_ignoring_interrupts_while_exiting():
    log = []
    previous = signal.getsignal(signal.SIGINT)
    try:
        with pytest.raises(Interrupted):
            run_interruptible(
                work_with_cleanup(log, extra_interrupts=()), ignore_after_interrupt=True
            )
        assert signal.getsignal(signal.SIGINT) is signal.SIG_IGN
        os.kill(os.getpid(), signal.SIGINT)  # must not raise KeyboardInterrupt
    finally:
        signal.signal(signal.SIGINT, previous)
