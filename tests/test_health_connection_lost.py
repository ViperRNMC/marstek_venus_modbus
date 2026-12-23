"""Tests for the device-health repair issue on connection loss."""

from __future__ import annotations

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from modbus_connection import ModbusConnectionError
import pytest
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.marstek_modbus.const import DOMAIN
from custom_components.marstek_modbus.coordinator import CONNECTION_LOST_ISSUE_KEY
from modbus_connection.mock import MockModbusUnit


def issue_id(entry: MockConfigEntry) -> str:
    return f"{entry.entry_id}_{CONNECTION_LOST_ISSUE_KEY}"


async def test_connection_loss_creates_health_issue(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
    caplog,
) -> None:
    """A failed poll opens the connection-lost repair issue."""
    entry = setup_integration
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id(entry)) is None

    unit.fail_requests(ModbusConnectionError())
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id(entry))
    assert issue is not None
    assert "Cannot reach the battery" in caplog.text


async def test_connection_loss_issue_clears_on_recovery(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
) -> None:
    """The issue disappears once the battery answers again."""
    entry = setup_integration

    unit.fail_requests(ModbusConnectionError())
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id(entry)) is not None

    unit.fail_requests(None)
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id(entry)) is None


async def test_recovery_after_failure_clears_entities(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
) -> None:
    """Entities return to a real state after the battery recovers."""
    entry = setup_integration
    unit.fail_requests(ModbusConnectionError())
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    unit.fail_requests(None)
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_battery_power"
    )
    assert hass.states.get(entity_id).state != STATE_UNAVAILABLE


async def test_reconnect_probe_runs_and_reports_failure(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A first-read timeout with a dead battery opens the repair issue."""
    from unittest.mock import AsyncMock

    from homeassistant.helpers import issue_registry as ir
    from modbus_connection import ModbusTimeoutError

    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    poll = AsyncMock(side_effect=[ModbusTimeoutError("response timeout")])
    disconnect = AsyncMock()
    probe = AsyncMock(side_effect=ModbusTimeoutError("probe timeout"))
    monkeypatch.setattr(coordinator.device, "async_poll", poll)
    monkeypatch.setattr(unit, "disconnect", disconnect)
    monkeypatch.setattr(coordinator.device.battery, "async_update", probe)

    with pytest.raises(UpdateFailed, match="after reconnect"):
        await coordinator._async_update_data()

    disconnect.assert_awaited_once()
    assert probe.await_count == 3
    assert ir.async_get(hass).async_get_issue(
        DOMAIN, f"{setup_integration.entry_id}_{CONNECTION_LOST_ISSUE_KEY}"
    ) is not None


async def test_reconnect_probe_succeeds_after_failures_and_recovers(
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A battery that comes back after a few probe failures recovers the poll."""
    from unittest.mock import AsyncMock

    from modbus_connection import ModbusTimeoutError
    from modbus_connection.model import UpdateReport

    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    poll = AsyncMock(
        side_effect=[
            ModbusTimeoutError("response timeout"),
            UpdateReport(updated={"battery"}),
        ]
    )
    disconnect = AsyncMock()
    probe = AsyncMock(
        side_effect=[
            ModbusTimeoutError("probe timeout"),
            ModbusTimeoutError("probe timeout 2"),
            None,
        ]
    )
    monkeypatch.setattr(coordinator.device, "async_poll", poll)
    monkeypatch.setattr(unit, "disconnect", disconnect)
    monkeypatch.setattr(coordinator.device.battery, "async_update", probe)

    await coordinator._async_update_data()

    assert poll.await_count == 2
    assert probe.await_count == 3
    assert coordinator.failed == set()
