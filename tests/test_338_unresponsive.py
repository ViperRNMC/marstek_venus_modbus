"""Regression tests for #338: never-answering sub-systems must not dominate polls."""

from __future__ import annotations

from modbus_connection import ModbusTimeoutError
from modbus_connection.model import UpdateReport


async def test_unresponsive_component_is_skipped_after_two_timeouts(
    hass,
    setup_integration,
    monkeypatch,
) -> None:
    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    calls: list[tuple[str, ...]] = []

    async def fake_poll(names, report=None):
        calls.append(tuple(names))
        merged = report or UpdateReport()
        updated = (merged.updated or set()) | (set(names) - {"temperatures"})
        failed = {
            **merged.failed,
            **(
                {"temperatures": ModbusTimeoutError("offgrid timed out")}
                if "temperatures" in names
                else {}
            ),
        }
        return UpdateReport(updated=updated, failed=failed)

    monkeypatch.setattr(coordinator.device, "async_poll", fake_poll)

    # First timeout: remembered, not skipped yet.
    await coordinator._async_update_data()
    assert "temperatures" in calls[-1]

    # Second timeout: the component enters the cooldown.
    coordinator._last_polled.clear()
    await coordinator._async_update_data()
    assert "temperatures" in coordinator._unresponsive

    # Next tick must not include the skipped component in the poll request.
    coordinator._last_polled.clear()
    await coordinator._async_update_data()
    assert calls[-1] == tuple(name for name in calls[-1] if name != "temperatures")
    assert "temperatures" in coordinator.failed


async def test_unresponsive_component_returns_after_cooldown(
    hass,
    setup_integration,
    monkeypatch,
) -> None:
    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    calls: list[tuple[str, ...]] = []

    async def fake_poll(names, report=None):
        calls.append(tuple(names))
        return UpdateReport(updated=set(names))

    monkeypatch.setattr(coordinator.device, "async_poll", fake_poll)

    # Force a component into cooldown without waiting 300 seconds.
    coordinator._component_failures["temperatures"] = 2
    coordinator._unresponsive["temperatures"] = float("inf")
    coordinator._last_polled.clear()
    await coordinator._async_update_data()
    assert "temperatures" not in calls[-1]

    # Expire the cooldown; the next poll must try it again and clear the state.
    coordinator._unresponsive["temperatures"] = 0.0
    coordinator._last_polled.clear()
    await coordinator._async_update_data()
    assert "temperatures" in calls[-1]
    assert "temperatures" not in coordinator._unresponsive
