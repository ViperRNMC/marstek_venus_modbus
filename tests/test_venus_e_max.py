"""Tests for the Venus E Max model profile."""

from __future__ import annotations

import pytest
from modbus_connection.mock import MockModbusConnection, MockModbusUnit

from custom_components.marstek_modbus.const import MODELS, SUPPORTED_VERSIONS
from custom_components.marstek_modbus.venus import VenusEmax, VenusEV3


@pytest.fixture(name="unit")
def unit_fixture() -> MockModbusUnit:
    """An in-memory Modbus unit."""
    return MockModbusConnection().for_unit(1)


def test_venus_e_max_uses_e_v3_register_layout() -> None:
    """E Max is a separately selectable model using observed E v3 registers."""
    assert "E Max" in SUPPORTED_VERSIONS
    assert MODELS["E Max"] is not MODELS["E v3"]
    assert issubclass(MODELS["E Max"], VenusEV3)


async def test_venus_e_max_uses_3600w_limits(unit: MockModbusUnit) -> None:
    """E Max exposes the observed 3600 W charge and discharge limits."""
    from custom_components.marstek_modbus.number import descriptions

    unit.holding[44002] = 3600
    unit.holding[44003] = 3600
    device = VenusEmax(unit)
    await device.async_poll(("control",))

    limits = {item.key: item for item in descriptions(device)}
    assert limits["max_charge_power"].native_max_value == 3600
    assert limits["max_discharge_power"].native_max_value == 3600
    assert device.control.max_charge_power == 3600
    assert device.control.max_discharge_power == 3600
