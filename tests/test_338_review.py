"""Adversarial edge cases for the 12.5.b3 poll/recovery contract.

These target the contracts stated in the code and docs: a retry that succeeds
must not leave a stale failure behind, a confirmed total outage after a failed
reorder must reconnect on the first tick, and a cooling-down sub-system must
not be polled or read back.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from homeassistant.helpers.update_coordinator import UpdateFailed
from modbus_connection import ModbusTimeoutError
from modbus_connection.model import UpdateReport

from custom_components.marstek_modbus.coordinator import MarstekCoordinator


async def test_all_skipped_probe_empty_report_is_clear_error(
    setup_integration,
    monkeypatch,
) -> None:
    """An all-cooling probe that returns an empty report fails clearly."""
    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    for name in coordinator.polled:
        coordinator._unresponsive[name] = float("inf")
        coordinator._component_failures[name] = 2

    async def empty_poll(names, report=None):
        return UpdateReport()

    monkeypatch.setattr(coordinator.device, "async_poll", empty_poll)

    with pytest.raises(UpdateFailed, match="Empty poll report"):
        await coordinator._async_update_data()


async def test_cooldown_probe_mixed_outcome_clears_only_success(
    setup_integration,
    monkeypatch,
) -> None:
    """The once-per-poll probe recovers a working component and keeps cooling a
    component that still times out."""
    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    for name in coordinator.polled:
        coordinator._unresponsive[name] = float("inf")
        coordinator._component_failures[name] = 2

    calls: list[tuple[str, ...]] = []

    async def probe_poll(names, report=None):
        calls.append(tuple(names))
        return UpdateReport(
            updated={"battery", "grid"},
            failed={"temperatures": ModbusTimeoutError("still down")},
        )

    monkeypatch.setattr(coordinator.device, "async_poll", probe_poll)

    await coordinator._async_update_data()

    assert calls[0] == coordinator.polled
    # The probe is followed by the usual one-shot retry of the still-down part.
    assert calls[1] == ("temperatures",)
    assert "battery" not in coordinator._unresponsive
    assert "grid" not in coordinator._unresponsive
    assert coordinator._component_failures["battery"] == 0
    assert "temperatures" in coordinator._unresponsive
    assert coordinator.failed == {"temperatures"}


async def test_cooldown_rearms_after_expiry_while_still_down(
    setup_integration,
    monkeypatch,
) -> None:
    """An expired cooldown probes once; if the part is still down it re-arms."""
    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    name = "temperatures"
    coordinator._unresponsive[name] = 0.0  # expired
    coordinator._component_failures[name] = 2
    calls: list[tuple[str, ...]] = []

    async def fake_poll(names, report=None):
        calls.append(tuple(names))
        merged = report or UpdateReport()
        updated = set(merged.updated)
        failed = dict(merged.failed)
        for current in names:
            if current == name:
                # Still down: keep the other components from the merged report.
                failed[current] = ModbusTimeoutError("still down")
                updated.discard(current)
            else:
                updated.add(current)
        return UpdateReport(updated=updated, failed=failed)

    monkeypatch.setattr(coordinator.device, "async_poll", fake_poll)

    await coordinator._async_update_data()

    assert name in coordinator._unresponsive
    assert coordinator._component_failures[name] == 3
    assert any(name in call for call in calls)

    # The renewed cooldown keeps it out of the next poll.
    coordinator._last_polled.clear()
    calls.clear()
    await coordinator._async_update_data()
    assert all(name not in call for call in calls)


async def test_cooldown_expiry_success_resets_failure_counter(
    setup_integration,
    monkeypatch,
) -> None:
    """A successful probe after the cooldown clears both the cooldown and counter."""
    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    name = "temperatures"
    coordinator._unresponsive[name] = 0.0  # expired
    coordinator._component_failures[name] = 2

    async def fake_poll(names, report=None):
        return UpdateReport(updated=set(names))

    monkeypatch.setattr(coordinator.device, "async_poll", fake_poll)

    await coordinator._async_update_data()

    assert name not in coordinator._unresponsive
    assert coordinator._component_failures[name] == 0


async def test_write_readback_skips_while_component_is_cooling(
    setup_integration,
    monkeypatch,
) -> None:
    """A write readback for a cooling-down sub-system must not hit the bus."""
    coordinator = setup_integration.runtime_data
    coordinator._unresponsive["control"] = float("inf")

    polled: list[tuple[str, ...]] = []

    async def fake_poll(names, report=None):
        polled.append(tuple(names))
        return UpdateReport(updated=set(names))

    monkeypatch.setattr(coordinator.device, "async_poll", fake_poll)
    listener_updates = 0
    original = coordinator.async_update_listeners

    def counting_listeners():
        nonlocal listener_updates
        listener_updates += 1
        return original()

    monkeypatch.setattr(coordinator, "async_update_listeners", counting_listeners)

    await coordinator._async_refresh_component("control", None)

    assert polled == []
    assert listener_updates == 0


async def test_generic_total_timeout_uses_two_ticks_by_default() -> None:
    """A full ModbusTimeout that does not come from a failed reorder still
    uses the two-tick policy; only confirmed reorder totals are immediate."""
    coordinator = MarstekCoordinator.__new__(MarstekCoordinator)
    coordinator._component_failures = {}
    coordinator._unresponsive = {}
    coordinator._last_timeout_recovery = None
    coordinator._reorder_first = None
    coordinator.failed = set()
    coordinator._consecutive_timeout_ticks = 0
    coordinator._consecutive_connection_ticks = 0
    reconnect = AsyncMock(return_value=UpdateReport(updated={"battery"}))
    coordinator._reconnect_and_poll = reconnect

    with pytest.raises(UpdateFailed):
        await coordinator._handle_total_timeout(
            ("battery", "grid"), ModbusTimeoutError("slow"), immediate=False
        )
    assert reconnect.await_count == 0

    await coordinator._handle_total_timeout(
        ("battery", "grid"), ModbusTimeoutError("slow"), immediate=False
    )
    assert reconnect.await_count == 1
