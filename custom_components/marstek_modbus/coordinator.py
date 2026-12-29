"""Poll a Marstek Venus battery, its fast and slow sub-systems on their own intervals."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping, Sequence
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
# After this many consecutive timeouts a sub-system is skipped for a cooldown,
# so one never-answering register cannot make every poll take minutes.
UNRESPONSIVE_FAILURE_THRESHOLD = 2
UNRESPONSIVE_COOLDOWN_SECONDS = 300.0

# Repair issue reported in the device health panel when the battery is unreachable.
CONNECTION_LOST_ISSUE_KEY = "connection_lost"


class _ReorderTotalTimeout(ModbusTimeoutError):
    """The first sub-system timed out and the remaining ones did not answer."""


class _PlainTimeoutTotal(ModbusTimeoutError):
    """The whole poll raised a plain TimeoutError with no usable partial report.

    ``modbus_connection`` can leak ``asyncio.TimeoutError`` when its per-request
    wait wins over the transport timeout. That error carries no per-component
    outcome, so it must not be treated like a partial report or ignored; it is
    a total failure and warrants a reconnect.
    """


type MarstekConfigEntry = ConfigEntry[MarstekCoordinator]


class _SkippedComponent(ModbusError):
    """A sub-system skipped while it is in an unresponsive cooldown."""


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
        # Consecutive timeouts per sub-system, and cooldown end for never-answering ones.
        self._component_failures: dict[str, int] = {}
        self._unresponsive: dict[str, float] = {}
        # Sub-systems whose last read failed.
        self.failed: set[str] = set()
        # Explicit link state: only a confirmed/repeated total outage may set this.
        self.link_lost = False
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
                    except (ModbusError, TimeoutError) as err:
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

    def _pollable_names(
        self, names: tuple[str, ...]
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        now = monotonic()
        active = tuple(
            name for name in names if self._unresponsive.get(name, 0.0) <= now
        )
        skipped = tuple(
            name for name in names if self._unresponsive.get(name, 0.0) > now
        )
        return active, skipped

    def _track_poll_outcomes(
        self, names: tuple[str, ...], report: UpdateReport
    ) -> None:
        now = monotonic()
        for name in names:
            if name in report.updated:
                self._component_failures[name] = 0
                self._unresponsive.pop(name, None)
                continue
            error = report.failed.get(name)
            if isinstance(error, _SkippedComponent):
                continue
            if isinstance(error, TimeoutError):
                failures = self._component_failures.get(name, 0) + 1
                self._component_failures[name] = failures
                if failures >= UNRESPONSIVE_FAILURE_THRESHOLD:
                    self._unresponsive[name] = now + UNRESPONSIVE_COOLDOWN_SECONDS

    async def _poll_names(self, names: tuple[str, ...]) -> UpdateReport:
        active, skipped = self._pollable_names(names)
        if not active and skipped:
            # Probe once per poll through the cooldown so a stale false positive
            # cannot make the poll permanently empty.
            active = list(names)
            skipped = ()
        report = await self._poll_names_inner(list(active))
        for name in skipped:
            report.failed[name] = _SkippedComponent(f"{name} skipped: unresponsive")
        self._track_poll_outcomes(names, report)
        return report

    async def _poll_names_inner(self, names: Sequence[str]) -> UpdateReport:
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
        except TimeoutError as err:
            # A plain TimeoutError from the poll is connection-level and carries
            # no per-component report. Try the remaining components first; if
            # they answer, the tick degrades rather than reconnecting.
            if len(names) < 2:
                raise _PlainTimeoutTotal(
                    f"Poll timed out after {names[0]} timeout"
                ) from err
            if (
                self._last_timeout_recovery is not None
                and monotonic() - self._last_timeout_recovery
                < TIMEOUT_RECOVERY_COOLDOWN_SECONDS
            ):
                raise _PlainTimeoutTotal(
                    f"Poll timed out after {names[0]} timeout during recovery cooldown"
                ) from err
            try:
                async with asyncio.timeout(REORDER_BUDGET_SECONDS):
                    report = await self.device.async_poll(names[1:])
            except (TimeoutError, ModbusError) as exc:
                raise _PlainTimeoutTotal(
                    f"Poll timed out after {names[0]} timeout and reordered poll failed"
                ) from exc
            if not report.updated:
                raise _PlainTimeoutTotal(
                    f"Poll timed out after {names[0]} timeout and no "
                    f"sub-system answered in the reordered poll"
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
        now = monotonic()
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
                if isinstance(error, TimeoutError)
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
                    except (ModbusError, TimeoutError) as retry_err:
                        _LOGGER.debug(
                            "Retrying timed-out sub-systems failed for %s: %s",
                            self.config_entry.title,
                            retry_err,
                        )
                    else:
                        # Device.async_poll adds to the report it is given but
                        # never removes an earlier failure, so a retried
                        # sub-system that answered must not stay in ``failed``.
                        for name in retry_names:
                            if name in report.updated:
                                report.failed.pop(name, None)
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
        except _PlainTimeoutTotal as err:
            report = await self._handle_total_timeout(names, err, immediate=True)
            now = monotonic()
        except _ReorderTotalTimeout as err:
            # The first sub-system timed out and none of the rest answered:
            # a confirmed total outage, so reconnect on this tick instead of
            # spending a whole extra tick proving it.
            report = await self._handle_total_timeout(names, err, immediate=True)
            now = monotonic()
        except ModbusTimeoutError as err:
            report = await self._handle_total_timeout(names, err, immediate=False)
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
        self._record(report)
        self.last_success = dt_util.utcnow()
        self._last_timeout_recovery = None
        self._consecutive_connection_ticks = 0
        self._clear_connection_lost()

    async def _handle_total_timeout(
        self, names: tuple[str, ...], err: Exception, *, immediate: bool
    ) -> UpdateReport:
        """Count a total timeout and reconnect when due.

        Plain TimeoutErrors (no per-component report) and a confirmed reorder
        total (the first sub-system timed out and none of the rest answered)
        are reconnected immediately when the recovery cooldown allows it,
        because both indicate a connection-level/total failure. A bare
        ModbusTimeout that is not a confirmed reorder total (for example a
        single-sub-system poll) may be a slow sub-system, so it uses the
        two-tick policy.
        """
        now = monotonic()
        self._consecutive_timeout_ticks += 1
        self._consecutive_connection_ticks = 0
        self._mark_total_failure(names)
        if (
            self._last_timeout_recovery is not None
            and now - self._last_timeout_recovery < TIMEOUT_RECOVERY_COOLDOWN_SECONDS
        ):
            raise UpdateFailed(f"Error talking to the battery: {err}") from err
        if (
            not immediate
            and self._consecutive_timeout_ticks < REQUIRED_CONSECUTIVE_TIMEOUTS
        ):
            raise UpdateFailed(f"Error talking to the battery: {err}") from err
        return await self._reconnect_and_poll(names, err)

    def _mark_total_failure(self, names: Sequence[str]) -> None:
        """Record a total tick as degraded without claiming a lost connection."""
        self.failed.update(names)

    def _record(self, report: UpdateReport) -> None:
        for name in sorted(report.failed.keys() - self.failed):
            _LOGGER.warning("Failed to read %s: %s", name, report.failed[name])
        self.failed -= report.updated
        self.failed |= report.failed.keys()

    async def async_write(self, component: str, field: str, value: Any) -> None:
        """Write a field, then read its sub-system back once the device settles."""
        async with self._busy:
            try:
                await getattr(self.device, component).write(field, value)
            except ModbusError as err:
                raise HomeAssistantError(f"Error writing {field}: {err}") from err
            if component in self.polled:
                if component == "control" and field == "rs485_control_mode":
                    self._pending_rs485_write = (value, object())
                self._schedule_component_refresh(component)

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
            if self._unresponsive.get(component, 0.0) > monotonic():
                _LOGGER.debug("Skipping readback for %s: cooling down", component)
                if pending is not None and self._pending_rs485_write is pending:
                    self._pending_rs485_write = None
                return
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
            self._record(report)
            self.async_update_listeners()

    @callback
    def _cancel_refreshes(self) -> None:
        for cancel in self._refresh_cancels.values():
            cancel()
        self._refresh_cancels.clear()
        self._pending_rs485_write = None
