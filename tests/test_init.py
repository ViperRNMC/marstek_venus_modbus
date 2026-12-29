"""Tests for the Home Assistant layer."""

from __future__ import annotations

import logging
import socket
import threading
from contextlib import asynccontextmanager
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import UpdateFailed
from modbus_connection import (
    IllegalDataAddressError,
    ModbusConnectionError,
    ModbusTimeoutError,
)
from modbus_connection.mock import MockModbusUnit, WriteEvent
from modbus_connection.model import UpdateReport
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.marstek_modbus import config_flow as config_flow_module
from custom_components.marstek_modbus.config_flow import async_resolve_host
from custom_components.marstek_modbus.const import (
    DEFAULT_UNIT_TIMEOUT,
    DOMAIN,
)
from custom_components.marstek_modbus.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.marstek_modbus.number import NUMBERS as NUMBER_DESCRIPTIONS


def entity_id(
    hass: HomeAssistant, entry: MockConfigEntry, platform: str, key: str
) -> str:
    """Look an entity up by the unique id the integration gives it."""
    found = er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"{entry.entry_id}_{key}"
    )
    assert found is not None, key
    return found


def state(hass: HomeAssistant, entry: MockConfigEntry, platform: str, key: str) -> str:
    """The state of an entity, by its key."""
    entity_state = hass.states.get(entity_id(hass, entry, platform, key))
    assert entity_state is not None, key
    return entity_state.state


