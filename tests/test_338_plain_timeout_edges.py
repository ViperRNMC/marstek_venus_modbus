"""Edge tests for the plain TimeoutError path and the unresponsive cooldown."""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from modbus_connection.model import UpdateReport

from custom_components.marstek_modbus.coordinator import (
    MarstekCoordinator,
    _PlainTimeoutTotal,
)


def _coordinator() -> MarstekCoordinator:
    # These unit tests exercise the tracking/reorder helpers directly; the
    # constructor only needs the public-shaped coordinator that _poll_names_* use.
    coordinator = MarstekCoordinator.__new__(MarstekCoordinator)
    coordinator._component_failures = {}
    coordinator._unresponsive = {}
    coordinator._last_timeout_recovery = None
    coordinator._reorder_first = None
    coordinator._groups = {"high": ("battery", "grid"), "low": ()}
    return coordinator


async def test_plain_timeout_cools_down_after_two_ticks() -> None:
    """A plain TimeoutError on a reorder-first component counts like a timeout."""
    coordinator = _coordinator()
    report = UpdateReport(
        failed={"battery": TimeoutError("plain"), "grid": TimeoutError("plain")}
    )
    names = ("battery", "grid")

    coordinator._track_poll_outcomes(names, report)
    assert coordinator._component_failures["battery"] == 1
    assert "battery" not in coordinator._unresponsive

    coordinator._track_poll_outcomes(names, report)
    assert coordinator._component_failures["battery"] == 2
    assert "battery" in coordinator._unresponsive
    assert coordinator._unresponsive["battery"] > time.monotonic()


async def test_plain_single_name_is_total() -> None:
    """A plain TimeoutError for one component is a total poll failure."""
    coordinator = _coordinator()
    coordinator.device = SimpleNamespace(
        async_poll=AsyncMock(side_effect=TimeoutError("plain"))
    )

    with pytest.raises(_PlainTimeoutTotal):
        await coordinator._poll_names_inner(("battery",))


async def test_plain_timeout_during_recovery_cooldown_fails_fast() -> None:
    """The recovery cooldown preempts a plain reorder and does not reconnect."""
    coordinator = _coordinator()
    coordinator._last_timeout_recovery = time.monotonic()
    poll = AsyncMock(side_effect=TimeoutError("plain"))
    coordinator.device = SimpleNamespace(async_poll=poll)

    with pytest.raises(_PlainTimeoutTotal):
        await coordinator._poll_names_inner(("battery", "grid"))

    assert poll.await_count == 1


async def test_plain_reorder_without_result_is_total() -> None:
    """A plain first timeout whose reordered poll has no result is total."""
    coordinator = _coordinator()
    calls = 0

    async def fake_poll(names, report=None):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise TimeoutError("plain first timeout")
        return UpdateReport(failed={"grid": TimeoutError("plain grid")})

    coordinator.device = SimpleNamespace(async_poll=fake_poll)

    with pytest.raises(_PlainTimeoutTotal):
        await coordinator._poll_names_inner(("battery", "grid"))

    assert calls == 2


async def test_all_skipped_probes_once() -> None:
    """All components in cooldown trigger one full probe, not one poll per component."""
    coordinator = _coordinator()
    coordinator._unresponsive = {
        name: time.monotonic() + 60 for name in coordinator.polled
    }
    poll = AsyncMock(return_value=UpdateReport(updated=set()))
    coordinator.device = SimpleNamespace(async_poll=poll)

    await coordinator._poll_names(coordinator.polled)

    assert poll.await_count == 1
