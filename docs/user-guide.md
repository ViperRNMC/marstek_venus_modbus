# User guide

Back to [README](../README.md).

## Polling intervals

The integration uses intelligent polling with configurable intervals per entity type to balance responsiveness and network load.

Recent versions use two polling classes instead of four. The coordinator still respects per-entity priorities, but the user-facing options are simplified to the intervals that matter most.

**Configurable via Options UI:**
- **High priority** (default: 10 seconds) - Fast-changing sensors such as power, voltage, current, SOC and state entities
- **Low priority** (default: 60 seconds) - Slower-changing sensors such as totals, diagnostics, firmware and device information

Notes:
- The coordinator will combine adjacent due registers into a single block read when possible.
- If a block read fails, the integration falls back to individual reads for the affected entities.
- Disabled entities are normally skipped, except when they are required as dependencies for calculated sensors.

## Timeouts

Each individual Modbus request is bounded by `unit_timeout` (default 45 seconds). There is no separate whole-poll timeout: the shared Modbus connection and `modbus-connection` apply the per-request timeout, so a slow sub-system is reported as failed in the partial poll instead of cancelling the whole tick. Slow or flaky WiFi bridges such as the Elfin EW11 can need more time; raise `unit_timeout` under **Settings → Devices & Services → Marstek Venus Modbus → Configure → Connection** (or reconfigure the integration).

## Health status and diagnostics

- The diagnostic sensor **Health status** reports `ok`, `degraded` (at least one sub-system failed but the poll recovered) or `link_lost` (the last poll did not succeed).
- The diagnostic binary sensor **Modbus Connection** is off when the last poll did not succeed, so it can be used directly in automations.
- A repair issue is opened when the connection is lost and cleared after a successful poll. Repeated failed ticks stay at debug level; the warning and issue are emitted on the transition only.
- Logs distinguish a first-component timeout (reordered behind the rest, no disconnect) from a confirmed total loss or connection error (reconnect after the required consecutive ticks and 180 s cooldown). See the troubleshooting section for what to include in a bug report.

## Data update

- Fast groups (power, voltage, current, SOC, state) are polled every 10 seconds by default; slow groups (totals, diagnostics, firmware, device information) every 60 seconds. Both intervals are configurable.
- A poll returns a partial report when a sub-system times out: the healthy sub-systems update, the failed one becomes unavailable, and the health sensor shows `degraded`. Only a poll where nothing answers becomes `link_lost` and raises `UpdateFailed`.
- `last_successful_update` keeps the last successful full/partial poll time; it is not reset by a temporary failure. It is a diagnostic timestamp, not a health guarantee. It is disabled by default to avoid log noise; it can be re-enabled in the entity registry.
- A reload or restart does not clear the last-known values; restored/total sensors keep their last value while the battery is unreachable.
- Writes are acknowledged by the device, then the written sub-system is read back after 3.5 seconds. A readback mismatch logs a warning but does not revert the write.

## Use cases

- **Monitoring:** dashboards with SOC, power, voltage/current, temperatures, inverter state and the health status; the binary Modbus Connection sensor is useful for presence/link automations.
- **Energy/statistics:** HA long-term statistics and the energy dashboard can use the power/energy sensors; totals are restored across restarts where applicable.
- **Automations:** react to `health_status` (`degraded`/`link_lost`), the connection binary sensor, or alerts from the repair issue; use the diagnostic entities to avoid extra polling.
- **Export:** Home Assistant dashboards/statistics and the integration's diagnostic data (with serial/MAC scrubbing) are the supported export paths; there is no separate cloud export.

## Examples

```yaml
# Dashboard: show battery state and link/health diagnostics
type: vertical-stack
cards:
  - type: entities
    entities:
      - sensor.marstek_battery_soc
      - sensor.marstek_battery_power
      - binary_sensor.marstek_modbus_connection
      - sensor.marstek_battery_health_status
  - type: conditional
    conditions:
      - condition: state
        entity: sensor.marstek_battery_health_status
        state: "degraded"
    card:
      type: markdown
      content: "One or more sub-systems are degraded; the rest of the integration is still updating."
```

```yaml
# Automation: notify on a real link loss, not on a transient degraded tick
alias: Marstek link lost
trigger:
  - platform: state
    entity_id: sensor.marstek_battery_health_status
    from: "ok"
    to: "link_lost"
action:
  - service: notify.notify
    data:
      message: "Marstek battery link lost"
```

The examples use the `marstek_battery` prefix for battery/health entities; the connection binary sensor uses `binary_sensor.marstek_modbus_connection`. Replace the battery prefix with the prefix of your device/entry title. `sensor.marstek_battery_health_status` follows the same prefix as the battery entities. The health sensor is diagnostic, so show it in your dashboard via the entity's visibility/settings if it is not already visible.

## Troubleshooting

1. Check **Health status** and **Modbus Connection** first. `ok` with stale values usually means the poll/interval is too slow for the entity; `degraded` means one sub-system is failing; `link_lost` means the last poll failed.
2. Open the integration logs (Settings → System → Logs, or the integration's logs). Include the timestamp, health state, and the first/last error lines. For a bug report, attach **Diagnostics** after scrubbing serial/MAC data; the diagnostics intentionally omit personal registers.
3. Timeouts: raise `unit_timeout` for slow WiFi bridges (e.g. Elfin EW11), not a new whole-poll timeout. A first-component timeout is followed by a poll of the remaining sub-systems (the first is marked failed), not a second full poll; a failed reorder reconnects immediately. A plain `TimeoutError` from the poll (no per-component report, e.g. a leaked `asyncio.TimeoutError`) is treated as a connection-level failure and reconnects immediately, subject to the 180 s recovery cooldown. Repeated confirmed Modbus loss reconnects after two ticks and the same cooldown.
4. RS485 control mode: an acknowledged write that the battery ignores logs a readback warning. Check the switch state and the device firmware; a write followed by another control write can supersede the readback.
5. #330/#323/#277/#345 still need logs/diagnostics from the affected setup before a root cause can be confirmed. #344 and #338 have fixes in this branch; if you see a regression, send the same diagnostics. This documentation does not claim hardware/runtime coverage for those cases.


**Polling worst case:** per-request `unit_timeout` can still stack for many distinct slow components, holding `_busy` and blocking writes/readbacks. A component that times out twice is skipped for 300 s, so one offender no longer stacks a full `unit_timeout` every tick. A full tick where every component would be skipped still probes once; the reorder poll has a 15 s budget and the reconnect probe 10 s. There is no global poll timeout by design, but the 2-strike/300 s skip and these probe budgets bound the common cases. Keep `unit_timeout` modest and treat a hung link as a recovery issue.
