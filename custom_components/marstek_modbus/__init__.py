"""The Marstek Venus Modbus integration."""

from __future__ import annotations

import asyncio
from collections import defaultdict

from homeassistant.components.modbus import async_get_unit
from homeassistant.const import Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_registry import EventEntityRegistryUpdatedData
from homeassistant.helpers.event import async_track_entity_registry_updated_event
from modbus_connection import ModbusTcpParams

from . import binary_sensor, button, number, select, sensor, switch
from .const import DEFAULT_UNIT_ID, DEFAULT_UNIT_TIMEOUT, DOMAIN, MODELS
from .coordinator import MarstekConfigEntry, MarstekCoordinator
from .entity import required_fields
from .venus import VenusDevice

PLATFORMS = [
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.SELECT,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.BINARY_SENSOR,
]

_PLATFORM_DESCRIPTIONS = {
    Platform.BINARY_SENSOR: binary_sensor.descriptions,
    Platform.BUTTON: button.descriptions,
    Platform.NUMBER: number.descriptions,
    Platform.SELECT: select.descriptions,
    Platform.SENSOR: sensor.descriptions,
    Platform.SWITCH: switch.descriptions,
}


def _track_entity_enables(
    hass: HomeAssistant, entry: MarstekConfigEntry, device: VenusDevice
) -> None:
    """Reload when a disabled entity of this entry is enabled.

    The device is narrowed to the fields its enabled entities read at setup, so
    an entity that is disabled by default (the RS485 switch, schedule switches)
    would otherwise stay unreadable until a manual reload. Enabling one must
    reload instead. Any other registry edit (name, area, icon) is ignored.
    """
    registry = er.async_get(hass)
    tracked: set[str] = set()
    disabled: set[str] = set()
    for platform, descriptions in _PLATFORM_DESCRIPTIONS.items():
        for description in descriptions(device):
            entity_id = registry.async_get_entity_id(
                platform, DOMAIN, f"{entry.entry_id}_{description.key}"
            )
            if entity_id is None:
                continue
            tracked.add(entity_id)
            if registry.entities[entity_id].disabled_by is not None:
                disabled.add(entity_id)
    reload_task: asyncio.Task[bool] | None = None

    @callback
    def _async_entity_updated(event: Event[EventEntityRegistryUpdatedData]) -> None:
        nonlocal reload_task
        # The event carries the old values, so read the current entry.
        entity_id = event.data["entity_id"]
        if entity_id not in tracked:
            return
        if "disabled_by" not in event.data["changes"]:
            return
        if registry.entities[entity_id].disabled_by is not None:
            disabled.add(entity_id)
            return
        if entity_id not in disabled:
            return
        disabled.discard(entity_id)
        # Reload off the event so the platform can restore the entity; the new
        # setup re-reads its fields and the listener is rebuilt.
        if reload_task is None or reload_task.done():
            reload_task = hass.create_task(
                hass.config_entries.async_reload(entry.entry_id)
            )

    entry.async_on_unload(
        async_track_entity_registry_updated_event(
            hass, sorted(tracked), _async_entity_updated
        )
    )


async def async_setup_entry(hass: HomeAssistant, entry: MarstekConfigEntry) -> bool:
    """Set up a Marstek Venus battery from a config entry."""
    unit = async_get_unit(
        hass,
        entry,
        ModbusTcpParams(host=entry.data["host"], port=entry.data["port"]),
        entry.data.get("unit_id", DEFAULT_UNIT_ID),
    )
    unit.require_timeout(entry.data.get("unit_timeout", DEFAULT_UNIT_TIMEOUT))
    device = MODELS[model_name(entry.data.get("device_version"))](unit)
    if (spacing_ms := entry.data.get("message_wait_milliseconds")) is not None:
        unit.set_message_spacing(spacing_ms / 1000)

    polled = _async_restrict_to_enabled_entities(hass, entry, device)
    coordinator = MarstekCoordinator(
        hass,
        entry,
        device,
        fast=[name for name in device.FAST if name in polled],
        slow=[name for name in device.SLOW if name in polled],
    )
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Rebuild the device when a user enables a disabled-by-default entity; the
    # narrowed components would otherwise never read its registers.
    _track_entity_enables(hass, entry, device)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: MarstekConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


def model_name(device_version: str | None) -> str:
    """Return the model for an entry's device version.

    Older entries name E v1/v2 and E v3 "v1/v2" and "v3". Entries without a
    version predate E v3 and are E v1/v2.

    Raises ``ConfigEntryError`` for a version the integration does not know.
    """
    version = (device_version or "").strip().lower() or "e v1/v2"
    version = {"v1/v2": "e v1/v2", "v3": "e v3"}.get(version, version)
    for name in MODELS:
        if version == name.lower():
            return name
    raise ConfigEntryError(
        f"Unsupported device version {device_version!r}. Remove and re-add the"
        f" device with one of: {', '.join(MODELS)}"
    )


def _async_restrict_to_enabled_entities(
    hass: HomeAssistant, entry: MarstekConfigEntry, device: VenusDevice
) -> set[str]:
    """Narrow each sub-system to the fields enabled entities read.

    A disabled entity's registers are not read. Enabling an entity reloads the
    entry, which reads them from then on. Returns the sub-systems left with
    fields to read.
    """
    registry = er.async_get(hass)
    needed: defaultdict[str, set[str]] = defaultdict(set)
    for platform, descriptions in _PLATFORM_DESCRIPTIONS.items():
        for description in descriptions(device):
            entity_id = registry.async_get_entity_id(
                platform, DOMAIN, f"{entry.entry_id}_{description.key}"
            )
            if entity_id is None:
                enabled = description.entity_registry_enabled_default
            else:
                enabled = not registry.entities[entity_id].disabled
            if enabled:
                for component, field in required_fields(description):
                    needed[component].add(field)
    for name in (*device.FAST, *device.SLOW):
        if (component := getattr(device, name)) is not None and name in needed:
            component.restrict_fields(needed[name])
    return set(needed)
