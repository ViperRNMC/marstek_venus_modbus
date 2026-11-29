"""Tests for following the readings a write moves until they settle."""

from __future__ import annotations

from datetime import timedelta

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from modbus_connection import ModbusTimeoutError
from modbus_connection.mock import MockModbusUnit
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed_exact,
)

from custom_components.marstek_modbus.const import DOMAIN
from custom_components.marstek_modbus.coordinator import TRACK_BUDGET_SECONDS

AC_POWER = 30006
SET_DISCHARGE_POWER = 42021

# Entities these tests write, all disabled by default.
WRITABLE = (
    ("number", "set_discharge_power"),
    ("select", "force_mode"),
    ("switch", "rs485_control_mode"),
)


def u16(value: int) -> int:
    """A signed value as the register word the battery sends."""
    return value & 0xFFFF


@pytest.fixture(name="config_entry")
def config_entry_fixture(hass: HomeAssistant) -> MockConfigEntry:
    """An entry with the writable entities on, and scans too slow to interfere."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Marstek",
        data={
            CONF_HOST: "192.168.1.50",
            CONF_PORT: 502,
            "unit_id": 1,
            "device_version": "E v3",
        },
        options={"high": 60, "low": 120},
    )
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    for platform, key in WRITABLE:
        registry.async_get_or_create(
            platform, DOMAIN, f"{entry.entry_id}_{key}", config_entry=entry
        )
    return entry


def entity_id(
    hass: HomeAssistant, entry: MockConfigEntry, platform: str, key: str
) -> str:
    found = er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"{entry.entry_id}_{key}"
    )
    assert found is not None, key
    return found


def state(hass: HomeAssistant, entry: MockConfigEntry, platform: str, key: str) -> str:
    return hass.states.get(entity_id(hass, entry, platform, key)).state


def grid_reads(unit: MockModbusUnit) -> int:
    """How often ac_power was read."""
    return sum(event.address == AC_POWER for event in unit.read_events)


async def advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float
) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed_exact(hass)
    await hass.async_block_till_done()


async def set_discharge_power(
    hass: HomeAssistant, entry: MockConfigEntry, value: float
) -> None:
    await hass.services.async_call(
        "number",
        "set_value",
        {
            "entity_id": entity_id(hass, entry, "number", "set_discharge_power"),
            "value": value,
        },
        blocking=True,
    )


async def test_write_follows_power_until_it_settles(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
) -> None:
    """The sensor follows the ramp, then the reads stop once it holds steady."""
    entry = setup_integration
    unit.read_events.clear()
    await set_discharge_power(hass, entry, 800)

    await advance(hass, freezer, 0.5)
    assert grid_reads(unit) == 0  # the inverter has not moved yet

    for watts in (400, 700, 790, 800):
        unit.holding[AC_POWER] = u16(watts)
        await advance(hass, freezer, 0.5)
        assert state(hass, entry, "sensor", "ac_power") == str(watts)

    # Steady at 800 W: settled once it has held for the stable window.
    for _ in range(6):
        await advance(hass, freezer, 0.5)
    reads = grid_reads(unit)
    await advance(hass, freezer, 5)
    assert grid_reads(unit) == reads


async def test_rewriting_the_reported_value_reads_nothing_extra(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    config_entry: MockConfigEntry,
    mock_get_unit: None,
    unit: MockModbusUnit,
) -> None:
    """An automation rewriting the current setpoint moves nothing to follow."""
    unit.holding[SET_DISCHARGE_POWER] = 800
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    entry = config_entry
    unit.read_events.clear()

    await set_discharge_power(hass, entry, 800)
    await advance(hass, freezer, 5)

    assert grid_reads(unit) == 0


@pytest.mark.parametrize(
    ("platform", "service", "key", "data"),
    [
        ("select", "select_option", "force_mode", {"option": "discharge"}),
        ("select", "select_option", "user_work_mode", {"option": "manual"}),
        ("switch", "turn_on", "rs485_control_mode", {}),
    ],
)
async def test_mode_writes_follow_power(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
    platform: str,
    service: str,
    key: str,
    data: dict,
) -> None:
    """Switching force mode, work mode or RS485 control moves the power too."""
    entry = setup_integration
    unit.read_events.clear()

    await hass.services.async_call(
        platform,
        service,
        {"entity_id": entity_id(hass, entry, platform, key), **data},
        blocking=True,
    )
    unit.holding[AC_POWER] = u16(600)
    await advance(hass, freezer, 1)

    assert grid_reads(unit) == 1
    assert state(hass, entry, "sensor", "ac_power") == "600"


async def test_written_value_holds_until_read_back(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
) -> None:
    """A power update between the settle time and the readback keeps the write.

    The control sub-system is read back after 3.5s. Until then its cached
    setpoint is the one from before the write, so a power read landing just
    after the 3s settle time must not bring that old value back.
    """
    entry = setup_integration
    assert float(state(hass, entry, "number", "set_discharge_power")) == 0
    await set_discharge_power(hass, entry, 800)

    # Keep the power moving, so a power read lands at 3.0s, before the readback.
    for watts in range(100, 700, 100):
        unit.holding[AC_POWER] = u16(watts)
        await advance(hass, freezer, 0.5)
        assert float(state(hass, entry, "number", "set_discharge_power")) == 800

    await advance(hass, freezer, 0.5)  # 3.5s: the control readback
    assert float(state(hass, entry, "number", "set_discharge_power")) == 800


async def test_following_gives_up_after_the_budget(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
) -> None:
    """Readings that never settle are followed for the budget, then left to the scan."""
    entry = setup_integration
    unit.read_events.clear()
    await set_discharge_power(hass, entry, 800)

    elapsed, watts = 0.0, 0
    while elapsed < TRACK_BUDGET_SECONDS + 1:
        watts = 300 if watts != 300 else 900  # never holds steady
        unit.holding[AC_POWER] = u16(watts)
        await advance(hass, freezer, 0.5)
        elapsed += 0.5
    reads = grid_reads(unit)

    await advance(hass, freezer, 5)
    assert grid_reads(unit) == reads
    assert reads <= TRACK_BUDGET_SECONDS / 0.5 + 1


async def test_newer_write_takes_over(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
) -> None:
    """Writes in quick succession are followed once, from the latest."""
    entry = setup_integration
    unit.read_events.clear()

    await set_discharge_power(hass, entry, 300)
    await advance(hass, freezer, 0.5)
    await set_discharge_power(hass, entry, 600)
    await advance(hass, freezer, 0.5)
    await set_discharge_power(hass, entry, 900)

    # Neither earlier run read: each was cancelled before its first read.
    assert grid_reads(unit) == 0
    await advance(hass, freezer, 0.8)
    assert grid_reads(unit) == 1


async def test_read_error_stops_following(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
) -> None:
    """A link that stops answering leaves the readings to the regular scan."""
    entry = setup_integration
    unit.read_events.clear()
    unit.fail_read(AC_POWER, ModbusTimeoutError("response timeout"))

    await set_discharge_power(hass, entry, 800)
    await advance(hass, freezer, 1)
    reads = grid_reads(unit)
    await advance(hass, freezer, 5)

    assert grid_reads(unit) == reads


async def test_writing_back_before_the_readback_is_followed(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
) -> None:
    """Restoring the old setpoint before it was read back is still a change.

    Until the control sub-system is read back, its cache holds the setpoint
    from before the first write, so writing that value again must not pass for
    rewriting the current one.
    """
    entry = setup_integration
    await set_discharge_power(hass, entry, 800)
    unit.holding[AC_POWER] = u16(800)
    for _ in range(6):  # moves, then holds 800 W until it settles at 2.75s
        await advance(hass, freezer, 0.5)

    unit.read_events.clear()
    await set_discharge_power(hass, entry, 0)  # 3.0s: before the 3.5s readback
    await advance(hass, freezer, 1)

    assert grid_reads(unit) >= 1
