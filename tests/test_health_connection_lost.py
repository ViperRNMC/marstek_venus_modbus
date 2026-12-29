"""Tests for the device-health repair issue on connection loss."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.update_coordinator import UpdateFailed
from modbus_connection import ModbusConnectionError
from modbus_connection.mock import MockModbusUnit
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.marstek_modbus.const import DOMAIN
from custom_components.marstek_modbus.coordinator import (
    CONNECTION_LOST_ISSUE_KEY,
    REQUIRED_CONSECUTIVE_TIMEOUTS,
)


def issue_id(entry: MockConfigEntry) -> str:
    return f"{entry.entry_id}_{CONNECTION_LOST_ISSUE_KEY}"


async def test_poll_does_not_wrap_async_poll_in_wait_for(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The per-request timeout lives in the Modbus unit, not an outer wait_for."""
    from modbus_connection.model import UpdateReport

    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    calls: list[tuple[str, ...]] = []

    async def fake_poll(names):
        calls.append(tuple(names))
        return UpdateReport(updated=set(names))

    monkeypatch.setattr(coordinator.device, "async_poll", fake_poll)

    def no_outer_wait_for(*_args, **_kwargs):
        raise AssertionError("async_poll must not be wrapped in an outer wait_for")

    monkeypatch.setattr(asyncio, "wait_for", no_outer_wait_for)

    await coordinator._async_update_data()

    assert calls
    assert coordinator.last_success is not None