async def test_sets_up_and_polls(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """The first poll backs register and calculated entities."""
    entry = setup_integration
    assert entry.state is ConfigEntryState.LOADED

    assert state(hass, entry, "sensor", "battery_power") == "-200"
    assert state(hass, entry, "sensor", "battery_voltage") == "53.12"
    assert state(hass, entry, "sensor", "battery_soc") == "55.0"
    assert state(hass, entry, "sensor", "device_name") == "VENUS"
    assert state(hass, entry, "sensor", "inverter_state") == "Charge"
    assert state(hass, entry, "sensor", "firmware_version") == "V147.6.117.112"
    assert state(hass, entry, "sensor", "stored_energy") == "2.82"
    assert state(hass, entry, "sensor", "round_trip_efficiency_total") == "83.3"
    assert state(hass, entry, "select", "user_work_mode") == "anti_feed"
    assert state(hass, entry, "switch", "backup_function") == STATE_ON
    assert state(hass, entry, "binary_sensor", "modbus_connection") == STATE_ON


async def test_disabled_entities_are_not_read(
    hass: HomeAssistant, setup_integration: MockConfigEntry, unit: MockModbusUnit
) -> None:
    """Registers behind disabled entities stay off the wire.

    The firmware version still reads the version registers, although their
    own entities are disabled.
    """
    read = {event.address for event in unit.read_events}

    assert 34018 not in read  # cell voltages, disabled by default
    assert 43100 not in read  # schedules, disabled by default
    assert 30200 in read  # versions, for the firmware version


async def test_enabling_an_entity_reads_its_register(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_get_unit: None,
    unit: MockModbusUnit,
) -> None:
    """An entity enabled in the registry is polled from the next setup on."""
    er.async_get(hass).async_get_or_create(
        "sensor",
        DOMAIN,
        f"{config_entry.entry_id}_battery_1_cell_2_voltage",
        config_entry=config_entry,
    )
    unit.holding[34019] = 3302

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert state(hass, config_entry, "sensor", "battery_1_cell_2_voltage") == "3.302"
    assert (34019, 1) in {(event.address, event.count) for event in unit.read_events}


async def test_calculated_offgrid_current_enables_source_registers(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_get_unit: None,
    unit: MockModbusUnit,
) -> None:
    """Enabling a calculated entity restricts its source fields, not the property."""
    er.async_get(hass).async_get_or_create(
        "sensor",
        DOMAIN,
        f"{config_entry.entry_id}_ac_offgrid_current",
        config_entry=config_entry,
        disabled_by=None,
    )
    unit.holding[32300] = 2300
    unit.holding[32302] = 460

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert state(hass, config_entry, "sensor", "ac_offgrid_current") == "2.0"


async def test_charge_to_soc_number_stays_at_safe_minimum(
    setup_integration: MockConfigEntry,
) -> None:
    """The charge target entity does not advertise values below 12 percent."""
    description = next(
        description
        for description in NUMBER_DESCRIPTIONS
        if description.key == "charge_to_soc"
    )
    assert description.native_min_value == 12


async def test_host_resolution_runs_in_executor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Hostname lookup is not executed in the event-loop thread."""
    executor_threads: list[int] = []

    def resolve(_host: str) -> str:
        executor_threads.append(threading.get_ident())
        return "192.0.2.10"

    monkeypatch.setattr(socket, "gethostbyname", resolve)

    resolved = await async_resolve_host("battery.example")

    assert resolved == "192.0.2.10"
    assert executor_threads
    assert executor_threads[0] != threading.get_ident()


async def test_select_writes_and_holds_the_written_option(
    hass: HomeAssistant, setup_integration: MockConfigEntry, unit: MockModbusUnit
) -> None:
    """A write shows at once, before the device reports it back."""
    events: list[WriteEvent] = []
    unit.on_write(events.append)
    select_entity = entity_id(hass, setup_integration, "select", "user_work_mode")

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": select_entity, "option": "trade_mode"},
        blocking=True,
    )

    assert [(event.address, event.values) for event in events] == [(43000, [2])]
    assert hass.states.get(select_entity).state == "trade_mode"


@pytest.mark.parametrize("other_control_write", [False, True])
async def test_rs485_write_warns_when_readback_differs(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    config_entry: MockConfigEntry,
    mock_get_unit: None,
    unit: MockModbusUnit,
    caplog: pytest.LogCaptureFixture,
    other_control_write: bool,
) -> None:
    """An acknowledged write can still be ignored by the battery."""
    caplog.set_level(logging.WARNING)
    er.async_get(hass).async_get_or_create(
        "switch",
        DOMAIN,
        f"{config_entry.entry_id}_rs485_control_mode",
        config_entry=config_entry,
    )
    unit.holding[42000] = 21947
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": entity_id(hass, config_entry, "switch", "rs485_control_mode")},
        blocking=True,
    )
    if other_control_write:
        await config_entry.runtime_data.async_write("control", "backup_function", 1)
    unit.holding[42000] = 21947
    freezer.tick(timedelta(seconds=4))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert "RS485 control mode" in caplog.text
    assert "21930" in caplog.text
    assert "21947" in caplog.text


@pytest.mark.parametrize(
    "scenario", ["accepted", "read_failed", "read_rejected", "superseded"]
)
async def test_rs485_write_does_not_warn_without_a_mismatch(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    config_entry: MockConfigEntry,
    mock_get_unit: None,
    unit: MockModbusUnit,
    caplog: pytest.LogCaptureFixture,
    scenario: str,
) -> None:
    """Only a successful readback of a different value signals a mismatch."""
    caplog.set_level(logging.DEBUG)
    er.async_get(hass).async_get_or_create(
        "switch",
        DOMAIN,
        f"{config_entry.entry_id}_rs485_control_mode",
        config_entry=config_entry,
    )
    unit.holding[42000] = 21947
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    switch_entity = entity_id(hass, config_entry, "switch", "rs485_control_mode")
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": switch_entity}, blocking=True
    )
    if scenario == "read_failed":
        unit.fail_read(42000, ModbusTimeoutError("response timeout"))
    elif scenario == "read_rejected":
        unit.fail_read(42000, IllegalDataAddressError())
    elif scenario == "superseded":
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": switch_entity}, blocking=True
        )

    freezer.tick(timedelta(seconds=4))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert "RS485 control mode readback" not in caplog.text
    if scenario == "read_failed":
        assert "Reading control back after a write failed" in caplog.text
    elif scenario == "read_rejected":
        assert "control" in config_entry.runtime_data.failed
    else:
        assert state(hass, config_entry, "switch", "rs485_control_mode") == (
            "off" if scenario == "superseded" else "on"
        )


async def test_failing_sub_system_marks_only_its_entities(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
) -> None:
    """A sub-system the firmware refuses takes only its own entities down."""
    entry = setup_integration
    unit.fail_read(35100, IllegalDataAddressError())

    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert state(hass, entry, "sensor", "inverter_state") == STATE_UNAVAILABLE
    assert state(hass, entry, "sensor", "battery_power") == "-200"


async def test_total_recovers_from_one_too_high_read(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
) -> None:
    """A lifetime counter recovers after an isolated spike."""
    entry = setup_integration
    unit.holding[33000] = [0x0001, 0xD4C0, 0x0001, 0x86A0]
    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    unit.holding[33000] = [750000 >> 16, 750000 & 0xFFFF, 0x0001, 0x86A0]
    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    for hundredths in (120010, 120050, 120100):
        unit.holding[33000] = [hundredths >> 16, hundredths & 0xFFFF, 0x0001, 0x86A0]
        freezer.tick(timedelta(seconds=60))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert state(hass, entry, "sensor", "total_charging_energy") == "1201.0"


async def test_later_component_timeout_preserves_successful_reads(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A timeout after an answer only makes the failed component unavailable."""
    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    coordinator._consecutive_timeout_ticks = 1
    disconnect = AsyncMock()
    monkeypatch.setattr(unit, "disconnect", disconnect)
    unit.fail_read(35100, ModbusTimeoutError("response timeout"))

    await coordinator.async_refresh()

    disconnect.assert_not_awaited()
    assert coordinator.last_update_success
    assert "inverter" in coordinator.failed
    assert "battery" not in coordinator.failed
    assert (
        state(hass, setup_integration, "sensor", "inverter_state") == STATE_UNAVAILABLE
    )
    assert state(hass, setup_integration, "sensor", "battery_power") == "-200"


async def test_timeout_cluster_retries_failed_components_once(
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cluster of timeouts retries the failed components once without reconnecting."""
    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    coordinator._consecutive_timeout_ticks = 1
    coordinator._last_timeout_recovery = None
    first_report = UpdateReport(
        updated={"battery", "grid"},
        failed={
            "identity": ModbusTimeoutError("identity timeout"),
            "versions": ModbusTimeoutError("versions timeout"),
            "control": ModbusTimeoutError("control timeout"),
            "inverter": ModbusTimeoutError("inverter timeout"),
        },
    )

    async def poll(names, *, report=None):
        if report is None:
            return first_report
        assert tuple(names) == ("identity", "versions", "control", "inverter")
        assert report is first_report
        # Model modbus_connection.Device.async_poll: it adds to the report it
        # is given but never removes an earlier failure, so the coordinator
        # has to reconcile the retried names instead of trusting the merge.
        report.updated.update({"identity", "control", "inverter"})
        report.failed["versions"] = ModbusTimeoutError("versions retry timeout")
        return report

    async_poll = AsyncMock(side_effect=poll)
    disconnect = AsyncMock()
    monkeypatch.setattr(coordinator.device, "async_poll", async_poll)
    monkeypatch.setattr(unit, "disconnect", disconnect)

    await coordinator._async_update_data()

    disconnect.assert_not_awaited()
    assert async_poll.await_count == 2
    assert async_poll.await_args_list[1].args[0] == (
        "identity",
        "versions",
        "control",
        "inverter",
    )
    assert async_poll.await_args_list[1].kwargs["report"] is first_report
    assert first_report.updated == {
        "battery",
        "grid",
        "identity",
        "control",
        "inverter",
    }
    assert set(first_report.failed) == {"versions"}
    assert coordinator.failed == {"versions"}


async def test_cluster_retry_connection_error_preserves_partial_report(
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed retry must not discard subsystem reads that already succeeded."""
    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    coordinator._consecutive_timeout_ticks = 1
    coordinator._last_timeout_recovery = None
    report = UpdateReport(
        updated={"battery", "grid"},
        failed={
            "identity": ModbusTimeoutError("identity timeout"),
            "versions": ModbusTimeoutError("versions timeout"),
            "control": ModbusTimeoutError("control timeout"),
        },
    )
    poll = AsyncMock(side_effect=[report, ModbusConnectionError("reconnect failed")])
    disconnect = AsyncMock()
    monkeypatch.setattr(coordinator.device, "async_poll", poll)
    monkeypatch.setattr(unit, "disconnect", disconnect)

    await coordinator._async_update_data()

    disconnect.assert_not_awaited()
    assert poll.await_count == 2
    assert coordinator.failed == {"identity", "versions", "control"}


async def test_timeout_cluster_recovery_respects_cooldown(
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Repeated timeout clusters do not reconnect on every polling tick."""
    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    coordinator._consecutive_timeout_ticks = 1
    coordinator._last_timeout_recovery = 100.0
    monkeypatch.setattr(
        "custom_components.marstek_modbus.coordinator.monotonic", lambda: 100.0
    )
    poll = AsyncMock(
        return_value=UpdateReport(
            updated={"battery"},
            failed={
                "identity": ModbusTimeoutError("identity timeout"),
                "versions": ModbusTimeoutError("versions timeout"),
                "control": ModbusTimeoutError("control timeout"),
            },
        )
    )
    disconnect = AsyncMock()
    monkeypatch.setattr(coordinator.device, "async_poll", poll)
    monkeypatch.setattr(unit, "disconnect", disconnect)

    await coordinator._async_update_data()

    assert poll.await_count == 2
    disconnect.assert_not_awaited()


async def test_totals_hold_while_the_battery_is_away(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
) -> None:
    """Energy totals keep their value when the battery does not answer."""
    entry = setup_integration
    unit.fail_requests(ModbusConnectionError())

    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert state(hass, entry, "sensor", "battery_power") == STATE_UNAVAILABLE
    assert state(hass, entry, "sensor", "total_charging_energy") == "1200.0"
    assert state(hass, entry, "binary_sensor", "modbus_connection") == "off"


async def test_first_read_timeout_polls_rest_once(
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A timeout before any response moves the first sub-system behind the rest.

    The follow-up poll covers only the remaining sub-systems; the first one is
    recorded as failed rather than re-polled, so the tick does not double its
    worst-case latency.
    """
    from unittest.mock import call

    from modbus_connection import ModbusTimeoutError
    from modbus_connection.model import UpdateReport

    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    coordinator._consecutive_timeout_ticks = 1
    disconnect = AsyncMock()

    async def fake_poll(names, report=None):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ModbusTimeoutError("response timeout")
        return UpdateReport(
            updated=set(names),
            failed={"battery": ModbusTimeoutError("response timeout")},
        )

    calls = 0
    poll = AsyncMock(side_effect=fake_poll)
    monkeypatch.setattr(unit, "disconnect", disconnect)
    monkeypatch.setattr(coordinator.device, "async_poll", poll)

    await coordinator._async_update_data()

    disconnect.assert_not_awaited()
    assert poll.await_count == 2
    assert poll.await_args_list[0] == call(list(coordinator.polled))
    assert poll.await_args_list[1] == call(list(coordinator.polled[1:]))
    assert coordinator.failed == {"battery"}


async def test_first_timeout_with_rest_healthy_does_not_disconnect(
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A first-component timeout with a healthy rest must not drop the link."""
    from modbus_connection import ModbusTimeoutError
    from modbus_connection.model import UpdateReport

    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    disconnect = AsyncMock()
    calls = 0

    async def fake_poll(names, report=None):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ModbusTimeoutError("response timeout")
        return UpdateReport(
            updated=set(names),
            failed={"battery": ModbusTimeoutError("response timeout")},
        )

    monkeypatch.setattr(unit, "disconnect", disconnect)
    monkeypatch.setattr(coordinator.device, "async_poll", fake_poll)

    await coordinator._async_update_data()

    disconnect.assert_not_awaited()
    assert calls >= 2
    assert coordinator.failed == {"battery"}


async def test_timeout_recovery_is_bounded_and_cooled_down(
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed retry is not repeated until the recovery cooldown expires."""
    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    coordinator._consecutive_timeout_ticks = 1
    disconnect = AsyncMock()
    poll = AsyncMock(
        side_effect=[
            ModbusTimeoutError("first timeout"),
            ModbusTimeoutError("retry timeout"),
            ModbusTimeoutError("cooldown timeout"),
            ModbusTimeoutError("cooldown timeout"),
        ]
    )
    monkeypatch.setattr(unit, "disconnect", disconnect)
    monkeypatch.setattr(coordinator.device, "async_poll", poll)

    with pytest.raises(UpdateFailed, match="after reconnect"):
        await coordinator._async_update_data()
    with pytest.raises(UpdateFailed, match="cooldown timeout"):
        await coordinator._async_update_data()

    disconnect.assert_awaited_once()
    # First tick: full, rest, then the post-reconnect full poll. Second tick:
    # the full poll is inside the recovery cooldown and does not reorder/rest.
    assert poll.await_count == 4


async def test_total_ignores_a_drop(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
) -> None:
    """A lifetime counter that reads lower than before is a firmware glitch."""
    entry = setup_integration
    unit.holding[33000] = [0x0000, 0x2EE0, 0x0001, 0x86A0]  # a tenth of before

    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert state(hass, entry, "sensor", "total_charging_energy") == "1200.0"


async def test_slow_sub_systems_wait_for_their_interval(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
) -> None:
    """The energy counters are read on the low interval only."""
    unit.read_events.clear()

    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert 33000 not in {event.address for event in unit.read_events}

    freezer.tick(timedelta(seconds=50))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert 33000 in {event.address for event in unit.read_events}


async def test_unreachable_battery_defers_setup(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_get_unit: None,
    unit: MockModbusUnit,
) -> None:
    """A battery that does not answer leaves the entry retrying."""
    unit.fail_requests(ModbusConnectionError())

    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize("device_version", ["v3"])
async def test_legacy_device_version(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Entries from before the model rename still set up."""
    assert setup_integration.state is ConfigEntryState.LOADED
    assert state(hass, setup_integration, "sensor", "battery_soc") == "55.0"


@pytest.mark.parametrize("device_version", ["Z"])
async def test_unknown_device_version(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_get_unit: None
) -> None:
    """An unknown model fails setup instead of guessing a register map."""
    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_ERROR


async def test_polling_options_apply_at_once(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """The options flow changes the poll interval of the running entry."""
    result = await hass.config_entries.options.async_init(setup_integration.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "polling"}
    )
    await hass.config_entries.options.async_configure(
        result["flow_id"], {"high": 5, "low": 30}
    )

    assert setup_integration.runtime_data.update_interval == timedelta(seconds=5)


async def test_connection_options_correct_device_model(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An existing entry can switch from E v1/v2 to E v3 without re-adding it."""
    hass.config_entries.async_update_entry(
        setup_integration,
        data={**setup_integration.data, "device_version": "E v1/v2"},
    )
    monkeypatch.setattr(
        config_flow_module,
        "async_test_modbus_connection",
        AsyncMock(return_value=None),
    )

    result = await hass.config_entries.options.async_init(setup_integration.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "connection"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "host": "192.168.1.50",
            "port": 502,
            "unit_id": 1,
            "device_version": "E v3",
        },
    )

    assert setup_integration.data["device_version"] == "E v3"


async def test_reauth_updates_device_version(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
) -> None:
    """Reauth updates the model and aborts instead of creating a new entry."""
    result = await hass.config_entries.flow.async_init(
        handler=DOMAIN,
        context={"source": "reauth", "entry_id": setup_integration.entry_id},
    )
    assert result["step_id"] == "reauth"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"device_version": "A"}
    )

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert setup_integration.data["device_version"] == "A"


async def test_reauth_schedules_reload(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reauth updates the entry and schedules a reload instead of leaving it stale."""
    scheduled: list[str] = []
    original = hass.config_entries.async_schedule_reload

    def spy(entry_id: str):
        scheduled.append(entry_id)
        return original(entry_id)

    monkeypatch.setattr(hass.config_entries, "async_schedule_reload", spy)

    result = await hass.config_entries.flow.async_init(
        handler=DOMAIN,
        context={"source": "reauth", "entry_id": setup_integration.entry_id},
    )
    assert result["step_id"] == "reauth"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"device_version": "A"}
    )

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert setup_integration.data["device_version"] == "A"
    assert setup_integration.entry_id in scheduled


async def test_default_unit_timeout_is_45(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An entry without timeout options uses the default 45s unit timeout."""
    requested: list[float] = []
    original = unit.require_timeout

    def spy(timeout: float) -> None:
        requested.append(timeout)
        original(timeout)

    monkeypatch.setattr(unit, "require_timeout", spy)
    await hass.config_entries.async_unload(setup_integration.entry_id)
    assert await hass.config_entries.async_setup(setup_integration.entry_id)
    await hass.async_block_till_done()

    assert requested == [DEFAULT_UNIT_TIMEOUT]
    assert not hasattr(setup_integration.runtime_data, "poll_timeout")


async def test_options_connection_updates_timeouts_and_reloads(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The options connection step saves both timeouts and applies them."""
    requested: list[float] = []
    original = unit.require_timeout

    def spy(timeout: float) -> None:
        requested.append(timeout)
        original(timeout)

    monkeypatch.setattr(unit, "require_timeout", spy)

    async def fake_test(
        hass_: HomeAssistant,
        host: str,
        port: int,
        unit_id: int = 1,
        timeout: float = DEFAULT_UNIT_TIMEOUT,
    ) -> str | None:
        requested.append(timeout)
        return None

    monkeypatch.setattr(config_flow_module, "async_test_modbus_connection", fake_test)

    result = await hass.config_entries.options.async_init(setup_integration.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "connection"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "host": "192.168.1.50",
            "port": 502,
            "unit_id": 1,
            "unit_timeout": 90,
            "device_version": "E v3",
        },
    )
    await hass.async_block_till_done()

    assert setup_integration.data["unit_timeout"] == 90
    assert "poll_timeout" not in setup_integration.data
    assert 90 in requested
    assert not hasattr(setup_integration.runtime_data, "poll_timeout")


async def test_unload(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """The entry unloads cleanly."""
    assert await hass.config_entries.async_unload(setup_integration.entry_id)
    assert setup_integration.state is ConfigEntryState.NOT_LOADED


async def test_diagnostics_leave_out_the_mac_address(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_get_unit: None,
    unit: MockModbusUnit,
) -> None:
    """Diagnostics carry the raw registers, without the battery's identity."""
    er.async_get(hass).async_get_or_create(
        "sensor",
        DOMAIN,
        f"{config_entry.entry_id}_ble_mac_address",
        config_entry=config_entry,
    )
    unit.holding[30304] = [0x3031, 0x6132, 0x4233, 0x6334, 0x4435, 0x6536]
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert state(hass, config_entry, "sensor", "ble_mac_address") == "01:A2:B3:C4:D5:E6"

    result = await async_get_config_entry_diagnostics(hass, config_entry)

    assert result["failed"] == []
    assert result["registers"]["holding"][30001] == 0xFF38
    assert 30304 not in result["registers"]["holding"]
    assert 31200 not in result["registers"]["holding"]
    assert "host" not in result
    assert "192.168.1.50" not in str(result)


@pytest.mark.parametrize(
    ("port", "unit_id", "expected"),
    [(0, 1, "invalid_port"), (502, 0, "invalid_unit_id")],
)
async def test_config_flow_rejects_invalid_ranges(
    hass: HomeAssistant,
    port: int,
    unit_id: int,
    expected: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The config flow rejects out-of-range ports and unit IDs before connecting."""
    monkeypatch.setattr(
        config_flow_module,
        "async_test_modbus_connection",
        AsyncMock(return_value=None),
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "host": "192.168.1.50",
            "port": port,
            "unit_id": unit_id,
            "device_version": "E v3",
        },
    )

    assert result["type"] == FlowResultType.FORM
    assert result["errors"]["base"] == expected


async def test_config_flow_rejects_unresolvable_host(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A hostname that cannot be resolved shows an invalid_host error."""

    async def unresolved(_host: str) -> str:
        raise socket.gaierror("nope")

    monkeypatch.setattr(config_flow_module, "async_resolve_host", unresolved)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "host": "no-such-host.invalid",
            "port": 502,
            "unit_id": 1,
            "device_version": "E v3",
        },
    )

    assert result["type"] == FlowResultType.FORM
    assert result["errors"]["base"] == "invalid_host"


async def test_config_flow_creates_entry_and_rejects_duplicate(
    hass: HomeAssistant,
    unit: MockModbusUnit,
    mock_get_unit: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A working connection creates an entry, and the same one cannot be repeated."""

    @asynccontextmanager
    async def fake_temporary_unit(*args: object, **kwargs: object):
        yield unit

    monkeypatch.setattr(
        config_flow_module,
        "async_get_temporary_unit",
        fake_temporary_unit,
    )

    async def fake_test(
        hass_: HomeAssistant,
        host: str,
        port: int,
        unit_id: int = 1,
        timeout: float = DEFAULT_UNIT_TIMEOUT,
    ) -> str | None:
        return None

    monkeypatch.setattr(config_flow_module, "async_test_modbus_connection", fake_test)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "host": "192.168.1.50",
            "port": 502,
            "unit_id": 1,
            "device_version": "E v3",
            "unit_timeout": 45,
        },
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entry.data["host"] == "192.168.1.50"

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "host": "192.168.1.50",
            "port": 502,
            "unit_id": 1,
            "device_version": "E v3",
            "unit_timeout": 45,
        },
    )
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reconfigure_invalid_and_valid(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reconfiguration validates before it updates the entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "reconfigure", "entry_id": setup_integration.entry_id},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "host": "192.168.1.50",
            "port": 0,
            "unit_id": 1,
            "unit_timeout": 45,
            "device_version": "E v3",
        },
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"]["base"] == "invalid_port"

    async def fake_test(
        hass_: HomeAssistant,
        host: str,
        port: int,
        unit_id: int = 1,
        timeout: float = DEFAULT_UNIT_TIMEOUT,
    ) -> str | None:
        return None

    monkeypatch.setattr(config_flow_module, "async_test_modbus_connection", fake_test)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "reconfigure", "entry_id": setup_integration.entry_id},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "host": "192.168.1.51",
            "port": 503,
            "unit_id": 2,
            "unit_timeout": 60,
            "device_version": "D",
        },
    )
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert setup_integration.data["host"] == "192.168.1.51"
    assert setup_integration.data["port"] == 503
    assert setup_integration.data["unit_id"] == 2
    assert setup_integration.data["device_version"] == "D"


async def test_options_connection_rejects_invalid_range(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
) -> None:
    """The options connection step keeps the form when the port is invalid."""
    result = await hass.config_entries.options.async_init(setup_integration.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "connection"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "host": "192.168.1.50",
            "port": 0,
            "unit_id": 1,
            "unit_timeout": 45,
            "device_version": "E v3",
        },
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"]["base"] == "invalid_port"


async def test_options_polling_migrates_legacy_keys(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
) -> None:
    """Old medium/very_low polling options are mapped when the step opens."""
    hass.config_entries.async_update_entry(
        setup_integration,
        options={"medium": 10, "very_low": 20},
    )

    result = await hass.config_entries.options.async_init(setup_integration.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "polling"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"high": 30, "low": 60}
    )

    assert result["type"] == FlowResultType.MENU
    assert setup_integration.runtime_data.update_interval == timedelta(seconds=30)


async def test_async_test_modbus_connection_success(
    hass: HomeAssistant,
    unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A successful register read returns no error."""

    @asynccontextmanager
    async def fake_temporary_unit(*args: object, **kwargs: object):
        yield unit

    monkeypatch.setattr(
        config_flow_module, "async_get_temporary_unit", fake_temporary_unit
    )
    unit.holding[32104] = 1

    assert (
        await config_flow_module.async_test_modbus_connection(
            hass, "192.168.1.50", 502, 1, 45
        )
        is None
    )


async def test_async_test_modbus_connection_errors(
    hass: HomeAssistant,
    unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty reads, timeouts and transport errors map to their config errors."""

    @asynccontextmanager
    async def fake_temporary_unit(*args: object, **kwargs: object):
        yield unit

    monkeypatch.setattr(
        config_flow_module, "async_get_temporary_unit", fake_temporary_unit
    )

    original_read = unit.read_holding_registers
    original_require = unit.require_timeout

    monkeypatch.setattr(
        unit,
        "read_holding_registers",
        AsyncMock(return_value=None),
    )
    assert (
        await config_flow_module.async_test_modbus_connection(
            hass, "192.168.1.50", 502, 1, 45
        )
        == "unit_id_no_response"
    )

    monkeypatch.setattr(
        unit,
        "require_timeout",
        lambda timeout: (_ for _ in ()).throw(TimeoutError("timeout")),
    )
    assert (
        await config_flow_module.async_test_modbus_connection(
            hass, "192.168.1.50", 502, 1, 45
        )
        == "unit_id_no_response"
    )

    monkeypatch.setattr(unit, "read_holding_registers", original_read)
    monkeypatch.setattr(unit, "require_timeout", original_require)
    unit.fail_requests(ModbusConnectionError())
    assert (
        await config_flow_module.async_test_modbus_connection(
            hass, "192.168.1.50", 502, 1, 45
        )
        == "cannot_connect"
    )


async def test_reauth_failure_shows_unknown_error(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed reauth update keeps the flow open with an unknown error."""

    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("update failed")

    monkeypatch.setattr(
        config_flow_module.MarstekConfigFlow,
        "async_update_reload_and_abort",
        boom,
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "reauth", "entry_id": setup_integration.entry_id},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"device_version": "A"}
    )

    assert result["type"] == FlowResultType.FORM
    assert result["errors"]["base"] == "unknown"


@pytest.mark.parametrize(
    ("device_version", "expected"),
    [
        (
            "E v1/v2",
            {
                "sensor": 46,
                "binary_sensor": 4,
                "select": 9,
                "switch": 8,
                "number": 25,
                "button": 2,
            },
        ),
        (
            "E v3",
            {
                "sensor": 62,
                "binary_sensor": 3,
                "select": 8,
                "switch": 8,
                "number": 23,
                "button": 2,
            },
        ),
        (
            "D",
            {
                "sensor": 129,
                "binary_sensor": 3,
                "select": 8,
                "switch": 8,
                "number": 23,
                "button": 2,
            },
        ),
        (
            "A",
            {
                "sensor": 141,
                "binary_sensor": 3,
                "select": 8,
                "switch": 8,
                "number": 23,
                "button": 2,
            },
        ),
    ],
)
async def test_every_model_sets_up_its_entities(
    hass: HomeAssistant, setup_integration: MockConfigEntry, expected: dict[str, int]
) -> None:
    """Each model gets the entities its register map has."""
    assert setup_integration.state is ConfigEntryState.LOADED
    entries = er.async_entries_for_config_entry(
        er.async_get(hass), setup_integration.entry_id
    )
    counts: dict[str, int] = {}
    for entry in entries:
        counts[entry.domain] = counts.get(entry.domain, 0) + 1
    assert counts == expected
