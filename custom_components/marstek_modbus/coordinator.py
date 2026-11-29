"""Poll a Marstek Venus battery, its fast and slow sub-systems on their own intervals."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field as dataclass_field
from datetime import datetime, timedelta
from functools import partial
from time import monotonic
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HassJob, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from modbus_connection import ModbusError, ModbusTimeoutError
from modbus_connection.model import UpdateReport

from .const import DEFAULT_SCAN_INTERVALS, DOMAIN
from .venus import VenusDevice

_LOGGER = logging.getLogger(__name__)

# How long after a write the written sub-system is read back.
POST_WRITE_REFRESH_SECONDS = 3.5
TIMEOUT_RECOVERY_COOLDOWN_SECONDS = 180.0
# Consecutive ticks with timeout(s) before a hard reconnect is attempted.
REQUIRED_CONSECUTIVE_TIMEOUTS = 2
RECONNECT_PROBE_ATTEMPTS = 3
RECONNECT_PROBE_DELAY_SECONDS = 0.3
# Total budget for reconnect liveness probes, separate from the per-request Modbus timeout.
RECONNECT_PROBE_BUDGET_SECONDS = 10.0
# Budget for the follow-up poll that moves a slow first sub-system behind the rest.
REORDER_BUDGET_SECONDS = 15.0

# Repair issue reported in the device health panel when the battery is unreachable.
CONNECTION_LOST_ISSUE_KEY = "connection_lost"


class _ReorderTotalTimeout(ModbusTimeoutError):
    """The first sub-system timed out and the remaining ones did not answer."""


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
        # Set when the first component timed out and was handled by a rest-only
        # reorder; it must not be retried by the generic timed-out retry.
        self._reorder_first: str | None = None
        self._consecutive_timeout_ticks: int = 0
        self._consecutive_connection_ticks: int = 0
        self._refresh_cancels: dict[str, Callable[[], None]] = {}
        self._refresh_generations: dict[str, int] = {}
        self._pending_rs485_write: tuple[int, object] | None = None
        self._connection_lost_reported = False
        # Serialise polls, writes and write-readbacks on the shared Modbus unit.
        self._busy = asyncio.Lock()
        # When the battery last answered (for the last-successful-update sensor).
        self.last_success: datetime | None = None
        # Explicit link state: only a confirmed/repeated total outage may set this.
        self.link_lost = False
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

    def _connection_lost_issue_id(self) -> str:
        """Return the issue id for this entry's connection-lost repair issue."""
        return f"{self.config_entry.entry_id}_{CONNECTION_LOST_ISSUE_KEY}"

    def _report_connection_lost(self, err: Exception) -> None:
        """Log a warning and open the health-panel repair issue once.

        The issue is created and the warning logged only on the transition into
        lost state. Repeated ticks while it is still active stay debug-level so
        a flaky link does not flood the log.
        """
        registry = ir.async_get(self.hass)
        issue = registry.async_get_issue(DOMAIN, self._connection_lost_issue_id())
        if issue is not None and (
            issue.dismissed_version is not None or not self._connection_lost_reported
        ):
            # A dismissed issue keeps its version in the registry; delete it
            # and create a fresh one rather than resurrecting the old entity.
            registry.async_delete(DOMAIN, self._connection_lost_issue_id())
            self._connection_lost_reported = False
            issue = None
        if self._connection_lost_reported:
            issue = registry.async_get_issue(DOMAIN, self._connection_lost_issue_id())
            if issue is not None and issue.dismissed_version is None:
                _LOGGER.debug(
                    "Cannot reach the battery (%s at %s:%s): %s",
                    self.config_entry.title,
                    self.config_entry.data.get("host"),
                    self.config_entry.data.get("port"),
                    err,
                )
                return
            if issue is not None:
                registry.async_ignore(
                    DOMAIN, self._connection_lost_issue_id(), ignore=False
                )
            self._connection_lost_reported = False
        self._connection_lost_reported = True
        self.link_lost = True
        _LOGGER.warning(
            "Cannot reach the battery (%s at %s:%s): %s",
            self.config_entry.title,
            self.config_entry.data.get("host"),
            self.config_entry.data.get("port"),
            err,
        )
        registry = ir.async_get(self.hass)
        registry.async_get_or_create(
            DOMAIN,
            self._connection_lost_issue_id(),
            is_fixable=False,
            is_persistent=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key="connection_lost",
            translation_placeholders={
                "title": self.config_entry.title,
                "host": str(self.config_entry.data.get("host")),
                "port": str(self.config_entry.data.get("port")),
            },
        )
        # Push the new link state to sensors immediately; the next successful
        # poll would otherwise be the first update after a reconnect failure.
        self.async_update_listeners()

    def _clear_connection_lost(self) -> None:
        """Remove the repair issue when the battery answers again."""
        self._connection_lost_reported = False
        self.link_lost = False
        registry = ir.async_get(self.hass)
        if (
            registry.async_get_issue(DOMAIN, self._connection_lost_issue_id())
            is not None
        ):
            registry.async_delete(DOMAIN, self._connection_lost_issue_id())
            _LOGGER.info(
                "Connection restored for %s at %s",
                self.config_entry.title,
                dt_util.now().isoformat(),
            )

    async def _hard_reconnect(self) -> None:
        """Drop the link, then verify the link with a single cheap read.

        The link reconnects lazily on the next request, so this is an explicit
        liveness probe: one read of the battery sub-system after a fresh
        connection, retried a few times. Raises ``ModbusTimeoutError`` if the
        battery still does not answer.
        """
        try:
            await self.device.modbus_unit.disconnect()
        except Exception as disconnect_err:
            _LOGGER.debug("Disconnect before reconnect failed: %s", disconnect_err)
        try:
            async with asyncio.timeout(RECONNECT_PROBE_BUDGET_SECONDS):
                for attempt in range(1, RECONNECT_PROBE_ATTEMPTS + 1):
                    try:
                        await self.device.battery.async_update()
                        return
                    except ModbusError as err:
                        _LOGGER.debug(
                            "Liveness probe attempt %d failed: %s", attempt, err
                        )
                    if attempt < RECONNECT_PROBE_ATTEMPTS:
                        await asyncio.sleep(RECONNECT_PROBE_DELAY_SECONDS)
        except TimeoutError as exc:
            raise ModbusTimeoutError(
                f"Reconnect probe budget exceeded for {self.config_entry.title}"
            ) from exc
        raise ModbusTimeoutError(
            f"Battery did not answer after reconnect: {self.config_entry.title}"
        )

    async def _poll_names(self, names: tuple[str, ...]) -> UpdateReport:
        self._reorder_first = None
        """Poll sub-systems, moving a first timeout behind the rest.

        ``Device.async_poll`` raises ``ModbusTimeoutError`` when the first read
        times out before anything answered, even if the remaining sub-systems
        would answer. Instead of re-polling the full list with the first
        sub-system last (which can double the per-tick latency), poll the
        remaining sub-systems only. If they answer, the first one is recorded
        as failed and the tick degrades; if they do not, this is a total
        outage and a dedicated error lets the caller reconnect immediately.
        The follow-up poll has its own budget so a dead link cannot turn one
        tick into two full per-request timeouts.
        """
        try:
            return await self.device.async_poll(names)
        except ModbusTimeoutError as err:
            if len(names) < 2:
                raise
            if (
                self._last_timeout_recovery is not None
                and monotonic() - self._last_timeout_recovery
                < TIMEOUT_RECOVERY_COOLDOWN_SECONDS
            ):
                # Inside the recovery cooldown, do not spend an extra poll
                # guessing whether the first component is slow; the tick will
                # fail fast and the next tick is allowed to reorder.
                raise
            try:
                async with asyncio.timeout(REORDER_BUDGET_SECONDS):
                    report = await self.device.async_poll(names[1:])
            except (TimeoutError, ModbusError) as exc:
                raise _ReorderTotalTimeout(
                    f"Reordered poll failed after {names[0]} timeout"
                ) from exc
            if not report.updated:
                raise _ReorderTotalTimeout(
                    f"Reordered poll found no updated sub-system after "
                    f"{names[0]} timeout"
                ) from err
            report.failed[names[0]] = err
            self._reorder_first = names[0]
            return report

    async def _async_update_data(self) -> None:
        async with self._busy:
            await self._async_update_data_impl()

    async def _reconnect_and_poll(
        self, names: tuple[str, ...], err: Exception
    ) -> UpdateReport:
        """Reconnect once, then retry the full poll with backoff bookkeeping."""
        self._last_timeout_recovery = monotonic()
        try:
            await self._hard_reconnect()
        except ModbusError as probe_err:
            self._report_connection_lost(probe_err)
            raise UpdateFailed(
                f"Error talking to the battery after reconnect: {probe_err}"
            ) from probe_err
        try:
            report = await self._poll_names(names)
        except (ModbusError, TimeoutError) as retry_err:
            self._report_connection_lost(retry_err)
            raise UpdateFailed(
                f"Error talking to the battery after reconnect: {retry_err}"
            ) from retry_err
        _LOGGER.debug(
            "Modbus timeout/connection recovered after reconnect for %s: %s "
            "(%d sub-systems updated, %d failed)",
            self.config_entry.title,
            err,
            len(report.updated),
            len(report.failed),
        )
        if report.updated:
            # The link is back. Remaining per-sub-system failures are retried by
            # the normal poll path; do not let them arm a hard reconnect on the
            # next tick (that would skip the first-component reorder) and do
            # not keep the reorder cooldown from the failed pre-reconnect poll.
            self._consecutive_timeout_ticks = 0
            self._last_timeout_recovery = None
        return report

    async def _async_update_data_impl(self) -> None:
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
            report = await self._poll_names(names)
            timed_out = tuple(
                name
                for name, error in report.failed.items()
                if isinstance(error, ModbusTimeoutError)
            )
            now = monotonic()
            if timed_out:
                if report.updated:
                    # A partial answer means at least one sub-system is alive;
                    # do not let partial ticks arm a hard reconnect or skip the
                    # first-component reorder on the next full poll.
                    self._consecutive_timeout_ticks = 0
                else:
                    self._consecutive_timeout_ticks += 1
            else:
                self._consecutive_timeout_ticks = 0
            if timed_out:
                # A reorder already recorded the first component as failed and
                # polled the rest; retrying it would duplicate its timeout.
                retry_names = tuple(
                    name for name in timed_out if name != self._reorder_first
                )
                if retry_names:
                    try:
                        report = await self.device.async_poll(
                            retry_names, report=report
                        )
                    except ModbusError as retry_err:
                        _LOGGER.debug(
                            "Retrying timed-out sub-systems failed for %s: %s",
                            self.config_entry.title,
                            retry_err,
                        )
                    else:
                        recovered = sum(name in report.updated for name in retry_names)
                        _LOGGER.debug(
                            "Retried %d timed-out sub-systems for %s "
                            "(%d recovered, %d still failed)",
                            len(retry_names),
                            self.config_entry.title,
                            recovered,
                            len(retry_names) - recovered,
                        )
                else:
                    _LOGGER.debug(
                        "Skipping retry of reordered first component %s for %s",
                        self._reorder_first,
                        self.config_entry.title,
                    )
        except _ReorderTotalTimeout as err:
            now = monotonic()
            self._consecutive_timeout_ticks += 1
            self._consecutive_connection_ticks = 0
            self._mark_total_failure(names)
            if (
                self._last_timeout_recovery is not None
                and now - self._last_timeout_recovery
                < TIMEOUT_RECOVERY_COOLDOWN_SECONDS
            ):
                raise UpdateFailed(f"Error talking to the battery: {err}") from err
            if self._consecutive_timeout_ticks < REQUIRED_CONSECUTIVE_TIMEOUTS:
                raise UpdateFailed(f"Error talking to the battery: {err}") from err
            report = await self._reconnect_and_poll(names, err)
            now = monotonic()
        except ModbusTimeoutError as err:
            now = monotonic()
            self._consecutive_timeout_ticks += 1
            self._consecutive_connection_ticks = 0
            self._mark_total_failure(names)
            if (
                self._last_timeout_recovery is not None
                and now - self._last_timeout_recovery
                < TIMEOUT_RECOVERY_COOLDOWN_SECONDS
            ):
                raise UpdateFailed(f"Error talking to the battery: {err}") from err
            if self._consecutive_timeout_ticks < REQUIRED_CONSECUTIVE_TIMEOUTS:
                raise UpdateFailed(f"Error talking to the battery: {err}") from err
            report = await self._reconnect_and_poll(names, err)
            now = monotonic()
        except ModbusError as err:
            self._consecutive_timeout_ticks = 0
            self._consecutive_connection_ticks += 1
            self._mark_total_failure(names)
            if (
                self._last_timeout_recovery is not None
                and now - self._last_timeout_recovery
                < TIMEOUT_RECOVERY_COOLDOWN_SECONDS
            ):
                raise UpdateFailed(f"Error talking to the battery: {err}") from err
            if self._consecutive_connection_ticks < 2:
                raise UpdateFailed(f"Error talking to the battery: {err}") from err
            report = await self._reconnect_and_poll(names, err)
            now = monotonic()
        if not report.failed:
            self._consecutive_timeout_ticks = 0
        if not report.updated:
            errors = list(report.failed.values())
            if not errors:
                self._mark_total_failure(names)
                raise UpdateFailed("Empty poll report: no sub-system updated or failed")
            self._report_connection_lost(errors[0])
            raise UpdateFailed(f"No sub-system answered: {errors[0]}") from errors[0]
        for group in due:
            self._last_polled[group] = now
        self._record(report, started)
        self.last_success = dt_util.utcnow()
        self._last_timeout_recovery = None
        self._consecutive_connection_ticks = 0
        self._clear_connection_lost()

    def _mark_total_failure(self, names: Sequence[str]) -> None:
        """Record a total tick as degraded without claiming a lost connection."""
        self.failed.update(names)

    def _record(self, report: UpdateReport, started: float) -> None:
        for name in sorted(report.failed.keys() - self.failed):
            _LOGGER.warning("Failed to read %s: %s", name, report.failed[name])
        self.failed -= report.updated
        self.failed |= report.failed.keys()
        for name in report.updated:
            self.read_at[name] = started

    async def async_write(self, component: str, field: str, value: Any) -> None:
        """Write a field, then read its sub-system back once the device settles."""
        async with self._busy:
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
        generation = self._refresh_generations.get(component, 0) + 1
        self._refresh_generations[component] = generation
        self._refresh_cancels[component] = async_call_later(
            self.hass,
            POST_WRITE_REFRESH_SECONDS,
            HassJob(
                partial(
                    self._async_refresh_component, component, generation=generation
                ),
                cancel_on_shutdown=True,
            ),
        )

    async def _async_refresh_component(
        self, component: str, _now: Any, generation: int | None = None
    ) -> None:
        if (
            generation is not None
            and self._refresh_generations.get(component) != generation
        ):
            return
        async with self._busy:
            if (
                generation is not None
                and self._refresh_generations.get(component) != generation
            ):
                return
            self._refresh_cancels.pop(component, None)
            pending = self._pending_rs485_write if component == "control" else None
            started = monotonic()
            try:
                report = await self.device.async_poll((component,))
            except (ModbusError, TimeoutError) as err:
                _LOGGER.debug(
                    "Reading %s back after a write failed: %s", component, err
                )
                if pending is not None and self._pending_rs485_write is pending:
                    self._pending_rs485_write = None
                return
            if (
                generation is not None
                and self._refresh_generations.get(component) != generation
            ):
                return
            if pending is not None and self._pending_rs485_write is pending:
                self._pending_rs485_write = None
                actual = self.device.control.rs485_control_mode
                if (
                    component in report.updated
                    and actual is not None
                    and actual != pending[0]
                ):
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
