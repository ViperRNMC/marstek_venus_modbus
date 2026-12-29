"""Iteration 2 adversarial review: enabling a disabled entity must take effect.

The device is narrowed to the fields its enabled entities read at setup, so an
entity that is disabled by default (the RS485 switch, schedule switches) only
works after a reload. Enabling it in the entity registry used to leave it
disabled/absent until a manual reload, even though the restriction helper
documented that enabling reloads the entry.
"""

from __future__ import annotations

from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_registry import RegistryEntryDisabler

from custom_components.marstek_modbus.const import DOMAIN


async def test_enabling_disabled_switch_reloads_and_restores_field(
    hass,
    setup_integration,
) -> None:
    """Enabling the RS485 switch reloads the entry and exposes its register."""
    entry = setup_integration
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        "switch", DOMAIN, f"{entry.entry_id}_rs485_control_mode"
    )
    assert entity_id is not None
    assert registry.entities[entity_id].disabled_by is not None

    registry.async_update_entity(entity_id, disabled_by=None)
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    coordinator = entry.runtime_data
    assert "rs485_control_mode" in coordinator.device.control.resolved_fields
    assert hass.states.get(entity_id) is not None


async def test_re_enabling_after_disable_does_not_loop(
    hass,
    setup_integration,
    monkeypatch,
) -> None:
    """Disabling and re-enabling an entity reloads exactly once per enable."""
    entry = setup_integration
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        "switch", DOMAIN, f"{entry.entry_id}_rs485_control_mode"
    )
    assert entity_id is not None

    reloads: list[str] = []
    original_reload = hass.config_entries.async_reload

    async def counting_reload(entry_id: str) -> bool:
        reloads.append(entry_id)
        return await original_reload(entry_id)

    monkeypatch.setattr(hass.config_entries, "async_reload", counting_reload)

    registry.async_update_entity(entity_id, disabled_by=None)
    await hass.async_block_till_done()
    await hass.async_block_till_done()
    assert reloads == [entry.entry_id]

    registry.async_update_entity(entity_id, disabled_by=RegistryEntryDisabler.USER)
    await hass.async_block_till_done()
    registry.async_update_entity(entity_id, disabled_by=None)
    await hass.async_block_till_done()
    await hass.async_block_till_done()
    assert reloads == [entry.entry_id, entry.entry_id]
