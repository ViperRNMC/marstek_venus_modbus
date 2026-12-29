"""Iteration 3 adversarial review: writable entities and their settle behavior.

Targets the write path as user-facing entities see it: a written value is shown
only until the device settles, a failed write must not pretend to succeed, a
write to a cooling-down sub-system skips only the readback, and enabling a
disabled number entity reloads and then accepts a write.
"""

from __future__ import annotations

import asyncio

import pytest
from homeassistant.helpers import entity_registry as er
from modbus_connection import ModbusError

from custom_components.marstek_modbus import (
    coordinator as coordinator_module,
    entity as entity_module,
)
from custom_components.marstek_modbus.const import DOMAIN

SELECT_ID = "select.marstek_user_work_mode"


def _select_entity(hass, entry_id: str, key: str):
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("select", DOMAIN, f"{entry_id}_{key}")
    assert entity_id is not None
    for platform in hass.data["entity_platform"][DOMAIN]:
        entities = platform.entities.values()
        if isinstance(entities, dict):
            entities = entities.values()
        for entity in entities:
            if entity.entity_id == entity_id:
                return entity
    raise AssertionError(f"entity {entity_id} not found")


async def test_written_value_reverts_to_device_after_settle(
    hass,
    setup_integration,
    unit,
    monkeypatch,
) -> None:
    """The written value is a temporary overlay, not the new device state."""
    entry = setup_integration
    coordinator = entry.runtime_data
    monkeypatch.setattr(coordinator_module, "POST_WRITE_REFRESH_SECONDS", 100.0)
    clock = [1000.0]
    monkeypatch.setattr(entity_module, "monotonic", lambda: clock[0])
    entity = _select_entity(hass, entry.entry_id, "user_work_mode")

    old_option = hass.states.get(SELECT_ID).state
    assert old_option is not None

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": SELECT_ID, "option": "trade_mode"},
        blocking=True,
    )
    assert hass.states.get(SELECT_ID).state == "trade_mode"

    # The device did not apply the write (or reverted); the overlay must hide
    # that only until it settles.
    unit.holding[43000] = 0  # manual

    clock[0] += 2.9
    coordinator._last_polled.clear()
    await coordinator._async_update_data()  # device now reads manual
    entity._handle_coordinator_update()
    assert entity.state == "trade_mode"  # overlay still wins before the settle

    clock[0] += 0.2
    entity._handle_coordinator_update()  # settle reached: show the device
    assert entity._written_at is None
    assert entity.state == "manual"


async def test_failed_write_does_not_show_written_value(
    hass,
    setup_integration,
    monkeypatch,
) -> None:
    """A rejected write leaves the entity on its previous value."""
    entry = setup_integration
    coordinator = entry.runtime_data
    old_option = hass.states.get(SELECT_ID).state

    async def failing_write(field: str, value: object) -> None:
        raise ModbusError("port busy")

    monkeypatch.setattr(coordinator.device.control, "write", failing_write)

    with pytest.raises(Exception, match="Error writing user_work_mode"):
        await hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": SELECT_ID, "option": "trade_mode"},
            blocking=True,
        )
    assert hass.states.get(SELECT_ID).state == old_option


async def test_write_while_control_is_cooling_skips_only_readback(
    hass,
    setup_integration,
    unit,
    monkeypatch,
) -> None:
    """A write during cooldown still lands; its readback does not hit the bus."""
    entry = setup_integration
    coordinator = entry.runtime_data
    monkeypatch.setattr(coordinator_module, "POST_WRITE_REFRESH_SECONDS", 0.05)
    polls: list[tuple[str, ...]] = []
    real_poll = coordinator.device.async_poll

    async def spy_poll(names, report=None):
        polls.append(tuple(names))
        return await real_poll(names, report=report)

    monkeypatch.setattr(coordinator.device, "async_poll", spy_poll)
    coordinator._unresponsive["control"] = float("inf")

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": SELECT_ID, "option": "trade_mode"},
        blocking=True,
    )
    assert unit.holding[43000] == 2

    await asyncio.sleep(0.2)
    assert ("control",) not in polls
    assert hass.states.get(SELECT_ID).state == "trade_mode"


async def test_enabling_disabled_number_entity_reloads_and_accepts_write(
    hass,
    setup_integration,
    unit,
) -> None:
    """Enabling a disabled number reloads and the write reaches the register."""
    entry = setup_integration
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        "number", DOMAIN, f"{entry.entry_id}_charge_to_soc"
    )
    assert entity_id is not None
    assert registry.entities[entity_id].disabled_by is not None

    registry.async_update_entity(entity_id, disabled_by=None)
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    assert hass.states.get(entity_id) is not None
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": entity_id, "value": 50},
        blocking=True,
    )
    assert unit.holding[42011] == 50
