"""Iteration 1 adversarial review: write/readback sequencing and scan intervals.

Targets the release branch contract that a write schedules exactly one readback
for the written sub-system, that a newer write cancels the older readback, that
a failed write never schedules a readback, and that scan-interval parsing stays
on the defaults for unparsable values.
"""

from __future__ import annotations

import asyncio
import logging

import pytest
from homeassistant.exceptions import HomeAssistantError
from modbus_connection import ModbusError
from modbus_connection.model import UpdateReport

from custom_components.marstek_modbus import coordinator as coordinator_module


async def test_write_to_write_only_component_does_not_schedule_readback(
    setup_integration,
    monkeypatch,
) -> None:
    """A write to a component that is never polled must not queue a readback."""
    coordinator = setup_integration.runtime_data
    writes: list[tuple[str, object]] = []

    async def fake_write(field: str, value: object) -> None:
        writes.append((field, value))

    monkeypatch.setattr(coordinator.device.commands, "write", fake_write)

    await coordinator.async_write("commands", "reset_device", 1)

    assert writes == [("reset_device", 1)]
    assert coordinator._refresh_cancels == {}
    assert coordinator._pending_rs485_write is None


async def test_write_failure_raises_and_never_schedules_readback(
    setup_integration,
    monkeypatch,
) -> None:
    """A failed write becomes a HomeAssistantError with no queued readback."""
    coordinator = setup_integration.runtime_data
    polls: list[tuple[str, ...]] = []

    async def failing_write(field: str, value: object) -> None:
        raise ModbusError("port busy")

    async def never_poll(names, report=None):
        polls.append(tuple(names))
        return UpdateReport(updated=set(names))

    monkeypatch.setattr(coordinator.device.battery, "write", failing_write)
    monkeypatch.setattr(coordinator.device, "async_poll", never_poll)

    with pytest.raises(HomeAssistantError, match="Error writing soc"):
        await coordinator.async_write("battery", "soc", 50)

    assert polls == []
    assert coordinator._refresh_cancels == {}
    assert coordinator._pending_rs485_write is None


async def test_newer_write_cancels_stale_readback(
    setup_integration,
    monkeypatch,
) -> None:
    """Only the newest write's readback runs; the cancelled one stays quiet."""
    coordinator = setup_integration.runtime_data
    # Long enough that the first readback has not fired before the second
    # write arrives; short enough to keep the test quick.
    monkeypatch.setattr(coordinator_module, "POST_WRITE_REFRESH_SECONDS", 0.3)
    polls: list[tuple[str, ...]] = []
    warnings: list[str] = []

    def record_warning(message, *args):
        warnings.append(message % args if args else message)

    monkeypatch.setattr(coordinator_module._LOGGER, "warning", record_warning)

    real_poll = coordinator.device.async_poll

    async def spy_poll(names, report=None):
        polls.append(tuple(names))
        return await real_poll(names, report=report)

    monkeypatch.setattr(coordinator.device, "async_poll", spy_poll)

    # Both writes target control/user_work_mode, an exposed writable select.
    # The real mock applies each write so a cancelled stale readback must not
    # report the old value.
    await coordinator.async_write("control", "user_work_mode", 1)
    await asyncio.sleep(0.1)
    await coordinator.async_write("control", "user_work_mode", 2)

    await asyncio.sleep(0.5)

    assert polls == [("control",)]
    assert warnings == []
    assert coordinator.device.control.user_work_mode == 2
    assert coordinator._pending_rs485_write is None


async def test_rs485_readback_mismatch_warns_and_clears_pending(
    setup_integration,
    monkeypatch,
) -> None:
    """A write the device silently ignores surfaces as a warning, not a silent pass."""
    coordinator = setup_integration.runtime_data
    monkeypatch.setattr(coordinator_module, "POST_WRITE_REFRESH_SECONDS", 0.05)
    warnings: list[str] = []

    def record_warning(message, *args):
        warnings.append(message % args if args else message)

    monkeypatch.setattr(coordinator_module._LOGGER, "warning", record_warning)

    async def fake_poll(names, report=None):
        # The readback reports the OLD mode, i.e. the write was not applied.
        from modbus_connection.model import UpdateReport

        return UpdateReport(updated={"control"})

    class FakeControl:
        """Stand-in for the restricted control component (see note below)."""

        rs485_control_mode = 1  # the battery did not apply the new mode

    # rs485_control_mode is not exposed as an entity yet, so arm the pending
    # write the same way async_write does for that register and stand in for
    # the component the coordinator would normally read it from.
    coordinator._pending_rs485_write = (2, object())
    monkeypatch.setattr(coordinator.device, "control", FakeControl())
    monkeypatch.setattr(coordinator.device, "async_poll", fake_poll)

    await coordinator._async_refresh_component("control", None)
    await asyncio.sleep(0.2)

    assert len(warnings) == 1
    assert "does not match the requested value" in warnings[0]
    assert coordinator._pending_rs485_write is None


async def test_scan_intervals_legacy_keys_and_invalid_values(
    caplog,
) -> None:
    """Legacy "medium"/"very_low" map to high/low; junk keeps the defaults."""
    from custom_components.marstek_modbus.coordinator import scan_intervals

    assert scan_intervals({"medium": 30, "very_low": 120}) == {
        "high": 30,
        "low": 120,
    }
    assert scan_intervals({"high": 15, "low": 300}) == {"high": 15, "low": 300}

    with caplog.at_level(logging.WARNING):
        intervals = scan_intervals({"high": "not-a-number", "low": None})

    assert intervals == {"high": 10, "low": 60}
    assert "Invalid scan interval for high" in caplog.text


def test_set_scan_intervals_scales_update_interval() -> None:
    """The coordinator tick is the fastest group interval."""
    from custom_components.marstek_modbus.coordinator import MarstekCoordinator

    coordinator = MarstekCoordinator.__new__(MarstekCoordinator)
    coordinator.set_scan_intervals({"high": 7, "low": 300})

    assert coordinator.update_interval.total_seconds() == 7
