"""Tests for the device-health repair issue on connection loss."""

from __future__ import annotations

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from modbus_connection import ModbusConnectionError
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
