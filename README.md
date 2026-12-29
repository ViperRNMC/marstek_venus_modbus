# Marstek Venus Battery - Home Assistant Integration

[![GitHub Release](https://img.shields.io/github/v/release/ViperRNMC/marstek_venus_modbus)](https://github.com/ViperRNMC/marstek_venus_modbus/releases)
[![GitHub Issues](https://img.shields.io/github/issues/ViperRNMC/marstek_venus_modbus)](https://github.com/ViperRNMC/marstek_venus_modbus/issues)
[![Quality Scale](https://img.shields.io/badge/quality%20scale-gold-D4AF37)](custom_components/marstek_modbus/quality_scale.yaml)
[![Downloads](https://img.shields.io/github/downloads/ViperRNMC/marstek_venus_modbus/total)](https://github.com/ViperRNMC/marstek_venus_modbus/releases)

This is a custom HACS-compatible integration for Marstek Venus battery systems, using **Modbus TCP** via an RS485-to-WiFi gateway or direct Ethernet where supported (e.g. Venus E3). No YAML required. The integration provides sensors, switches and number controls to monitor and manage the battery directly from Home Assistant.

> **Status:** `2026.12.5.b3` is in preparation on `release/12.5.b3` (not released yet). It includes the `#344` and `#338` fixes. Quality: Gold is complete; `strict-typing`/Platinum remains open.

**Documentation:** [User guide](docs/user-guide.md) · [Modbus registers](docs/modbus-registers.md) · [Release notes](docs/releases.md) · [GitHub Issues](https://github.com/ViperRNMC/marstek_venus_modbus/issues)

## Requirements

- A configured **Modbus RTU to Modbus TCP bridge** connected to the battery's RS485 port
  - Alternatively: Ethernet connection to the battery with Modbus TCP support
- The IP address, port of the Modbus TCP (usually port 502) and Unit ID (also called Slave ID)
- Home Assistant Core 2026.10 or later
- HACS installed

## Features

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

## Privacy and data handling

- **No cloud, telemetry or analytics.** The integration contains no code that sends data to Marstek, to Home Assistant Cloud or to any third party. It only sends Modbus TCP requests to the IP address and port you enter — your own gateway/battery on your network — and reads the registers that back its entities. Values stay in your Home Assistant instance.
- **No credentials to store.** There is no password or API token; the configuration only holds connection details (host, port, unit ID and timeouts).
- **Diagnostics** (what you download when you request it) contains the last-poll state and a raw register map, with the battery's serial number and Bluetooth MAC address removed (registers 31200–31209, 30304–30309 and 30402–30407). It does not contain the host address or any credentials. Registers can still be device-specific, so review them before sharing publicly.
- **Cloud status sensor:** this is a value read from the battery's register (30302), not a connection to Marstek's cloud.
- **Separate services:** HACS and Home Assistant update checks are external to this integration and follow their own privacy policies.

## Installation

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

## Configuration

| Parameter | Type | Default | Description |
|---|---|---|---|
| `host` | IP/host | — (required) | IP address of the Modbus TCP gateway |
| `port` | integer | `502` | TCP port of the Modbus gateway |
| `unit_id` | integer (1-255) | `1` | Modbus unit ID / slave ID |
| `device_version` | enum | `E v1/v2` | Battery model: `A`, `D`, `E v1/v2`, `E v3`, `E Max` |
| `unit_timeout` | number (seconds) | `45` | Timeout for a single Modbus request, including reconnect/lazy reconnect |
| `high` | number (seconds) | `10` | Polling interval for fast-changing sensors (power, voltage, current, SOC, state) |
| `low` | number (seconds) | `60` | Polling interval for slow sensors (totals, diagnostics, firmware, device info) |

For polling intervals, per-request timeouts, health/data-update behavior, use cases, YAML examples and troubleshooting, see the [User guide](docs/user-guide.md).

## Tested devices for Modbus TCP

The Marstek Venus Modbus integration has been tested with the following hardware:

- Elfin EW11 WiFi to RS485 Converter
- PUSR DR134 Modbus Gateway
- Waveshare RS485 to RJ45 Ethernet Converter
- M5Stack RS485 + Atom S3 Lite [#25](https://github.com/ViperRNMC/marstek_venus_modbus/issues/25)
- A/D/E-v3 with ethernet cable (no adapter required) [#46](https://github.com/ViperRNMC/marstek_venus_modbus/issues/46#issuecomment-3631312782) [#106](https://github.com/ViperRNMC/marstek_venus_modbus/issues/106)

## Known issues / bugs

- **User Work Mode (AI Optimized) not reflected correctly**  
  Setting `User Work Mode` to `2 (Trade Mode)` in Home Assistant may not correctly show the updated state.  
  The Marstek app shows the correct mode, but Home Assistant may continue to display the previous state due to a discrepancy in the Modbus register response.  
  This is a known issue with the current Modbus firmware and integration handling.

See [GitHub Issues](https://github.com/ViperRNMC/marstek_venus_modbus/issues) for the current open items and troubleshooting.

## Removal

1. Remove the integration via **Settings → Devices & services → Marstek Venus Modbus → Delete**.
2. Uninstall the repository via HACS (**HACS → Integrations → Marstek Venus Modbus → Remove**).
3. Optionally delete the HACS card or restart Home Assistant.

No data or configuration files are left behind on the battery itself.
