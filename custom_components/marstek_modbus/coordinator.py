"""Poll a Marstek Venus battery, its fast and slow sub-systems on their own intervals."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field as dataclass_field
from datetime import timedelta
from functools import partial
from time import monotonic
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HassJob, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from modbus_connection import ModbusError, ModbusTimeoutError
from modbus_connection.model import UpdateReport

from .const import DEFAULT_SCAN_INTERVALS, DOMAIN
from .venus import VenusDevice

_LOGGER = logging.getLogger(__name__)

# How long after a write the written sub-system is read back.
POST_WRITE_REFRESH_SECONDS = 3.5
TIMEOUT_RECOVERY_COOLDOWN_SECONDS = 60.0
PARTIAL_TIMEOUT_RECOVERY_THRESHOLD = 3

# The sub-systems a write moves, read until their power readings settle rather
# than left to the next poll. Measured on a Venus E 3.0: the hardware starts
# moving ~0.8s after a write and settles in 3.5-5s, but waking from standby can
# take 9.6s, so the budget has to outlast that.
WRITE_EFFECTS: dict[str, tuple[str, ...]] = {"control": ("grid", "battery")}
TRACKED_FIELDS = (("grid", "ac_power"), ("battery", "battery_power"))
TRACK_FIRST_READ_SECONDS = 0.75
TRACK_INTERVAL_SECONDS = 0.5
TRACK_BUDGET_SECONDS = 12.0
# Settled means held within a band for this long: live readings jitter ~1.5%
# while the inverter holds steady, so equality would never be reached.
TRACK_STABLE_SECONDS = 2.0
TRACK_STABLE_TOLERANCE = 0.03
TRACK_STABLE_MIN_BAND = 2.0

type MarstekConfigEntry = ConfigEntry[MarstekCoordinator]


@dataclass
class _Tracking:
    """One run of following the readings a write moves."""

    components: tuple[str, ...]
    started: float
    # The value of each tracked (component, field) before the write.
    baseline: dict[tuple[str, str], float | None]
    windows: dict[tuple[str, str], list[tuple[float, float]]] = dataclass_field(
        default_factory=dict
    )
    moved: set[tuple[str, str]] = dataclass_field(default_factory=set)
    cancel: Callable[[], None] | None = None


def scan_intervals(options: Mapping[str, Any]) -> dict[str, int]:
    """Return the "high" and "low" scan intervals in seconds from entry options.

    Older entries name them "medium" and "very_low".
    """
    legacy = {"high": "medium", "low": "very_low"}
    intervals = dict(DEFAULT_SCAN_INTERVALS)
    for key, old_key in legacy.items():
        value = options.get(key, options.get(old_key))
        if value is None:
            continue
        try:
            intervals[key] = int(value)
        except (TypeError, ValueError):
            _LOGGER.warning("Invalid scan interval for %s: %s", key, value)
    return intervals


class MarstekCoordinator(DataUpdateCoordinator[None]):
    """Poll the fast sub-systems every tick and the slow ones when they are due.

    A tick is the shorter of the two scan intervals. A dropped link is not a
    reload: the next request reconnects, so the next good poll brings the
    entities back.
    """

    config_entry: MarstekConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: MarstekConfigEntry,
        device: VenusDevice,
        fast: Sequence[str],
        slow: Sequence[str],
    ) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN)
        self.device = device
        self._groups = {"high": tuple(fast), "low": tuple(slow)}
        self._last_polled: dict[str, float] = {}
        self._last_timeout_recovery: float | None = None
        self._refresh_cancels: dict[str, Callable[[], None]] = {}
        self._pending_rs485_write: tuple[int, object] | None = None
        self._tracking: _Tracking | None = None
        # The last value written to each (component, field), and when.
        self._written: dict[tuple[str, str], tuple[Any, float]] = {}
        # Sub-systems whose last read failed.
        self.failed: set[str] = set()
        # When the last successful read of each sub-system started.
        self.read_at: dict[str, float] = {}
        self.set_scan_intervals(scan_intervals(entry.options))
        entry.async_on_unload(self._cancel_refreshes)

    @property
    def polled(self) -> tuple[str, ...]:
        """The sub-systems this coordinator reads."""
        return self._groups["high"] + self._groups["low"]

    def set_scan_intervals(self, intervals: Mapping[str, int]) -> None:
        """Poll the "high" and "low" groups at these intervals in seconds."""
        self._intervals = dict(intervals)
        self.update_interval = timedelta(seconds=min(self._intervals.values()))

    async def _async_update_data(self) -> None:
        now = started = monotonic()
        assert self.update_interval is not None
        # Half a tick of slack, so a tick that fires a little early still counts.
        slack = self.update_interval.total_seconds() / 2
        due = [
            group
            for group, names in self._groups.items()
            if names
            and (
                group not in self._last_polled
                or now - self._last_polled[group] >= self._intervals[group] - slack
            )
        ]
        names = [name for group in due for name in self._groups[group]]
        if not names:
            return
        try:
            report = await self.device.async_poll(names)
            timed_out = tuple(
                name
                for name, error in report.failed.items()
                if isinstance(error, ModbusTimeoutError)
            )
            now = monotonic()
            if (
                len(timed_out) >= PARTIAL_TIMEOUT_RECOVERY_THRESHOLD
                and (
                    self._last_timeout_recovery is None
                    or now - self._last_timeout_recovery
                    >= TIMEOUT_RECOVERY_COOLDOWN_SECONDS
                )
            ):
                self._last_timeout_recovery = now
                try:
                    await self.device.modbus_unit.disconnect()
                except Exception as disconnect_err:
                    _LOGGER.debug(
                        "Disconnect after clustered Modbus timeouts failed: %s",
                        disconnect_err,
                    )
                try:
                    report = await self.device.async_poll(timed_out, report=report)
                except ModbusError as retry_err:
                    _LOGGER.debug(
                        "Retrying timed-out sub-systems after reconnect failed for %s: %s",
                        self.config_entry.title,
                        retry_err,
                    )
                else:
                    recovered = sum(name in report.updated for name in timed_out)
                    _LOGGER.debug(
                        "Retried %d timed-out sub-systems after reconnect for %s "
                        "(%d recovered, %d still failed)",
                        len(timed_out),
                        self.config_entry.title,
                        recovered,
                        len(timed_out) - recovered,
                    )
        except ModbusTimeoutError as err:
            now = monotonic()
            if (
                self._last_timeout_recovery is not None
                and now - self._last_timeout_recovery
                < TIMEOUT_RECOVERY_COOLDOWN_SECONDS
            ):
                raise UpdateFailed(f"Error talking to the battery: {err}") from err
            self._last_timeout_recovery = now
            try:
                await self.device.modbus_unit.disconnect()
            except Exception as disconnect_err:
                _LOGGER.debug("Disconnect after Modbus timeout failed: %s", disconnect_err)
            try:
                report = await self.device.async_poll(names)
            except ModbusError as retry_err:
                raise UpdateFailed(
                    f"Error talking to the battery after reconnect: {retry_err}"
                ) from retry_err
            _LOGGER.debug(
                "Modbus timeout recovered after reconnect for %s: %s "
                "(%d sub-systems updated, %d failed)",
                self.config_entry.title,
                err,
                len(report.updated),
                len(report.failed),
            )
        except ModbusError as err:
            raise UpdateFailed(f"Error talking to the battery: {err}") from err
        if not report.updated:
            errors = list(report.failed.values())
            raise UpdateFailed(
                f"No sub-system answered: {errors[0]}"
            ) from ExceptionGroup("every sub-system failed", errors)
        for group in due:
            self._last_polled[group] = now
        self._record(report, started)

    def _record(self, report: UpdateReport, started: float) -> None:
        for name in sorted(report.failed.keys() - self.failed):
            _LOGGER.warning("Failed to read %s: %s", name, report.failed[name])
        self.failed -= report.updated
        self.failed |= report.failed.keys()
        for name in report.updated:
            self.read_at[name] = started

    async def async_write(self, component: str, field: str, value: Any) -> None:
        """Write a field, then read its sub-system back once the device settles."""
        sub_system = getattr(self.device, component)
        # What the battery was last told: the cache, unless a newer write has
        # not been read back yet.
        previous = getattr(sub_system, field, None)
        written = self._written.get((component, field))
        if written is not None and written[1] >= self.read_at.get(component, 0.0):
            previous = written[0]
        try:
            await sub_system.write(field, value)
        except ModbusError as err:
            raise HomeAssistantError(f"Error writing {field}: {err}") from err
        self._written[(component, field)] = (value, monotonic())
        if component in self.polled:
            if component == "control" and field == "rs485_control_mode":
                self._pending_rs485_write = (value, object())
            self._schedule_component_refresh(component)
        # Rewriting the value the battery already reports moves nothing.
        if value != previous:
            self._start_tracking(component)

    @callback
    def _schedule_component_refresh(self, component: str) -> None:
        if cancel := self._refresh_cancels.pop(component, None):
            cancel()
        self._refresh_cancels[component] = async_call_later(
            self.hass,
            POST_WRITE_REFRESH_SECONDS,
            HassJob(
                partial(self._async_refresh_component, component),
                cancel_on_shutdown=True,
            ),
        )

    async def _async_refresh_component(self, component: str, _now: Any) -> None:
        self._refresh_cancels.pop(component, None)
        pending = self._pending_rs485_write if component == "control" else None
        started = monotonic()
        try:
            report = await self.device.async_poll((component,))
        except ModbusError as err:
            _LOGGER.debug("Reading %s back after a write failed: %s", component, err)
            if pending is not None and self._pending_rs485_write is pending:
                self._pending_rs485_write = None
            return
        if pending is not None and self._pending_rs485_write is pending:
            self._pending_rs485_write = None
            actual = self.device.control.rs485_control_mode
            if component in report.updated and actual is not None and actual != pending[0]:
                _LOGGER.warning(
                    "RS485 control mode readback for %s does not match the requested value "
                    "(requested %s, read %s); the battery may not have applied the write",
                    self.config_entry.title,
                    pending[0],
                    actual,
                )
        self._record(report, started)
        self.async_update_listeners()

    def _reading(self, component: str, field: str) -> float | None:
        value = getattr(getattr(self.device, component), field, None)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return value

    @callback
    def _start_tracking(self, component: str) -> None:
        self._stop_tracking()
        components = tuple(
            name for name in WRITE_EFFECTS.get(component, ()) if name in self.polled
        )
        tracked = [
            (name, field)
            for name, field in TRACKED_FIELDS
            if name in components
            and field in getattr(self.device, name).resolved_fields
        ]
        if not tracked:
            return
        tracking = _Tracking(
            components=components,
            started=monotonic(),
            baseline={key: self._reading(*key) for key in tracked},
        )
        self._tracking = tracking
        self._schedule_track(tracking, TRACK_FIRST_READ_SECONDS)

    @callback
    def _schedule_track(self, tracking: _Tracking, delay: float) -> None:
        tracking.cancel = async_call_later(
            self.hass,
            delay,
            HassJob(partial(self._async_track, tracking), cancel_on_shutdown=True),
        )

    async def _async_track(self, tracking: _Tracking, _now: Any) -> None:
        tracking.cancel = None
        if self._tracking is not tracking:
            return
        started = monotonic()
        try:
            report = await self.device.async_poll(tracking.components)
        except ModbusError as err:
            _LOGGER.debug("Following the readings after a write failed: %s", err)
            if self._tracking is tracking:
                self._tracking = None
            return
        self._record(report, started)
        self.async_update_listeners()
        if self._tracking is not tracking:
            return  # a newer write took over while this read was in flight
        now = monotonic()
        # Settled once something has moved and everything holds steady. A
        # reading that never moves is not waited for, but nothing having moved
        # yet is: the inverter may still be waking from standby.
        steady = [self._holds_steady(tracking, key, now) for key in tracking.baseline]
        elapsed = now - tracking.started
        if tracking.moved and all(steady):
            _LOGGER.debug("Readings settled %.1fs after the write", elapsed)
        elif elapsed >= TRACK_BUDGET_SECONDS:
            _LOGGER.debug("Readings still moving %.1fs after the write", elapsed)
        else:
            self._schedule_track(tracking, TRACK_INTERVAL_SECONDS)
            return
        self._tracking = None

    def _holds_steady(
        self, tracking: _Tracking, key: tuple[str, str], now: float
    ) -> bool:
        value = self._reading(*key)
        if value is None:
            return False
        window = tracking.windows.setdefault(key, [])
        window.append((now, value))
        # Keep one sample older than the window, so the window spans it.
        while len(window) >= 2 and now - window[1][0] >= TRACK_STABLE_SECONDS:
            window.pop(0)
        band = max(TRACK_STABLE_MIN_BAND, abs(value) * TRACK_STABLE_TOLERANCE)
        start = tracking.baseline[key]
        # Judged against the same band, so jitter is not read as a real change.
        if start is None or abs(value - start) > max(
            band, abs(start) * TRACK_STABLE_TOLERANCE
        ):
            tracking.moved.add(key)
        values = [reading for _, reading in window]
        return (
            now - window[0][0] >= TRACK_STABLE_SECONDS
            and max(values) - min(values) <= band
        )

    @callback
    def _stop_tracking(self) -> None:
        if self._tracking is not None and self._tracking.cancel is not None:
            self._tracking.cancel()
        self._tracking = None

    @callback
    def _cancel_refreshes(self) -> None:
        for cancel in self._refresh_cancels.values():
            cancel()
        self._refresh_cancels.clear()
        self._pending_rs485_write = None
        self._stop_tracking()