async def test_partial_timeout_degrades_instead_of_failing_poll(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One slow sub-system makes the report partial, not a total UpdateFailed."""
    from modbus_connection import ModbusTimeoutError
    from modbus_connection.model import UpdateReport

    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    calls = []

    async def fake_poll(names, report=None):
        merged = report or UpdateReport()
        calls.append(tuple(names))
        return UpdateReport(
            updated=(merged.updated or set()) | {"battery"},
            failed={**merged.failed, "grid": ModbusTimeoutError("grid timed out")},
        )

    monkeypatch.setattr(coordinator.device, "async_poll", fake_poll)

    await coordinator._async_update_data()

    assert len(calls) == 2
    assert calls[1] == ("grid",)
    assert coordinator.failed == {"grid"}
    assert coordinator.last_success is not None
    assert coordinator._consecutive_timeout_ticks == 0


async def test_first_component_timeout_degrades(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A timeout on the first sub-system is a degradation, not a lost link."""
    from unittest.mock import AsyncMock

    from modbus_connection import ModbusTimeoutError
    from modbus_connection.model import UpdateReport

    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    calls: list[tuple[str, ...]] = []
    disconnect = AsyncMock()

    async def fake_poll(names, report=None):
        calls.append(tuple(names))
        if len(calls) == 1:
            raise ModbusTimeoutError("battery timed out")
        merged = report or UpdateReport()
        return UpdateReport(
            updated=(merged.updated or set()) | (set(names) - {"battery"}),
            failed={
                **merged.failed,
                "battery": ModbusTimeoutError("battery timed out"),
            },
        )

    monkeypatch.setattr(coordinator.device, "async_poll", fake_poll)
    monkeypatch.setattr(coordinator.device.modbus_unit, "disconnect", disconnect)

    await coordinator._async_update_data()

    assert calls[0][0] == "battery"
    assert calls[1] == coordinator.polled[1:]
    assert "battery" not in calls[1]
    assert coordinator.failed == {"battery"}
    assert coordinator.last_success is not None
    disconnect.assert_not_awaited()


async def test_single_total_timeout_with_healthy_rest_degrades_without_reconnect(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A first timeout the reorder answers is a partial tick, not a reconnect.

    Only a failed reorder (no sub-system answered) is a confirmed total and
    reconnects immediately; a healthy rest degrades the tick.
    """
    from unittest.mock import AsyncMock

    from modbus_connection import ModbusTimeoutError
    from modbus_connection.model import UpdateReport

    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    disconnect = AsyncMock()
    monkeypatch.setattr(coordinator.device.modbus_unit, "disconnect", disconnect)

    calls = 0

    async def fake_poll(names, report=None):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ModbusTimeoutError("total timeout")
        return UpdateReport(updated=set(names))

    monkeypatch.setattr(coordinator.device, "async_poll", fake_poll)

    await coordinator._async_update_data()

    assert calls == 2  # full, then the bounded reorder of the rest
    assert disconnect.await_count == 0
    assert coordinator.link_lost is False
    assert coordinator.failed == {"battery"}
    assert (
        ir.async_get(hass).async_get_issue(
            DOMAIN, f"{setup_integration.entry_id}_{CONNECTION_LOST_ISSUE_KEY}"
        )
        is None
    )


async def test_partial_timeout_does_not_reconnect(
    setup_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A partial report with one timeout stays degraded and skips reconnect."""
    from unittest.mock import AsyncMock

    from modbus_connection import ModbusTimeoutError
    from modbus_connection.model import UpdateReport

    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    disconnect = AsyncMock()

    async def fake_poll(names, report=None):
        merged = report or UpdateReport()
        return UpdateReport(
            updated=(merged.updated or set()) | {"battery"},
            failed={**merged.failed, "grid": ModbusTimeoutError("grid slow")},
        )

    monkeypatch.setattr(coordinator.device, "async_poll", fake_poll)
    monkeypatch.setattr(coordinator.device.modbus_unit, "disconnect", disconnect)

    await coordinator._async_update_data()

    assert disconnect.await_count == 0
    assert coordinator.link_lost is False
    assert "grid" in coordinator.failed
    assert coordinator._consecutive_timeout_ticks == 0


async def test_refresh_component_waits_for_poll(
    setup_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A write-readback cannot run while a full poll holds the shared unit."""
    from modbus_connection.model import UpdateReport

    coordinator = setup_integration.runtime_data
    polled = asyncio.Event()

    async def fake_poll(names, report=None):
        polled.set()
        await asyncio.sleep(0.02)
        return UpdateReport(updated=set(names))

    monkeypatch.setattr(coordinator.device, "async_poll", fake_poll)
    await coordinator._busy.acquire()
    task = asyncio.create_task(coordinator._async_refresh_component("battery", None))
    await asyncio.sleep(0)

    assert not polled.is_set()
    coordinator._busy.release()
    await task

    assert polled.is_set()
    assert not coordinator._busy.locked()


async def test_connection_error_reconnects_and_retries(
    setup_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A connection error gets one reconnecting retry, not a bare failure."""
    from unittest.mock import AsyncMock

    from modbus_connection import ModbusTimeoutError
    from modbus_connection.model import UpdateReport

    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    coordinator._consecutive_connection_ticks = 1
    calls: list[tuple[str, ...]] = []
    disconnect = AsyncMock()
    probe = AsyncMock(
        side_effect=[
            ModbusTimeoutError("probe timeout"),
            ModbusTimeoutError("probe timeout 2"),
            None,
        ]
    )

    async def fake_poll(names, report=None):
        calls.append(tuple(names))
        if len(calls) == 1:
            raise ModbusConnectionError("connection lost")
        return UpdateReport(updated=set(names))

    monkeypatch.setattr(coordinator.device, "async_poll", fake_poll)
    monkeypatch.setattr(coordinator.device.modbus_unit, "disconnect", disconnect)
    monkeypatch.setattr(coordinator.device.battery, "async_update", probe)

    await coordinator._async_update_data()

    assert disconnect.await_count == 1
    assert probe.await_count == 3
    assert len(calls) == 2
    assert coordinator.failed == set()
    assert coordinator.last_success is not None


async def test_reconnect_completion_stamps_last_polled(
    setup_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A recovered reconnect stamps the schedule after the retry, not before."""
    from time import monotonic
    from unittest.mock import AsyncMock

    from modbus_connection import ModbusTimeoutError
    from modbus_connection.model import UpdateReport

    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    coordinator._consecutive_timeout_ticks = REQUIRED_CONSECUTIVE_TIMEOUTS
    calls: list[tuple[str, ...]] = []

    async def fake_poll(names, report=None):
        calls.append(tuple(names))
        if len(calls) <= 2:
            raise ModbusTimeoutError("response timeout")
        return UpdateReport(updated=set(names))

    monkeypatch.setattr(coordinator.device, "async_poll", fake_poll)

    after_reconnect: list[float] = []

    async def fake_reconnect() -> None:
        await asyncio.sleep(0.05)
        after_reconnect.append(monotonic())

    monkeypatch.setattr(
        coordinator, "_hard_reconnect", AsyncMock(side_effect=fake_reconnect)
    )

    await coordinator._async_update_data()

    assert len(calls) == 3
    assert calls[0] == coordinator.polled
    assert calls[1] == coordinator.polled[1:]
    assert coordinator._last_polled["high"] >= after_reconnect[0]


async def test_second_write_readback_not_stolen(
    setup_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stale readback does not cancel the newer write's pending readback."""
    from modbus_connection.model import UpdateReport

    coordinator = setup_integration.runtime_data
    newer = object()
    cancelled: list[str] = []
    coordinator._pending_rs485_write = (2, newer)
    coordinator._refresh_generations["control"] = 2
    coordinator._refresh_cancels["control"] = lambda: cancelled.append("control")

    async def fake_poll(names, report=None):
        return UpdateReport(updated=set(names))

    monkeypatch.setattr(coordinator.device, "async_poll", fake_poll)

    await coordinator._async_refresh_component("control", None, generation=1)

    assert cancelled == []
    assert coordinator._pending_rs485_write is not None
    assert coordinator._pending_rs485_write[1] is newer

    await coordinator._async_refresh_component("control", None, generation=2)
    assert coordinator._pending_rs485_write is None


async def _failing_reconnect() -> None:
    raise ModbusConnectionError("probe failed")


def _install_failing_reconnect(
    monkeypatch: pytest.MonkeyPatch, coordinator: Any
) -> None:
    monkeypatch.setattr(coordinator, "_hard_reconnect", _failing_reconnect)


async def test_connection_loss_creates_health_issue(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
    caplog,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed poll opens the connection-lost repair issue."""
    entry = setup_integration
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id(entry)) is None
    caplog.set_level(logging.WARNING)
    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    coordinator._consecutive_connection_ticks = 1
    _install_failing_reconnect(monkeypatch, coordinator)

    unit.fail_requests(ModbusConnectionError())
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id(entry))
    assert issue is not None
    assert "Cannot reach the battery" in caplog.text


async def test_connection_loss_issue_reopens_after_dismissal(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
    caplog,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dismissed connection-lost issue re-opens on the next loss."""
    entry = setup_integration
    caplog.set_level(logging.WARNING)
    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    coordinator._consecutive_connection_ticks = 1
    _install_failing_reconnect(monkeypatch, coordinator)

    unit.fail_requests(ModbusConnectionError())
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id(entry))
    assert issue is not None
    ir.async_get(hass).async_ignore(DOMAIN, issue_id(entry), ignore=True)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id(entry))
    assert issue is not None
    assert issue.dismissed_version is not None

    coordinator._consecutive_connection_ticks = 1
    coordinator._connection_lost_reported = True
    coordinator._last_timeout_recovery = None
    coordinator._last_polled.clear()
    unit.fail_requests(ModbusConnectionError())
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id(entry))
    assert issue is not None
    assert issue.dismissed_version is None
    assert "Cannot reach the battery" in caplog.text


async def test_connection_loss_issue_clears_on_recovery(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The issue disappears once the battery answers again."""
    entry = setup_integration
    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    coordinator._consecutive_connection_ticks = 1
    _install_failing_reconnect(monkeypatch, coordinator)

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
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Entities return to a real state after the battery recovers."""
    entry = setup_integration
    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    coordinator._consecutive_connection_ticks = 1
    _install_failing_reconnect(monkeypatch, coordinator)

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


async def test_half_open_poll_timeout_opens_issue_and_reconnects(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A poll that hangs past the transport timeout is treated as connection loss."""
    from unittest.mock import AsyncMock

    from homeassistant.helpers import issue_registry as ir
    from modbus_connection import ModbusTimeoutError

    async def hang_until_timeout(*_args: object, **_kwargs: object) -> None:
        await asyncio.sleep(0.1)
        raise ModbusTimeoutError("response timeout")

    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    coordinator._consecutive_timeout_ticks = REQUIRED_CONSECUTIVE_TIMEOUTS
    poll = AsyncMock(side_effect=hang_until_timeout)
    disconnect = AsyncMock()
    probe = AsyncMock(side_effect=ModbusTimeoutError("probe timeout"))
    monkeypatch.setattr(coordinator.device, "async_poll", poll)
    monkeypatch.setattr(unit, "disconnect", disconnect)
    monkeypatch.setattr(coordinator.device.battery, "async_update", probe)

    with pytest.raises(UpdateFailed, match="after reconnect"):
        await coordinator._async_update_data()

    # Initial poll + reorder; the reconnect probes fail before a post-reconnect poll.
    assert poll.await_count == 2
    disconnect.assert_awaited_once()
    assert probe.await_count == 3
    assert (
        ir.async_get(hass).async_get_issue(
            DOMAIN, f"{setup_integration.entry_id}_{CONNECTION_LOST_ISSUE_KEY}"
        )
        is not None
    )


async def test_empty_poll_report_raises_clear_update_failed(
    setup_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An empty report is a clear UpdateFailed, not an IndexError on errors[0]."""
    from modbus_connection.model import UpdateReport

    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()

    async def empty_poll(names, report=None):
        return UpdateReport()

    monkeypatch.setattr(coordinator.device, "async_poll", empty_poll)

    with pytest.raises(UpdateFailed, match="Empty poll report"):
        await coordinator._async_update_data()


async def test_reconnect_probe_budget_bounds_worst_case(
    setup_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The probe budget is separate from the per-request timeout and stays bounded."""
    from time import monotonic
    from unittest.mock import AsyncMock

    from modbus_connection import ModbusTimeoutError

    import custom_components.marstek_modbus.coordinator as coordinator_module

    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    coordinator._consecutive_timeout_ticks = REQUIRED_CONSECUTIVE_TIMEOUTS

    async def always_times_out(names, report=None):
        raise ModbusTimeoutError("timed out")

    async def slow_probe(*args, **kwargs):
        await asyncio.sleep(2.0)

    monkeypatch.setattr(coordinator.device, "async_poll", always_times_out)
    monkeypatch.setattr(coordinator.device.battery, "async_update", slow_probe)
    monkeypatch.setattr(coordinator.device.modbus_unit, "disconnect", AsyncMock())
    monkeypatch.setattr(coordinator_module, "RECONNECT_PROBE_BUDGET_SECONDS", 0.5)

    start = monotonic()
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()
    assert monotonic() - start < 2.0


async def test_reorder_total_timeout_reconnects_immediately(
    setup_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed reorder is a confirmed total and reconnects on the first tick.

    The rest of the poll answered nothing, so this is not a slow sub-system:
    waiting a second tick would only delay recovery.
    """
    from unittest.mock import AsyncMock

    from modbus_connection import ModbusTimeoutError
    from modbus_connection.model import UpdateReport

    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    calls: list[tuple[str, ...]] = []
    disconnect = AsyncMock()

    async def fake_poll(names, report=None):
        calls.append(tuple(names))
        if len(calls) <= 2:
            raise ModbusTimeoutError("reorder total timeout")
        return UpdateReport(updated=set(names))

    monkeypatch.setattr(coordinator.device, "async_poll", fake_poll)
    monkeypatch.setattr(coordinator.device.modbus_unit, "disconnect", disconnect)
    monkeypatch.setattr(coordinator.device.battery, "async_update", AsyncMock())

    await coordinator._async_update_data()

    assert len(calls) == 3, "full poll, reorder poll, post-reconnect full poll"
    assert disconnect.await_count == 1
    assert coordinator.last_success is not None
    assert coordinator.failed == set()


async def test_reorder_budget_bounds_dead_link(
    setup_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reorder budget bounds a dead link and still triggers one reconnect."""
    from time import monotonic
    from unittest.mock import AsyncMock

    from modbus_connection import ModbusTimeoutError
    from modbus_connection.model import UpdateReport

    import custom_components.marstek_modbus.coordinator as coordinator_module

    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    coordinator._consecutive_timeout_ticks = REQUIRED_CONSECUTIVE_TIMEOUTS
    calls: list[tuple[str, ...]] = []

    async def fake_poll(names, report=None):
        calls.append(tuple(names))
        if len(calls) == 1:
            raise ModbusTimeoutError("first timed out")
        if len(calls) == 2:
            await asyncio.sleep(2.0)
            raise ModbusTimeoutError("rest timed out")
        return UpdateReport(updated=set(names))

    monkeypatch.setattr(coordinator.device, "async_poll", fake_poll)
    monkeypatch.setattr(coordinator_module, "REORDER_BUDGET_SECONDS", 0.5)
    monkeypatch.setattr(coordinator, "_hard_reconnect", AsyncMock())

    start = monotonic()
    await coordinator._async_update_data()
    elapsed = monotonic() - start

    assert len(calls) == 3
    assert elapsed < 2.0
    assert coordinator.last_success is not None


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
    coordinator._consecutive_timeout_ticks = REQUIRED_CONSECUTIVE_TIMEOUTS
    poll = AsyncMock(
        side_effect=[
            ModbusTimeoutError("response timeout"),
            ModbusTimeoutError("reorder timeout"),
            UpdateReport(updated=set(coordinator.polled)),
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

    assert poll.await_count == 3
    assert probe.await_count == 3
    assert coordinator.failed == set()
    assert coordinator._last_timeout_recovery is None


async def test_reconnect_partial_report_resets_consecutive_timeouts(
    setup_integration, monkeypatch
) -> None:
    """A reconnect that recovers most of the poll must not arm a hard reconnect.

    Without the reset, the counter keeps climbing on the reconnect tick and the
    next full timeout skips the first-component reorder and reconnects again.
    The reordered poll now polls only the remaining sub-systems, so the second
    tick must poll the rest once and must not reconnect a second time.
    """
    from unittest.mock import AsyncMock

    from modbus_connection import ModbusTimeoutError
    from modbus_connection.model import UpdateReport

    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    coordinator._consecutive_timeout_ticks = REQUIRED_CONSECUTIVE_TIMEOUTS
    calls: list[tuple[str, ...]] = []
    disconnect = AsyncMock()

    async def flaky_poll(names, report=None):
        calls.append(tuple(names))
        if len(calls) == 1:
            raise ModbusTimeoutError("battery timed out")
        if len(calls) == 2:
            raise ModbusTimeoutError("rest timed out")
        # Post-reconnect poll: the link is back, but grid is still slow.
        return UpdateReport(
            updated=set(names) - {"grid"},
            failed={"grid": ModbusTimeoutError("grid still slow")},
        )

    monkeypatch.setattr(coordinator.device, "async_poll", flaky_poll)
    monkeypatch.setattr(coordinator.device.modbus_unit, "disconnect", disconnect)
    monkeypatch.setattr(coordinator.device.battery, "async_update", AsyncMock())

    await coordinator._async_update_data()

    assert disconnect.await_count == 1
    assert coordinator._consecutive_timeout_ticks == 0
    assert coordinator.failed == {"grid"}

    # Next tick still has one slow sub-system: the reorder must be attempted
    # with only the remaining sub-systems, and must not reconnect again.
    coordinator._last_polled.clear()
    calls.clear()

    async def reorder_poll(names, report=None):
        calls.append(tuple(names))
        if len(calls) == 1:
            raise ModbusTimeoutError("battery timed out")
        return UpdateReport(
            updated=set(names),
            failed={"battery": ModbusTimeoutError("battery timed out")},
        )

    monkeypatch.setattr(coordinator.device, "async_poll", reorder_poll)
    await coordinator._async_update_data()

    assert calls[0] == coordinator.polled
    assert calls[1] == coordinator.polled[1:]
    assert disconnect.await_count == 1
    assert "battery" in coordinator.failed


async def test_cooldown_boundary(setup_integration, monkeypatch) -> None:
    """No reconnect inside the 180s cooldown, one at/after it."""
    from unittest.mock import AsyncMock

    from modbus_connection import ModbusTimeoutError

    import custom_components.marstek_modbus.coordinator as coordinator_module
    from custom_components.marstek_modbus.coordinator import (
        REQUIRED_CONSECUTIVE_TIMEOUTS,
        TIMEOUT_RECOVERY_COOLDOWN_SECONDS,
    )

    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    clock = [1000.0]
    monkeypatch.setattr(coordinator_module, "monotonic", lambda: clock[0])

    disconnects: list[None] = []
    real_disconnect = coordinator.device.modbus_unit.disconnect

    async def counting_disconnect():
        disconnects.append(None)
        return await real_disconnect()

    monkeypatch.setattr(
        coordinator.device.modbus_unit, "disconnect", counting_disconnect
    )
    monkeypatch.setattr(coordinator.device.battery, "async_update", AsyncMock())

    async def always_times_out(names, report=None):
        raise ModbusTimeoutError("timed out")

    monkeypatch.setattr(coordinator.device, "async_poll", always_times_out)

    # Seed the threshold so the first tick attempts a hard reconnect.
    coordinator._consecutive_timeout_ticks = REQUIRED_CONSECUTIVE_TIMEOUTS
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()
    assert len(disconnects) == 1
    cooldown_until = clock[0] + TIMEOUT_RECOVERY_COOLDOWN_SECONDS

    # One second before the cooldown ends: still no reconnect.
    clock[0] = cooldown_until - 1
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()
    assert len(disconnects) == 1

    # Exactly at the boundary: reconnect allowed again.
    clock[0] = cooldown_until
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()
    assert len(disconnects) == 2


async def test_persistent_failures_are_bounded(setup_integration, monkeypatch) -> None:
    """A permanently dead battery must not fan a tick out into many polls."""
    from unittest.mock import AsyncMock

    from modbus_connection import ModbusTimeoutError

    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    polls: list[tuple[str, ...]] = []

    async def always_times_out(names, report=None):
        polls.append(tuple(names))
        raise ModbusTimeoutError("timed out")

    monkeypatch.setattr(coordinator.device, "async_poll", always_times_out)
    monkeypatch.setattr(coordinator.device.battery, "async_update", AsyncMock())
    monkeypatch.setattr(coordinator.device.modbus_unit, "disconnect", AsyncMock())

    for _ in range(6):
        coordinator._last_polled.clear()
        start = len(polls)
        with pytest.raises(UpdateFailed):
            await asyncio.wait_for(coordinator._async_update_data(), 5)
        # First poll, reorder after a first timeout, and the post-reconnect poll.
        assert len(polls) - start <= 4, "a tick must not fan out into many polls"
    assert len(polls) < 100


async def test_last_successful_update_sensor_and_recovery_log(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
    caplog,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The last-successful-update sensor keeps the last known time and the
    recovery logs at info level."""
    import logging

    coordinator = setup_integration.runtime_data
    _install_failing_reconnect(monkeypatch, coordinator)
    assert coordinator.last_success is not None

    sensor_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{setup_integration.entry_id}_last_successful_update"
    )
    assert sensor_id is not None
    # #344: this timestamp changes on every successful poll, so it is disabled
    # by default to keep it out of the logbook/UI; users can enable it if needed.
    assert er.async_get(hass).async_get(sensor_id).disabled is True

    # After a failure the coordinator keeps the last known time.
    coordinator._last_polled.clear()
    coordinator._consecutive_connection_ticks = 1
    unit.fail_requests(ModbusConnectionError())
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # On recovery the timestamp advances and a recovery log is emitted.
    caplog.set_level(logging.INFO)
    coordinator._last_polled.clear()
    unit.fail_requests(None)
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert "Connection restored" in caplog.text


async def test_first_component_timeout_reorders_after_two_ticks(
    setup_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A slow first component still degrades after the reconnect threshold.

    The threshold must not skip the reorder; otherwise a slow battery would
    trigger a hard reconnect and a false LINK_LOST.
    """
    from unittest.mock import AsyncMock

    from modbus_connection import ModbusTimeoutError
    from modbus_connection.model import UpdateReport

    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    coordinator._consecutive_timeout_ticks = REQUIRED_CONSECUTIVE_TIMEOUTS
    calls: list[tuple[str, ...]] = []
    disconnect = AsyncMock()

    async def flaky_poll(names, report=None):
        calls.append(tuple(names))
        if len(calls) == 1:
            raise ModbusTimeoutError("battery timed out")
        merged = report or UpdateReport()
        return UpdateReport(
            updated=(merged.updated or set()) | (set(names) - {"battery"}),
            failed={
                **merged.failed,
                "battery": ModbusTimeoutError("battery timed out"),
            },
        )

    monkeypatch.setattr(coordinator.device, "async_poll", flaky_poll)
    monkeypatch.setattr(coordinator.device.modbus_unit, "disconnect", disconnect)

    await coordinator._async_update_data()

    assert calls[0] == coordinator.polled
    assert calls[1] == coordinator.polled[1:]
    assert "battery" not in calls[1]
    assert coordinator.failed == {"battery"}
    assert coordinator.last_success is not None
    disconnect.assert_not_awaited()


async def test_connection_loss_warns_once_until_recovery(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A repeated lost tick stays debug; recovery allows the next warning."""
    import logging

    from modbus_connection import ModbusConnectionError

    coordinator = setup_integration.runtime_data
    caplog.set_level(logging.WARNING)
    err = ModbusConnectionError("link down")

    coordinator._report_connection_lost(err)
    coordinator._report_connection_lost(err)

    assert caplog.text.count("Cannot reach the battery") == 1
    assert (
        ir.async_get(hass).async_get_issue(
            DOMAIN, f"{setup_integration.entry_id}_{CONNECTION_LOST_ISSUE_KEY}"
        )
        is not None
    )

    coordinator._clear_connection_lost()
    coordinator._report_connection_lost(err)

    assert caplog.text.count("Cannot reach the battery") == 2


async def test_write_waits_for_poll(
    setup_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A write cannot start while a full poll holds the shared Modbus unit."""
    coordinator = setup_integration.runtime_data
    write_started = asyncio.Event()

    async def fake_write(field: str, value: object) -> None:
        write_started.set()
        await asyncio.sleep(0.02)

    monkeypatch.setattr(coordinator.device.battery, "write", fake_write)
    monkeypatch.setattr(
        coordinator, "_schedule_component_refresh", lambda component: None
    )

    await coordinator._busy.acquire()
    task = asyncio.create_task(coordinator.async_write("battery", "soc", 50))
    await asyncio.sleep(0)

    assert not write_started.is_set()
    coordinator._busy.release()
    await task

    assert write_started.is_set()
    assert not coordinator._busy.locked()


async def test_health_status_sensor_transitions(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: MockConfigEntry,
    unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The diagnostic sensor exposes OK, DEGRADED and LINK_LOST."""
    coordinator = setup_integration.runtime_data
    _install_failing_reconnect(monkeypatch, coordinator)
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{setup_integration.entry_id}_health_status"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == "ok"

    # One slow sub-system: degraded, but the rest still update.
    coordinator.failed = {"control"}
    coordinator.async_update_listeners()
    assert hass.states.get(entity_id).state == "degraded"

    # Recovery clears the degraded state.
    coordinator.failed.clear()
    coordinator.async_update_listeners()
    assert hass.states.get(entity_id).state == "ok"

    # Full recovery.
    unit.fail_requests(None)
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "ok"

    # Total loss: first tick degrades, the repeated total tick reconnects/loss.
    unit.fail_requests(ModbusConnectionError())
    coordinator._last_polled.clear()
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "degraded"

    coordinator._consecutive_connection_ticks = 1
    coordinator._last_polled.clear()
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "link_lost"

    # Recovery returns to OK.
    unit.fail_requests(None)
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "ok"
    assert coordinator.last_success is not None

    # Before the first successful poll (e.g. a coordinator rebuild), the
    # diagnostic must not claim OK with no data.
    coordinator.last_success = None
    coordinator.async_update_listeners()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE


async def test_plain_poll_timeout_reconnects_immediately(
    setup_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A plain TimeoutError from the poll is a total failure and reconnects now."""
    from unittest.mock import AsyncMock

    from modbus_connection.model import UpdateReport

    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    calls: list[tuple[str, ...]] = []

    async def fake_poll(names, report=None):
        calls.append(tuple(names))
        if len(calls) <= 2:
            # First call: plain timeout. Second call: the reordered poll also
            # fails, so the tick is a total plain-timeout failure.
            raise TimeoutError("plain poll timeout")
        return UpdateReport(updated=set(coordinator.polled))

    monkeypatch.setattr(coordinator.device, "async_poll", fake_poll)
    reconnect = AsyncMock(return_value=UpdateReport(updated=set(coordinator.polled)))
    monkeypatch.setattr(coordinator, "_hard_reconnect", reconnect)

    await coordinator._async_update_data()

    assert reconnect.await_count == 1
    assert coordinator.last_success is not None
    assert coordinator._consecutive_timeout_ticks == 0


async def test_plain_poll_timeout_reorders_without_reconnect(
    setup_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A plain first-component timeout degrades instead of reconnecting."""
    from unittest.mock import AsyncMock

    from modbus_connection.model import UpdateReport

    coordinator = setup_integration.runtime_data
    coordinator._last_polled.clear()
    calls: list[tuple[str, ...]] = []

    async def fake_poll(names, report=None):
        calls.append(tuple(names))
        if len(calls) == 1:
            raise TimeoutError("plain first-component timeout")
        return UpdateReport(updated=set(names))

    monkeypatch.setattr(coordinator.device, "async_poll", fake_poll)
    reconnect = AsyncMock()
    monkeypatch.setattr(coordinator, "_hard_reconnect", reconnect)

    await coordinator._async_update_data()

    assert calls[0][0] == coordinator.polled[0]
    assert calls[1] == coordinator.polled[1:]
    assert coordinator.failed == {coordinator.polled[0]}
    assert coordinator.last_success is not None
    reconnect.assert_not_awaited()


async def test_hard_reconnect_retries_plain_probe_timeout(
    setup_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A plain TimeoutError during a liveness probe is retried like ModbusError."""
    from unittest.mock import AsyncMock

    coordinator = setup_integration.runtime_data
    monkeypatch.setattr(coordinator.device.modbus_unit, "disconnect", AsyncMock())
    probe = AsyncMock(side_effect=[TimeoutError("plain probe"), None])
    monkeypatch.setattr(coordinator.device.battery, "async_update", probe)

    await coordinator._hard_reconnect()

    assert probe.await_count == 2


async def test_hard_reconnect_fails_after_plain_probe_timeouts(
    setup_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Repeated plain probe timeouts still surface as ModbusTimeoutError."""
    from unittest.mock import AsyncMock

    from modbus_connection import ModbusTimeoutError

    coordinator = setup_integration.runtime_data
    monkeypatch.setattr(coordinator.device.modbus_unit, "disconnect", AsyncMock())
    probe = AsyncMock(side_effect=[TimeoutError("plain probe")] * 3)
    monkeypatch.setattr(coordinator.device.battery, "async_update", probe)

    with pytest.raises(ModbusTimeoutError):
        await coordinator._hard_reconnect()

    assert probe.await_count == 3


async def test_readback_skips_cooling_down_component(
    setup_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cooling-down component does not block its write readback."""
    import time
    from unittest.mock import AsyncMock

    coordinator = setup_integration.runtime_data
    coordinator._unresponsive["control"] = time.monotonic() + 60
    coordinator._pending_rs485_write = ("value", object())
    poll = AsyncMock()
    monkeypatch.setattr(coordinator.device, "async_poll", poll)

    await coordinator._async_refresh_component("control", None)

    assert poll.await_count == 0
    assert coordinator._pending_rs485_write is None
