# Marstek Venus Battery - Home Assistant Integration

[![GitHub Release](https://img.shields.io/github/v/release/ViperRNMC/marstek_venus_modbus)](https://github.com/ViperRNMC/marstek_venus_modbus/releases)
[![GitHub Issues](https://img.shields.io/github/issues/ViperRNMC/marstek_venus_modbus)](https://github.com/ViperRNMC/marstek_venus_modbus/issues)
[![Quality Scale](https://img.shields.io/badge/quality%20scale-gold-D4AF37)](custom_components/marstek_modbus/quality_scale.yaml)
[![Downloads](https://img.shields.io/github/downloads/ViperRNMC/marstek_venus_modbus/total)](https://github.com/ViperRNMC/marstek_venus_modbus/releases)

This is a custom HACS-compatible integration for Marstek Venus battery systems, using **Modbus TCP** via an RS485-to-WiFi gateway or direct Ethernet where supported (e.g. Venus E3). No YAML required. The integration provides sensors, switches and number controls to monitor and manage the battery directly from Home Assistant.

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


### 🧩 Requirements

- A configured **Modbus RTU to Modbus TCP bridge** connected to the battery's RS485 port
     - Alternativly: Ethernet Connection to Battery with Modbus TCP support
- The IP address, port of the Modbus TCP (usually port 502) and Unit ID (also called Slave ID).
- Home Assistant Core 2026.10 or later
- HACS installed


### 🔧 Features

- Native Modbus TCP polling over Home Assistant's shared Modbus connection, with a typed register map built on [modbus-connection](https://github.com/home-assistant-libs/modbus-connection)
- Polling is handled centrally via the DataUpdateCoordinator, with a fast and a slow interval
- Adjacent registers are read in one Modbus request. Registers of disabled entities are not read
- Each sub-system (battery, grid, temperatures, …) is read on its own: if the battery refuses one, only its entities become unavailable
- Configurable scan intervals via the integration options UI
- Dependency entities are always polled, even if the related entity is disabled
- Fully asynchronous operation for optimal performance and responsiveness
- Sensors for voltage, current, SOC, power, energy, and fault/alarm status (combined bits)
- Diagnostic entities for communication health, firmware version, BLE MAC address and communication-module firmware
- Switches for force charge/discharge control
- Adjustable charge/discharge power (model-dependent, up to 2500W)
- Entities grouped under a device in Home Assistant
- Select entity support for multi-state control (e.g., force mode)
- Select entity for control modes (e.g., force mode, grid standard)
- Backup mode control and charge/discharge to SOC included
- Includes calculated sensors: round-trip efficiency (total/monthly) and stored energy
- Includes cycle sensors: native cycle counter (where available) and calculated cycle count (`discharged_energy / capacity`)
- Reset button to allow manual reset of the battery management system via Home Assistant
- Some advanced sensors are disabled by default to keep the UI clean
- UI-based configuration (Config Flow)
- Fully local, no cloud required


## 🔒 Privacy and data handling

- **No cloud, telemetry or analytics.** The integration contains no code that sends data to Marstek, to Home Assistant Cloud or to any third party. It only sends Modbus TCP requests to the IP address and port you enter — your own gateway/battery on your network — and reads the registers that back its entities. Values stay in your Home Assistant instance.
- **No credentials to store.** There is no password or API token; the configuration only holds connection details (host, port, unit ID and timeouts).
- **Diagnostics** (what you download when you request it) contains the last-poll state and a raw register map, with the battery's serial number and Bluetooth MAC address removed (registers 31200–31209, 30304–30309 and 30402–30407). It does not contain the host address or any credentials. Registers can still be device-specific, so review them before sharing publicly.
- **Cloud status sensor:** this is a value read from the battery's register (30302), not a connection to Marstek's cloud.
- **Separate services:** HACS and Home Assistant update checks are external to this integration and follow their own privacy policies.


## 🚀 Installation

1. Add this repository to HACS **Integrations → Custom repositories**
[![Add repository to HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ViperRNMC&repository=marstek_venus_modbus&category=integration)
2. Install the “Marstek Venus Modbus” integration
3. Restart Home Assistant
4. Add the integration via **Settings → Devices & Services**
[![Open your Home Assistant instance and show the integration](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=marstek_modbus)  
5. Enter the connection details:
   - IP address of your Modbus TCP gateway
   - Port (default: 502)
   - Unit ID / Slave ID (default: 1, valid range: 1-255)
  - Device version (`A`, `D`, `E v1/v2`, `E v3` or `E Max`)


## ⚙️ Configuration

### Configuration parameters

| Parameter | Type | Default | Description |
|---|---|---|---|
| `host` | IP/host | — (required) | IP address of the Modbus TCP gateway |
| `port` | integer | `502` | TCP port of the Modbus gateway |
| `unit_id` | integer (1-255) | `1` | Modbus unit ID / slave ID |
| `device_version` | enum | `E v1/v2` | Battery model: `A`, `D`, `E v1/v2`, `E v3`, `E Max` |
| `unit_timeout` | number (seconds) | `45` | Timeout for a single Modbus request, including reconnect/lazy reconnect |
| `high` | number (seconds) | `10` | Polling interval for fast-changing sensors (power, voltage, current, SOC, state) |
| `low` | number (seconds) | `60` | Polling interval for slow sensors (totals, diagnostics, firmware, device info) |

### Polling Intervals

The integration uses intelligent polling with configurable intervals per entity type to balance responsiveness and network load.

Recent versions use two polling classes instead of four. The coordinator still respects per-entity priorities, but the user-facing options are simplified to the intervals that matter most.

**Configurable via Options UI:**
- **High priority** (default: 10 seconds) - Fast-changing sensors such as power, voltage, current, SOC and state entities
- **Low priority** (default: 60 seconds) - Slower-changing sensors such as totals, diagnostics, firmware and device information

Notes:
- The coordinator will combine adjacent due registers into a single block read when possible.
- If a block read fails, the integration falls back to individual reads for the affected entities.
- Disabled entities are normally skipped, except when they are required as dependencies for calculated sensors.

### Timeouts

Each individual Modbus request is bounded by `unit_timeout` (default 45 seconds). There is no separate whole-poll timeout: the shared Modbus connection and `modbus-connection` apply the per-request timeout, so a slow sub-system is reported as failed in the partial poll instead of cancelling the whole tick. Slow or flaky WiFi bridges such as the Elfin EW11 can need more time; raise `unit_timeout` under **Settings → Devices & Services → Marstek Venus Modbus → Configure → Connection** (or reconfigure the integration).

### Health status and diagnostics

- The diagnostic sensor **Health status** reports `ok`, `degraded` (at least one sub-system failed but the poll recovered) or `link_lost` (the last poll did not succeed).
- The diagnostic binary sensor **Modbus Connection** is off when the last poll did not succeed, so it can be used directly in automations.
- A repair issue is opened when the connection is lost and cleared after a successful poll. Repeated failed ticks stay at debug level; the warning and issue are emitted on the transition only.
- Logs distinguish a first-component timeout (reordered behind the rest, no disconnect) from a confirmed total loss or connection error (reconnect after the required consecutive ticks and 180 s cooldown). See the troubleshooting section for what to include in a bug report.

### Data update

- Fast groups (power, voltage, current, SOC, state) are polled every 10 seconds by default; slow groups (totals, diagnostics, firmware, device information) every 60 seconds. Both intervals are configurable.
- A poll returns a partial report when a sub-system times out: the healthy sub-systems update, the failed one becomes unavailable, and the health sensor shows `degraded`. Only a poll where nothing answers becomes `link_lost` and raises `UpdateFailed`.
- `last_successful_update` keeps the last successful full/partial poll time; it is not reset by a temporary failure. It is a diagnostic timestamp, not a health guarantee.
- A reload or restart does not clear the last-known values; restored/total sensors keep their last value while the battery is unreachable.
- Writes are acknowledged by the device, then the written sub-system is read back after 3.5 seconds. A readback mismatch logs a warning but does not revert the write.

### Use cases

- **Monitoring:** dashboards with SOC, power, voltage/current, temperatures, inverter state and the health status; the binary Modbus Connection sensor is useful for presence/link automations.
- **Energy/statistics:** HA long-term statistics and the energy dashboard can use the power/energy sensors; totals are restored across restarts where applicable.
- **Automations:** react to `health_status` (`degraded`/`link_lost`), the connection binary sensor, or alerts from the repair issue; use the diagnostic entities to avoid extra polling.
- **Export:** Home Assistant dashboards/statistics and the integration's diagnostic data (with serial/MAC scrubbing) are the supported export paths; there is no separate cloud export.

### Examples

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

### Troubleshooting

1. Check **Health status** and **Modbus Connection** first. `ok` with stale values usually means the poll/interval is too slow for the entity; `degraded` means one sub-system is failing; `link_lost` means the last poll failed.
2. Open the integration logs (Settings → System → Logs, or the integration's logs). Include the timestamp, health state, and the first/last error lines. For a bug report, attach **Diagnostics** after scrubbing serial/MAC data; the diagnostics intentionally omit personal registers.
3. Timeouts: raise `unit_timeout` for slow WiFi bridges (e.g. Elfin EW11), not a new whole-poll timeout. A first-component timeout is followed by a poll of the remaining sub-systems (the first is marked failed), not a second full poll; a failed reorder reconnects immediately. Repeated confirmed loss reconnects after two ticks and a 180 s cooldown.
4. RS485 control mode: an acknowledged write that the battery ignores logs a readback warning. Check the switch state and the device firmware; a write followed by another control write can supersede the readback.
5. Known issues #344/#345/#330/#338 need logs/diagnostics from the affected setup before a root cause can be confirmed. This README does not claim hardware/runtime coverage for those cases.


**Polling worst case:** per-request `unit_timeout` can stack for N timed-out sub-systems. The integration intentionally does not cancel a whole poll, because that would discard the partial report; with N components at 45 s a tick can therefore take roughly N×45 s and hold `_busy`, blocking writes/readbacks. Keep `unit_timeout` modest and treat a hung link as a recovery issue; there is no global poll timeout by design.

## ✅ Tested Devices for Modbus TCP

The Marstek Venus Modbus integration has been tested with the following hardware:
- Elfin EW11 WiFi to RS485 Converter
- PUSR DR134 Modbus Gateway
- Waveshare RS485 to RJ45 Ethernet Converter
- M5Stack RS485 + Atom S3 Lite [#25](https://github.com/ViperRNMC/marstek_venus_modbus/issues/25)
- A/D/E-v3 with ethernet cable (no adapter required) [#46](https://github.com/ViperRNMC/marstek_venus_modbus/issues/46#issuecomment-3631312782) [#106](https://github.com/ViperRNMC/marstek_venus_modbus/issues/106)


## ⚠️ Known Issues / Bugs

- **User Work Mode (AI Optimized) not reflected correctly**  
  Setting `User Work Mode` to `2 (Trade Mode)` in Home Assistant may not correctly show the updated state.  
  The Marstek app shows the correct mode, but Home Assistant may continue to display the previous state due to a discrepancy in the Modbus register response.  
  This is a known issue with the current Modbus firmware and integration handling.


## 📘 Modbus Registers Used

Register definitions live in `custom_components/marstek_modbus/venus/components.py`, one class per sub-system. `venus/device.py` puts the sub-systems together per model.

Below is a per-key table showing descriptive fields and the register each model uses.

| Key / Name                        | Description                                | Type    | Bytes | Scale  | Unit | a     | d     | e_v12 | e_v3  | e_max |
|:----------------------------------|:-------------------------------------------|:--------|:-----:|:------:|:----:|:-----:|:-----:|:------:|:-----:|:-----:|
| device_name                       | Device name (string)                       | char    | 20   | -      | -    | 31000 | 31000 | 31000 | 31000 |
| sn_code                           | Device serial / SN code                    | char    | 20   | -      | -    |       |       | 31200 |       |
| software_version                  | Device software version                    | uint16  | 2    | 0.01   | -    |       |       | 31100 |       |
| bms_version                       | BMS firmware version                       | uint16  | 2    | -      | -    | 30204 | 30204 | 31102 | 30204 |
| vms_version                       | VMS firmware version                       | uint16  | 2    | -      | -    | 30202 | 30202 |       | 30202 |
| ems_version                       | EMS firmware version (special formatting)  | uint16  | 2    | 1      | -    | 30200 | 30200 | 31101 | 30200 |
| firmware_version                  | Combined firmware version string           | calculated | - | - | - |  |  |  |  |
| ble_mac_address                   | BLE MAC address                            | mac     | 12   | -      | -    | 30304 | 30304 | 30402 | 30304 |
| comm_module_firmware              | Communication module firmware              | char    | 12   | -      | -    | 30350 | 30350 | 30800 | 30350 |
| wifi_signal_strength              | WiFi RSSI                                  | uint16  | 2    | -1     | dBm  | 30303 | 30303 | 30303 | 30303 |
| bluetooth_status                  | Bluetooth connectivity/status              | uint16  | 2    | -      | -    | 30301 | 30301 | 30301 | 30301 |
| wifi_status (binary)              | WiFi connected (0/1)                       | uint16  | 2    | 1      | -    | 30300 | 30300 | 30300 | 30300 |
| cloud_status (binary)             | Cloud connected (0/1)                      | uint16  | 2    | 1      | -    | 30302 | 30302 | 30302 | 30302 |
| battery_soc                       | State of charge                            | uint16  | 2    | 0.1/1  | %    | 34002 | 34002 | 32104 | 34002 |
| battery_total_energy              | Total stored energy                        | uint16  | 2    | 0.001  | kWh  | 32105 | 32105 | 32105 | 32105 |
| battery_voltage                   | Battery voltage                            | uint16  | 2    | 0.01   | V    | 30100 | 30100 | 32100 | 30100 |
| battery_current                   | Battery current                            | int16   | 2    | 0.1/0.01| A   | 30101 | 30101 | 32101 | 30101 |
| battery_power                     | Battery power                              | int16/32| 2/4  | 1      | W    | 30001 | 30001 | 32102 | 30001 |
| total_charging_energy             | Total charging energy                      | uint32  | 4    | 0.01   | kWh  | 33000 | 33000 | 33000 | 33000 |
| total_discharging_energy          | Total discharging energy                   | int32   | 4    | 0.01   | kWh  | 33002 | 33002 | 33002 | 33002 |
| total_daily_charging_energy       | Total daily charging energy                | uint32  | 4    | 0.01   | kWh  | 33004 | 33004 | 33004 | 33004 |
| total_daily_discharging_energy    | Total daily discharging energy             | int32   | 4    | 0.01   | kWh  | 33006 | 33006 | 33006 | 33006 |
| total_monthly_charging_energy     | Total monthly charging energy              | uint32  | 4    | 0.01   | kWh  | 33008 | 33008 | 33008 | 33008 |
| total_monthly_discharging_energy  | Total monthly discharging energy           | int32   | 4    | 0.01   | kWh  | 33010 | 33010 | 33010 | 33010 |
| battery_cycle_count               | Native cycle counter                       | uint16  | 2    | 1      | -    | 34003 | 34003 |       | 34003 |
| ac_voltage                        | AC voltage                                 | uint16  | 2    | 0.1    | V    | 32200 | 32200 | 32200 | 32200 |
| ac_current                        | AC current                                 | int16   | 2    | 0.004/0.01| A  | 37004 | 37004 | 32201 | 37004 |
| ac_power                          | AC power                                   | int16/32| 2/4  | 1      | W    | 30006 | 30006 | 32202 | 30006 |
| ac_frequency                      | AC frequency                               | int16   | 2    | 0.1/0.01| Hz  | 32204 | 32204 | 32204 | 32204 |
| ac_offgrid_voltage                | AC offgrid voltage                         | uint16  | 2    | 0.1    | V    | 32300 | 32300 | 32300 | 32300 |
| ac_offgrid_current                | AC offgrid current                         | uint16  | 2    | 0.01   | A    | 32301 | 32301 | 32301 | 32301 |
| ac_offgrid_power                  | AC offgrid power                           | int32   | 4    | 1      | W    | 32302 | 32302 | 32302 | 32302 |
| internal_temperature              | Internal device temperature                | int16   | 2    | 0.1    | °C   | 35000 | 35000 | 35000 | 35000 |
| internal_mos1_temperature         | MOS1 internal temperature                  | int16   | 2    | 0.1    | °C   | 35001 | 35001 | 35001 | 35001 |
| internal_mos2_temperature         | MOS2 internal temperature                  | int16   | 2    | 0.1    | °C   | 35002 | 35002 | 35002 | 35002 |
| max_cell_temperature              | Max cell temperature                       | int16   | 2    | 0.1/1  | °C   | 35010 | 35010 | 35010 | 35010 |
| max_cell_voltage                  | Max cell voltage                           | uint16  | 2    | 0.001  | V    | 37007 | 37007 | 37007 | 37007 |
| min_cell_voltage                  | Min cell voltage                           | uint16  | 2    | 0.001  | V    | 37008 | 37008 | 37008 | 37008 |
| battery_1_cell_1_voltage            | Battery pack 1 cell 1 voltage               | int16   | 2    | 0.001  | V    | 34018 | 34018 |       | 34018 |
| battery_1_cell_2_voltage            | Battery pack 1 cell 2 voltage               | int16   | 2    | 0.001  | V    | 34019 | 34019 |       | 34019 |
| battery_1_cell_3_voltage            | Battery pack 1 cell 3 voltage               | int16   | 2    | 0.001  | V    | 34020 | 34020 |       | 34020 |
| battery_1_cell_4_voltage            | Battery pack 1 cell 4 voltage               | int16   | 2    | 0.001  | V    | 34021 | 34021 |       | 34021 |
| battery_1_cell_5_voltage            | Battery pack 1 cell 5 voltage               | int16   | 2    | 0.001  | V    | 34022 | 34022 |       | 34022 |
| battery_1_cell_6_voltage            | Battery pack 1 cell 6 voltage               | int16   | 2    | 0.001  | V    | 34023 | 34023 |       | 34023 |
| battery_1_cell_7_voltage            | Battery pack 1 cell 7 voltage               | int16   | 2    | 0.001  | V    | 34024 | 34024 |       | 34024 |
| battery_1_cell_8_voltage            | Battery pack 1 cell 8 voltage               | int16   | 2    | 0.001  | V    | 34025 | 34025 |       | 34025 |
| battery_1_cell_9_voltage            | Battery pack 1 cell 9 voltage               | int16   | 2    | 0.001  | V    | 34026 | 34026 |       | 34026 |
| battery_1_cell_10_voltage           | Battery pack 1 cell 10 voltage              | int16   | 2    | 0.001  | V    | 34027 | 34027 |       | 34027 |
| battery_1_cell_11_voltage           | Battery pack 1 cell 11 voltage              | int16   | 2    | 0.001  | V    | 34028 | 34028 |       | 34028 |
| battery_1_cell_12_voltage           | Battery pack 1 cell 12 voltage              | int16   | 2    | 0.001  | V    | 34029 | 34029 |       | 34029 |
| battery_1_cell_13_voltage           | Battery pack 1 cell 13 voltage              | int16   | 2    | 0.001  | V    | 34030 | 34030 |       | 34030 |
| battery_1_cell_14_voltage           | Battery pack 1 cell 14 voltage              | int16   | 2    | 0.001  | V    |       | 34031 |       | 34031 |
| battery_1_cell_15_voltage           | Battery pack 1 cell 15 voltage              | int16   | 2    | 0.001  | V    |       | 34032 |       | 34032 |
| battery_1_cell_16_voltage           | Battery pack 1 cell 16 voltage              | int16   | 2    | 0.001  | V    |       | 34033 |       | 34033 |
| battery_2_cell_1_voltage            | Battery pack 2 cell 1 voltage               | int16   | 2    | 0.001  | V    | 34031 |       |       |       |
| battery_2_cell_2_voltage            | Battery pack 2 cell 2 voltage               | int16   | 2    | 0.001  | V    | 34032 |       |       |       |
| battery_2_cell_3_voltage            | Battery pack 2 cell 3 voltage               | int16   | 2    | 0.001  | V    | 34033 |       |       |       |
| battery_2_cell_4_voltage            | Battery pack 2 cell 4 voltage               | int16   | 2    | 0.001  | V    | 34034 |       |       |       |
| battery_2_cell_5_voltage            | Battery pack 2 cell 5 voltage               | int16   | 2    | 0.001  | V    | 34035 |       |       |       |
| battery_2_cell_6_voltage            | Battery pack 2 cell 6 voltage               | int16   | 2    | 0.001  | V    | 34036 |       |       |       |
| battery_2_cell_7_voltage            | Battery pack 2 cell 7 voltage               | int16   | 2    | 0.001  | V    | 34037 |       |       |       |
| battery_2_cell_8_voltage            | Battery pack 2 cell 8 voltage               | int16   | 2    | 0.001  | V    | 34038 |       |       |       |
| battery_2_cell_9_voltage            | Battery pack 2 cell 9 voltage               | int16   | 2    | 0.001  | V    | 34039 |       |       |       |
| battery_2_cell_10_voltage           | Battery pack 2 cell 10 voltage              | int16   | 2    | 0.001  | V    | 34040 |       |       |       |
| battery_2_cell_11_voltage           | Battery pack 2 cell 11 voltage              | int16   | 2    | 0.001  | V    | 34041 |       |       |       |
| battery_2_cell_12_voltage           | Battery pack 2 cell 12 voltage              | int16   | 2    | 0.001  | V    | 34042 |       |       |       |
| battery_2_cell_13_voltage           | Battery pack 2 cell 13 voltage              | int16   | 2    | 0.001  | V    | 34043 |       |       |       |
| battery_3_cell_1_voltage            | Battery pack 3 cell 1 voltage               | int16   | 2    | 0.001  | V    | 34044 |       |       |       |
| battery_3_cell_2_voltage            | Battery pack 3 cell 2 voltage               | int16   | 2    | 0.001  | V    | 34045 |       |       |       |
| battery_3_cell_3_voltage            | Battery pack 3 cell 3 voltage               | int16   | 2    | 0.001  | V    | 34046 |       |       |       |
| battery_3_cell_4_voltage            | Battery pack 3 cell 4 voltage               | int16   | 2    | 0.001  | V    | 34047 |       |       |       |
| battery_3_cell_5_voltage            | Battery pack 3 cell 5 voltage               | int16   | 2    | 0.001  | V    | 34048 |       |       |       |
| battery_3_cell_6_voltage            | Battery pack 3 cell 6 voltage               | int16   | 2    | 0.001  | V    | 34049 |       |       |       |
| battery_3_cell_7_voltage            | Battery pack 3 cell 7 voltage               | int16   | 2    | 0.001  | V    | 34050 |       |       |       |
| battery_3_cell_8_voltage            | Battery pack 3 cell 8 voltage               | int16   | 2    | 0.001  | V    | 34051 |       |       |       |
| battery_3_cell_9_voltage            | Battery pack 3 cell 9 voltage               | int16   | 2    | 0.001  | V    | 34052 |       |       |       |
| battery_3_cell_10_voltage           | Battery pack 3 cell 10 voltage              | int16   | 2    | 0.001  | V    | 34053 |       |       |       |
| battery_3_cell_11_voltage           | Battery pack 3 cell 11 voltage              | int16   | 2    | 0.001  | V    | 34054 |       |       |       |
| battery_3_cell_12_voltage           | Battery pack 3 cell 12 voltage              | int16   | 2    | 0.001  | V    | 34055 |       |       |       |
| battery_3_cell_13_voltage           | Battery pack 3 cell 13 voltage              | int16   | 2    | 0.001  | V    | 34056 |       |       |       |
| battery_4_cell_1_voltage            | Battery pack 4 cell 1 voltage               | int16   | 2    | 0.001  | V    | 34057 |       |       |       |
| battery_4_cell_2_voltage            | Battery pack 4 cell 2 voltage               | int16   | 2    | 0.001  | V    | 34058 |       |       |       |
| battery_4_cell_3_voltage            | Battery pack 4 cell 3 voltage               | int16   | 2    | 0.001  | V    | 34059 |       |       |       |
| battery_4_cell_4_voltage            | Battery pack 4 cell 4 voltage               | int16   | 2    | 0.001  | V    | 34060 |       |       |       |
| battery_4_cell_5_voltage            | Battery pack 4 cell 5 voltage               | int16   | 2    | 0.001  | V    | 34061 |       |       |       |
| battery_4_cell_6_voltage            | Battery pack 4 cell 6 voltage               | int16   | 2    | 0.001  | V    | 34062 |       |       |       |
| battery_4_cell_7_voltage            | Battery pack 4 cell 7 voltage               | int16   | 2    | 0.001  | V    | 34063 |       |       |       |
| battery_4_cell_8_voltage            | Battery pack 4 cell 8 voltage               | int16   | 2    | 0.001  | V    | 34064 |       |       |       |
| battery_4_cell_9_voltage            | Battery pack 4 cell 9 voltage               | int16   | 2    | 0.001  | V    | 34065 |       |       |       |
| battery_4_cell_10_voltage           | Battery pack 4 cell 10 voltage              | int16   | 2    | 0.001  | V    | 34066 |       |       |       |
| battery_4_cell_11_voltage           | Battery pack 4 cell 11 voltage              | int16   | 2    | 0.001  | V    | 34067 |       |       |       |
| battery_4_cell_12_voltage           | Battery pack 4 cell 12 voltage              | int16   | 2    | 0.001  | V    | 34068 |       |       |       |
| battery_4_cell_13_voltage           | Battery pack 4 cell 13 voltage              | int16   | 2    | 0.001  | V    | 34069 |       |       |       |
| battery_5_cell_1_voltage            | Battery pack 5 cell 1 voltage               | int16   | 2    | 0.001  | V    | 34070 |       |       |       |
| battery_5_cell_2_voltage            | Battery pack 5 cell 2 voltage               | int16   | 2    | 0.001  | V    | 34071 |       |       |       |
| battery_5_cell_3_voltage            | Battery pack 5 cell 3 voltage               | int16   | 2    | 0.001  | V    | 34072 |       |       |       |
| battery_5_cell_4_voltage            | Battery pack 5 cell 4 voltage               | int16   | 2    | 0.001  | V    | 34073 |       |       |       |
| battery_5_cell_5_voltage            | Battery pack 5 cell 5 voltage               | int16   | 2    | 0.001  | V    | 34074 |       |       |       |
| battery_5_cell_6_voltage            | Battery pack 5 cell 6 voltage               | int16   | 2    | 0.001  | V    | 34075 |       |       |       |
| battery_5_cell_7_voltage            | Battery pack 5 cell 7 voltage               | int16   | 2    | 0.001  | V    | 34076 |       |       |       |
| battery_5_cell_8_voltage            | Battery pack 5 cell 8 voltage               | int16   | 2    | 0.001  | V    | 34077 |       |       |       |
| battery_5_cell_9_voltage            | Battery pack 5 cell 9 voltage               | int16   | 2    | 0.001  | V    | 34078 |       |       |       |
| battery_5_cell_10_voltage           | Battery pack 5 cell 10 voltage              | int16   | 2    | 0.001  | V    | 34079 |       |       |       |
| battery_5_cell_11_voltage           | Battery pack 5 cell 11 voltage              | int16   | 2    | 0.001  | V    | 34080 |       |       |       |
| battery_5_cell_12_voltage           | Battery pack 5 cell 12 voltage              | int16   | 2    | 0.001  | V    | 34081 |       |       |       |
| battery_5_cell_13_voltage           | Battery pack 5 cell 13 voltage              | int16   | 2    | 0.001  | V    | 34082 |       |       |       |
| battery_6_cell_1_voltage            | Battery pack 6 cell 1 voltage               | int16   | 2    | 0.001  | V    | 34083 |       |       |       |
| battery_6_cell_2_voltage            | Battery pack 6 cell 2 voltage               | int16   | 2    | 0.001  | V    | 34084 |       |       |       |
| battery_6_cell_3_voltage            | Battery pack 6 cell 3 voltage               | int16   | 2    | 0.001  | V    | 34085 |       |       |       |
| battery_6_cell_4_voltage            | Battery pack 6 cell 4 voltage               | int16   | 2    | 0.001  | V    | 34086 |       |       |       |
| battery_6_cell_5_voltage            | Battery pack 6 cell 5 voltage               | int16   | 2    | 0.001  | V    | 34087 |       |       |       |
| battery_6_cell_6_voltage            | Battery pack 6 cell 6 voltage               | int16   | 2    | 0.001  | V    | 34088 |       |       |       |
| battery_6_cell_7_voltage            | Battery pack 6 cell 7 voltage               | int16   | 2    | 0.001  | V    | 34089 |       |       |       |
| battery_6_cell_8_voltage            | Battery pack 6 cell 8 voltage               | int16   | 2    | 0.001  | V    | 34090 |       |       |       |
| battery_6_cell_9_voltage            | Battery pack 6 cell 9 voltage               | int16   | 2    | 0.001  | V    | 34091 |       |       |       |
| battery_6_cell_10_voltage           | Battery pack 6 cell 10 voltage              | int16   | 2    | 0.001  | V    | 34092 |       |       |       |
| battery_6_cell_11_voltage           | Battery pack 6 cell 11 voltage              | int16   | 2    | 0.001  | V    | 34093 |       |       |       |
| battery_6_cell_12_voltage           | Battery pack 6 cell 12 voltage              | int16   | 2    | 0.001  | V    | 34094 |       |       |       |
| battery_6_cell_13_voltage           | Battery pack 6 cell 13 voltage              | int16   | 2    | 0.001  | V    | 34095 |       |       |       |
| mppt1_voltage                     | MPPT1 array voltage                        | uint16  | 2    | 0.1    | V    | 30020 | 30020 |       |       |
| mppt1_current                     | MPPT1 array current                        | uint16  | 2    | 0.1    | A    | 30024 | 30024 |       |       |
| mppt1_power                       | MPPT1 array power                          | uint16  | 2    | 0.1    | W    | 30037 | 30037 |       |       |
| mppt2_voltage                     | MPPT2 array voltage                        | uint16  | 2    | 0.1    | V    | 30021 | 30021 |       |       |
| mppt2_current                     | MPPT2 array current                        | uint16  | 2    | 0.1    | A    | 30025 | 30025 |       |       |
| mppt2_power                       | MPPT2 array power                          | uint16  | 2    | 0.1    | W    | 30038 | 30038 |       |       |
| mppt3_voltage                     | MPPT3 array voltage                        | uint16  | 2    | 0.1    | V    | 30022 | 30022 |       |       |
| mppt3_current                     | MPPT3 array current                        | uint16  | 2    | 0.1    | A    | 30026 | 30026 |       |       |
| mppt3_power                       | MPPT3 array power                          | uint16  | 2    | 0.1    | W    | 30039 | 30039 |       |       |
| mppt4_voltage                     | MPPT4 array voltage                        | uint16  | 2    | 0.1    | V    | 30023 | 30023 |       |       |
| mppt4_current                     | MPPT4 array current                        | uint16  | 2    | 0.1    | A    | 30027 | 30027 |       |       |
| mppt4_power                       | MPPT4 array power                          | uint16  | 2    | 0.1    | W    | 30040 | 30040 |       |       |
| inverter_state                    | Inverter / device state                    | uint16  | 2    | 1      | -    | 35100 | 35100 | 35100 | 35100 |
| fault_status                      | Fault status bits                          | uint64  | 8    | -      | -    |       |       | 36100 |       |
| alarm_status                      | Alarm status bits                          | uint32  | 4    | -      | -    |       |       | 36000 |       |
| modbus_address                    | Modbus slave/unit id                       | uint16  | 2    | -      | -    | 41100 | 41100 | 41100 | 41100 |
| rs485_control_mode (switch)       | RS485 control mode (write commands)        | uint16  | 2    | -      | -    | 42000 | 42000 | 42000 | 42000 |
| backup_function (switch)          | Backup function control                    | uint16  | 2    | -      | -    | 41200 | 41200 | 41200 | 41200 |
| force_mode (select)               | Force mode (None/Charge/Discharge)         | uint16  | 2    | -      | -    | 42010 | 42010 | 42010 | 42010 |
| user_work_mode (select)           | User Work Mode (manual/anti_feed/trade)    | uint16  | 2    | -      | -    | 43000 | 43000 | 43000 | 43000 |
| discharge_limit_mode (binary)     | Discharge limit mode (diagnostic)          | uint16  | 2    | -      | -    |       |       | 41010 |       |
| modbus_connection (binary)        | Modbus connection health                   | derived | -    | -      | -    |  |  |  |  |
| grid_standard (select)            | Grid standard / region selection           | uint16  | 2    | -      | -    |       |       | 44100 |       |
| charge_to_soc (number)            | Charge/discharge to SOC (0-100%)           | uint16  | 2    | 1      | %    | 42011 | 42011 | 42011 | 42011 |
| set_charge_power (number)         | Forcible charge power setpoint             | uint16  | 2    | -      | W    | 42020 | 42020 | 42020 | 42020 |
| set_discharge_power (number)      | Forcible discharge power setpoint          | uint16  | 2    | -      | W    | 42021 | 42021 | 42021 | 42021 |
| max_charge_power (number)         | Max allowed charge power                   | uint16  | 2    | -      | W    | 44002 | 44002 | 44002 | 44002 |
| max_discharge_power (number)      | Max allowed discharge power                | uint16  | 2    | -      | W    | 44003 | 44003 | 44003 | 44003 |
| charging_cutoff_capacity (number) | Charging cutoff (percentage)               | uint16  | 2    | 0.1    | %    |       |       | 44000 |       |
| discharging_cutoff_capacity       | Discharging cutoff (percentage)            | uint16  | 2    | 0.1    | %    |       |       | 44001 |       |
| reset_device (button)             | Reset device command                       | uint16  | 2    | -      | -    | 41000 | 41000 | 41000 | 41000 |
| factory_reset (button)            | Factory reset command                      | uint16  | 2    | -      | -    | 41001 | 41001 | 41001 | 41001 |
| schedule_1_days                  | Schedule 1 days (bitmask)                   | bit      | 2    | -      | -    | 43100 | 43100 | 43100 | 43100 |
| schedule_1_start                 | Schedule 1 start (HHMM)                     | uint     | 2    | -      | min  | 43101 | 43101 | 43101 | 43101 |
| schedule_1_end                   | Schedule 1 end (HHMM)                       | uint     | 2    | -      | min  | 43102 | 43102 | 43102 | 43102 |
| schedule_1_mode                  | Schedule 1 mode (numeric)                   | int16    | 2    | -      | W    | 43103 | 43103 | 43103 | 43103 |
| schedule_1_enabled               | Schedule 1 enabled (0/1)                    | uint     | 2    | -      | -    | 43104 | 43104 | 43104 | 43104 |
| schedule_2_days                  | Schedule 2 days (bitmask)                   | bit      | 2    | -      | -    | 43105 | 43105 | 43105 | 43105 |
| schedule_2_start                 | Schedule 2 start (HHMM)                     | uint     | 2    | -      | min  | 43106 | 43106 | 43106 | 43106 |
| schedule_2_end                   | Schedule 2 end (HHMM)                       | uint     | 2    | -      | min  | 43107 | 43107 | 43107 | 43107 |
| schedule_2_mode                  | Schedule 2 mode (numeric)                   | int16    | 2    | -      | W    | 43108 | 43108 | 43108 | 43108 |
| schedule_2_enabled               | Schedule 2 enabled (0/1)                    | uint     | 2    | -      | -    | 43109 | 43109 | 43109 | 43109 |
| schedule_3_days                  | Schedule 3 days (bitmask)                   | bit      | 2    | -      | -    | 43110 | 43110 | 43110 | 43110 |
| schedule_3_start                 | Schedule 3 start (HHMM)                     | uint     | 2    | -      | min  | 43111 | 43111 | 43111 | 43111 |
| schedule_3_end                   | Schedule 3 end (HHMM)                       | uint     | 2    | -      | min  | 43112 | 43112 | 43112 | 43112 |
| schedule_3_mode                  | Schedule 3 mode (numeric)                   | int16    | 2    | -      | W    | 43113 | 43113 | 43113 | 43113 |
| schedule_3_enabled               | Schedule 3 enabled (0/1)                    | uint     | 2    | -      | -    | 43114 | 43114 | 43114 | 43114 |
| schedule_4_days                  | Schedule 4 days (bitmask)                   | bit      | 2    | -      | -    | 43115 | 43115 | 43115 | 43115 |
| schedule_4_start                 | Schedule 4 start (HHMM)                     | uint     | 2    | -      | min  | 43116 | 43116 | 43116 | 43116 |
| schedule_4_end                   | Schedule 4 end (HHMM)                       | uint     | 2    | -      | min  | 43117 | 43117 | 43117 | 43117 |
| schedule_4_mode                  | Schedule 4 mode (numeric)                   | int16    | 2    | -      | W    | 43118 | 43118 | 43118 | 43118 |
| schedule_4_enabled               | Schedule 4 enabled (0/1)                    | uint     | 2    | -      | -    | 43119 | 43119 | 43119 | 43119 |
| schedule_5_days                  | Schedule 5 days (bitmask)                   | bit      | 2    | -      | -    | 43120 | 43120 | 43120 | 43120 |
| schedule_5_start                 | Schedule 5 start (HHMM)                     | uint     | 2    | -      | min  | 43121 | 43121 | 43121 | 43121 |
| schedule_5_end                   | Schedule 5 end (HHMM)                       | uint     | 2    | -      | min  | 43122 | 43122 | 43122 | 43122 |
| schedule_5_mode                  | Schedule 5 mode (numeric)                   | int16    | 2    | -      | W    | 43123 | 43123 | 43123 | 43123 |
| schedule_5_enabled               | Schedule 5 enabled (0/1)                    | uint     | 2    | -      | -    | 43124 | 43124 | 43124 | 43124 |
| schedule_6_days                  | Schedule 6 days (bitmask)                   | bit      | 2    | -      | -    | 43125 | 43125 | 43125 | 43125 |
| schedule_6_start                 | Schedule 6 start (HHMM)                     | uint     | 2    | -      | min  | 43126 | 43126 | 43126 | 43126 |
| schedule_6_end                   | Schedule 6 end (HHMM)                       | uint     | 2    | -      | min  | 43127 | 43127 | 43127 | 43127 |
| schedule_6_mode                  | Schedule 6 mode (numeric)                   | int16    | 2    | -      | W    | 43128 | 43128 | 43128 | 43128 |
| schedule_6_enabled               | Schedule 6 enabled (0/1)                    | uint     | 2    | -      | -    | 43129 | 43129 | 43129 | 43129 |
| round_trip_efficiency_total       | Round-trip efficiency (total charge/discharge energies) | calculated | - | - | % |  |  |  |  |
| round_trip_efficiency_monthly     | Round-trip efficiency (monthly charge/discharge) | calculated | - | - | % |  |  |  |  |
| conversion_efficiency             | Conversion efficiency (battery ↔ AC)       | calculated | - | - | % |  |  |  |  |
| stored_energy                     | Stored battery energy (SOC × capacity)     | calculated | - | - | kWh |  |  |  |  |
| battery_cycle_count_calc          | Cycle count calculated from total discharge and capacity | calculated | - | - | - |  |  |  |  |

_Notes:_
- Columns `a`, `d`, `e_v12`, `e_v3` and `e_max` correspond to the Venus A, Venus D, Venus E v1/v2, Venus E v3 and Venus E Max.
- `Bytes` shows the typical byte size for the key (each Modbus register = 2 bytes).
- Blank cells mean that the model does not have that key (or the value is calculated and has no direct Modbus register).
- `firmware_version` is assembled from the raw version registers. `E v1/v2` uses `ems + bms`; `A`, `D`, `E v3` and `E Max` use `ems + vms + bms`.
- `ble_mac_address` is decoded and formatted as a normal MAC address string such as `00:9B:08:05:D9:0A`.
- `modbus_connection` is a diagnostic binary sensor that is on while the last poll reached the battery. It is not a device register.
- The `rs485_control_mode` switch (register 42000) uses write commands (command_on=21930, command_off=21947) to trigger RS485 control operations; use with caution.
- For access to registers in the 42000–42999 range, the battery must be set to RS485 control mode.
- Schedule Time format: `start` and `end` are entered as HHMM 24-hour integers (for example `0830` = 08:30). Use values within the range of the number entity; ensure `start` is earlier than `end` for a single active period.
- Schedule Day selection: the underlying `schedule_*_days` register uses a bitmask to represent multiple days, but the integration currently exposes it as a single-select option in Home Assistant. Due to this limitation you cannot select multiple days from the integration UI.
- Energy Dashboard caveat (Venus A / Venus D with PV input): reported battery charge/discharge energy registers may include energy that flows to household loads via the inverter path, not only net battery-in/out energy. This can lead to misleading Home Assistant Energy Dashboard battery statistics. For accurate dashboard usage, prefer custom derived sensors (for example from power integration) and validate behavior on your firmware/device.
- Schedule Mode values: `schedule_*_mode` accepts the following ranges:
  - `-1` = Self consumption mode
  - Charge/discharge range is model-dependent.
  - Venus A (fw v148+): `-100` to `-1500` (charge), `100` to `1500` (discharge)
  - Venus D / Venus E v1/v2 / Venus E v3: `-100` to `-2500` (charge), `100` to `2500` (discharge)
  - Venus E Max: `-100` to `-3600` (charge), `100` to `3600` (discharge), based on the supplied E Max register dump


## 🗑️ Removal

1. Remove the integration via **Settings → Devices & services → Marstek Venus Modbus → Delete**.
2. Uninstall the repository via HACS (**HACS → Integrations → Marstek Venus Modbus → Remove**).
3. Optionally delete the HACS card or restart Home Assistant.

No data or configuration files are left behind on the battery itself.
