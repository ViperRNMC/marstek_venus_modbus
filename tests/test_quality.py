"""Quality-scale invariants for entities, categories and icons."""

from __future__ import annotations

import json
from pathlib import Path

from modbus_connection.mock import MockModbusConnection

from custom_components.marstek_modbus.binary_sensor import (
    descriptions as binary_descriptions,
)
from custom_components.marstek_modbus.button import descriptions as button_descriptions
from custom_components.marstek_modbus.const import MODELS
from custom_components.marstek_modbus.number import descriptions as number_descriptions
from custom_components.marstek_modbus.select import descriptions as select_descriptions
from custom_components.marstek_modbus.sensor import (
    HEALTH_STATUS_DESCRIPTION,
    LAST_SUCCESS_DESCRIPTION,
    descriptions as sensor_descriptions,
)
from custom_components.marstek_modbus.switch import descriptions as switch_descriptions
from custom_components.marstek_modbus.venus import VenusD, VenusEV3

INTEGRATION_ROOT = Path(__file__).parents[1] / "custom_components" / "marstek_modbus"


def _all_descriptions() -> list[object]:
    unit = MockModbusConnection().for_unit(1)
    descriptions: list[object] = []
    for model in (VenusEV3, VenusD):
        device = model(unit)
        descriptions.extend(sensor_descriptions(device))
        descriptions.extend(number_descriptions(device))
        descriptions.extend(binary_descriptions(device))
        descriptions.extend(select_descriptions(device))
        descriptions.extend(switch_descriptions(device))
        descriptions.extend(button_descriptions(device))
    return descriptions


def test_entities_do_not_override_icons() -> None:
    """Custom icons live in icons.json, not in entity descriptions."""
    assert all(description.icon is None for description in _all_descriptions())
    icons = json.loads((INTEGRATION_ROOT / "icons.json").read_text())
    assert icons["entity"]["sensor"]["inverter_state"]["default"] == "mdi:state-machine"
    assert icons["entity"]["switch"]["schedule_6_enabled"]["default"] == "mdi:power"


def test_icon_entries_match_descriptions() -> None:
    """Every icon key is a real entity key for its platform."""
    unit = MockModbusConnection().for_unit(1)
    keys: dict[str, set[str]] = {
        "sensor": {
            item.key
            for model in MODELS.values()
            for item in (
                *sensor_descriptions(model(unit)),
                LAST_SUCCESS_DESCRIPTION,
                HEALTH_STATUS_DESCRIPTION,
            )
        },
        "number": {
            item.key
            for model in MODELS.values()
            for item in number_descriptions(model(unit))
        },
        "binary_sensor": {
            item.key
            for model in MODELS.values()
            for item in binary_descriptions(model(unit))
        },
        "button": {
            item.key
            for model in MODELS.values()
            for item in button_descriptions(model(unit))
        },
        "switch": {
            item.key
            for model in MODELS.values()
            for item in switch_descriptions(model(unit))
        },
        "select": {
            item.key
            for model in MODELS.values()
            for item in select_descriptions(model(unit))
        },
    }
    icons = json.loads((INTEGRATION_ROOT / "icons.json").read_text())["entity"]
    for platform, entries in icons.items():
        assert set(entries) <= keys[platform], (platform, set(entries) - keys[platform])


def test_diagnostic_metadata_and_efficiency_are_diagnostic() -> None:
    """Identity, addresses and derived efficiency values are diagnostics."""
    unit = MockModbusConnection().for_unit(1)
    from custom_components.marstek_modbus.const import MODELS

    for model in MODELS.values():
        sensors = {item.key: item for item in sensor_descriptions(model(unit))}
        for key in ("device_name", "modbus_address", "sn_code"):
            if key in sensors:
                assert sensors[key].entity_category.name == "DIAGNOSTIC"

    venus_d = {item.key: item for item in sensor_descriptions(VenusD(unit))}
    assert venus_d["round_trip_efficiency_total"].entity_category.name == "DIAGNOSTIC"
    assert venus_d["conversion_efficiency"].entity_category.name == "DIAGNOSTIC"
