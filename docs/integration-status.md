# Marstek Venus Modbus — overzicht en status

Status: 2026.12.5.b3 (pre-release). Tests: 131 passed, 96.4% coverage (`.venv/bin/pytest -q`). Dit is een werkoverzicht, geen hardware-certificering.

## MockModbusUnit

`MockModbusUnit` zit in `modbus_connection.mock` (externe bibliotheek), niet in deze repo. Het is een **in-memory `ModbusUnit`**: holding/input-registers, coils/discrete inputs, raw reads/writes, mask/read-modify-write, read/write registers, diagnostics/file/device-ID met canned responses.

Wat het wel kan:
- Registers/coils instellen en laten lezen/schrijven.
- `read_events` en `on_write`/`WriteEvent` gebruiken om requests/writes te controleren.
- Per-adres of global faalscenario’s: `fail_read`, `fail_write`, `fail_requests`.
- `simulate_connection_lost()` om de link te braken; volgende request moet lazy opnieuw verbinden.
- `load_raw()` om een snapshot te laden; `require_timeout()`, `require_connect_delay()`, `set_message_spacing()` als eis vastleggen.
- Canned responses voor methoden zonder in-memory store.

Wat het **niet** is:
- Geen Venus-device-model. Het weet niet wat SOC, schedules, RS485-modus of een lader doen.
- Geen echte vertragingen/timeouts/half-open; die moet je zelf injecteren (bv. `ModbusTimeoutError`, `fail_requests`, events/barriers).
- Geen stateful gedrag: lader, laadfasen, standby, RS485 terugzetten, firmware, schedule-activering.
- Writes zijn direct zichtbaar in de store; er is geen readback-lag of “device negeert write”.
- Een bloklezen faalt als één adres faalt; geen gedeeltelijk blok met deels geldige waarden.
- Geen echte netwerk/EW11/RS485/charger/gateway.

**Is dit wat HA promoot?** Het is een officiële testbackend van de `modbus-connection`-stack: de library-documentatie noemt “in-memory mock backend for tests”, en het levert een pytest-plugin met `mock_modbus_connection`/`mock_modbus_unit`. HA-core modbus en andere modbusintegraties gebruiken dezelfde library, dus HA’s ecosysteem steunt het indirect. HA promoot het niet als gebruikersfeature of als hardwarevervanger; voor custom components is `pytest-homeassistant-custom-component` de algemene testomgeving, en deze mock is de Modbus-boundary-fixture. De quality scale eist tests/coverage, niet specifiek deze mock. Gebruik hem waar hij past, maar combineer met faalmodellen, timing/fake transport en hardware-canary.

Daarom is het “moeilijk”: de mock is makkelijk in gebruik, maar het gedrag dat je moet testen is staatsgericht en timinggericht. Je moet fixtures/state machines en expliciete faalmodi bouwen; anders pas je een probleem aan dat de mock niet heeft, of je misst één die de mock wel heeft. Hardware-canary blijft nodig voor #330/#323/#277 en device-specifieke issues.

## Wat de integratie moet doen

| Area | Moet doen | Nu |
|---|---|---|
| Config/setup | Config flow, test before configure/setup, modelkeuze, timeout-opties, reauth/reconfigure, unload, unsupported model | Grotendeels ingevuld; #338-fix in 12.5.b3, hardware bevestiging open |
| Device-modellen | E v1/v2, E v3, E Max, D, A; packs, schedules, identity/versions/comms, alarms, MPPT, controls; rekenwaarden | Ingevuld in code/tests; firmwarevarianten/hardware nog niet volledig gecertificeerd |
| Lezen | Fast/slow groepen; naburige blokken; disabled overslaan behalve dependencies; per-subsysteem partial; fallback per entiteit; geen gat/overlezing | Ingevuld; `max_gap=1`; library/planning; geen expliciete `max_span`/canary |
| Time-outs/reconnect | `unit_timeout` per request; geen time-out = disconnect; lazy library-connect; partial degraded; alleen bevestigde/persistede uitval recycle; wedge-deadline | Deels: bevestigde reorder-total en plain TimeoutError direct (met 180 s cooldown), losse time-out 2-tick/180 s; `unit_timeout` default 45 s; geen outer poll-wait_for; 15/20/20 s is historisch 12.3/12.4, niet meer in 5.b1; voorgestelde architectuur nog niet geïmplementeerd |
| Schrijven | Validatie/range/type; juiste pack/schedule; readback 3.5 s; RS485 pending/generation; geen blind herschrijven; wacht op poll | Ingevuld; readback-melding; #323 externe/device-revert en delayed readback nog niet gespecificeerd |
| Health | `ok/degraded/link_lost`; binary sensor; last-success; repair issue; logs op transities; schonen bij full success | Sensor/log/issue ingevuld; health gebruikt last_success/link_lost/failed (één mislukte tick = degraded, bevestigd/herhaald uitval = link_lost); de binary sensor modbus_connection volgt last_update_success en gaat uit bij elke mislukte tick; #330/#344 en false-disconnect nog open |
| Diagnostics | MAC/serial scrub, host/port-consistent, diagnostiek opvraagbaar | Ingevuld; test MAC-uitzondering |
| Kwaliteit | Docs, tests, entity categories/device classes/icons, strict typing, coverage | Docs/async dependency/coverage/entity categories/device class/icons gedaan; `strict-typing` nog open |
| Hardware/runtime | Echte canary’s, firmware/adapter/charger, #330/#323/#277/#338/#345 | Niet gecertificeerd; mocks alleen; canary nodig |

## Wat nog concreet moet

1. #330: eerst 12.5.b1/#331 check; slow-but-alive test; outer/wedge-deadline; geen time-out->harde reconnect; canary.
2. #323: E vs A splitsen; failed readback zichtbaar/pending; delayed/ignored write fixture; geen auto-rewrite; canary met/without trigger.
3. #277: huidige versie reproduceren; layer/owner (upstream+pin vs wrapper); red test voor write/refresh/half-open; 48–72 h of fault injection.
4. #344: last-success logging/update-cadage.
5. #338: fix in 12.5.b3; wacht op hardwarebevestiging. #345: device/model/firmwareonderzoek; niet aannemen dat het dezelfde bug is.
6. Platinum: strict typing.
7. Optioneel: standaard Modbus-rawlaag voor ongedocumenteerde registers; niet als hoofdpoll.
8. Hardware-canary en firmware/adapteronderzoek; mocks alleen zijn geen certificering.