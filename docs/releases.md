# Release notes

Back to [README](../README.md).

## 2026.12.5.b3 — beta

- Includes the `#344` fix (#350): the diagnostic `last_successful_update` sensor is disabled by default so it no longer produces a state change every poll.
- Includes the `#338` fix: after two consecutive timeouts a sub-system is skipped for five minutes and recorded as failed, so never-answering registers cannot dominate every poll. The cooldown expires and the component is probed again; if everything would be skipped, a full poll is retried once.
- Quality: Gold is complete; `strict-typing`/Platinum remains open.
- Tests: 103 passed with 95.59% coverage; Ruff/format clean.
- Not included: full Platinum, hardware/runtime certification, and root-cause fixes for #344/#345/#323/#277 without new logs/diagnostics.

## 2026.12.5.b2 — beta

- Includes the `#330` fix: no outer whole-poll `wait_for`; per-request `unit_timeout` only; first-component reordering; two-tick/180 s reconnect policy; one lock for polls/writes/readbacks; generation-guarded write readbacks; transition-only repair issue/logs; fixed reauth flow.
- Quality: Gold is complete; `strict-typing`/Platinum remains open.
- Dependency updates in the dev/test harness: `modbus-connection` 4.12.4 → 4.12.8 and `tmodbus` 0.6.2 → 1.1.0. These are not direct imports in this integration; the runtime unit comes from HA's `modbus` integration. `pymodbus` stays 3.13.1 for now: HA's `modbus` integration still expects `pymodbus.pdu.ModbusPDU`, which 3.17.0 removes, so #341 is blocked by the Home Assistant boundary. The manifest has no pip requirements; production still uses the Modbus integration versions HA provides unless HA updates them.
- Tests: 101 passed with 95.80% coverage; Ruff/format clean.
- Not included: full Platinum, hardware/runtime certification, and root-cause fixes for #344/#345/#338/#323/#277 without new logs/diagnostics.

## 2026.12.5.b1 — beta

- Fase 1: no outer whole-poll `wait_for`; per-request `unit_timeout` only; first-component reordering; two-tick/180 s reconnect policy; one lock for polls/writes/readbacks; generation-guarded write readbacks; transition-only repair issue/logs; fixed reauth flow.
- Fase 2: diagnostic `Health status` sensor (`ok` / `degraded` / `link_lost`), the existing Modbus Connection binary sensor, and documentation for data update, use cases, examples and troubleshooting.
- Fase 3: documentation for data update/use cases/troubleshooting/examples and completed quality-scale rules for docs and async dependency; stale-device/discovery rules are exempted (no dynamic devices). Full Platinum still needs strict typing.
- Migration: `poll_timeout` is gone; use `unit_timeout` (default 45 s). Old `poll_timeout` values remain inert in entry data but are ignored; entries without `unit_timeout` use the default.
- Fixed: reauth reloads the entry after updating the device model; reconnect liveness probes have a 10 s total budget, separate from the per-request Modbus timeout; an empty poll report raises a clear `UpdateFailed` instead of an `IndexError`; a first-component timeout polls only the remaining sub-systems, does not re-poll the first, and a failed reorder reconnects immediately instead of doubling the tick; a dismissed connection-lost issue re-opens on the next loss.
- Not included in this beta: full Platinum quality scale, hardware/runtime certification, and root-cause fixes for #344/#345/#330/#338 without new logs/diagnostics.
