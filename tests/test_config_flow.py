"""Tests for the Marstek Venus Modbus config flow."""

from __future__ import annotations

import socket
from unittest.mock import AsyncMock

import pytest
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.const import CONF_HOST, CONF_PORT
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.marstek_modbus import config_flow as config_flow_module
from custom_components.marstek_modbus.config_flow import CONF_DEVICE_VERSION, CONF_UNIT_ID
from custom_components.marstek_modbus.const import DOMAIN


def _entry(hass: HomeAssistant, **data) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Marstek",
        data={
            CONF_HOST: "192.168.1.50",
            CONF_PORT: 502,
            CONF_UNIT_ID: 1,
            CONF_DEVICE_VERSION: "E v3",
            **data,
        },
    )
    entry.add_to_hass(hass)
    return entry


async def test_user_step_shows_form(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"


async def test_user_step_invalid_port(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "192.0.2.1",
            CONF_PORT: 70000,
            CONF_UNIT_ID: 1,
            CONF_DEVICE_VERSION: "E v3",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_port"}


async def test_user_step_invalid_unit_id(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "192.0.2.1",
            CONF_PORT: 502,
            CONF_UNIT_ID: 300,
            CONF_DEVICE_VERSION: "E v3",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_unit_id"}


async def test_user_step_invalid_host(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        config_flow_module,
        "async_resolve_host",
        AsyncMock(side_effect=socket.gaierror),
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "bad_host",
            CONF_PORT: 502,
            CONF_UNIT_ID: 1,
            CONF_DEVICE_VERSION: "E v3",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_host"}


async def test_user_step_aborts_when_already_configured(
    hass: HomeAssistant,
) -> None:
    _entry(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "192.168.1.50",
            CONF_PORT: 502,
            CONF_UNIT_ID: 1,
            CONF_DEVICE_VERSION: "E v3",
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_user_step_connection_failure_shows_error(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        config_flow_module,
        "async_resolve_host",
        AsyncMock(return_value="192.0.2.1"),
    )
    monkeypatch.setattr(
        config_flow_module,
        "async_test_modbus_connection",
        AsyncMock(return_value="unit_id_no_response"),
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "192.0.2.1",
            CONF_PORT: 502,
            CONF_UNIT_ID: 1,
            CONF_DEVICE_VERSION: "E v3",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "unit_id_no_response"}


async def test_user_step_creates_entry(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, mock_get_unit: None
) -> None:
    monkeypatch.setattr(
        config_flow_module,
        "async_resolve_host",
        AsyncMock(return_value="192.0.2.1"),
    )
    monkeypatch.setattr(
        config_flow_module,
        "async_test_modbus_connection",
        AsyncMock(return_value=None),
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "192.0.2.1",
            CONF_PORT: 502,
            CONF_UNIT_ID: 1,
            CONF_DEVICE_VERSION: "E v3",
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_HOST] == "192.0.2.1"
    assert result["data"][CONF_DEVICE_VERSION] == "E v3"


async def test_reauth_form_shows(hass: HomeAssistant) -> None:
    _entry(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_REAUTH, "entry_id": _entry_id(hass)},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth"


def _entry_id(hass: HomeAssistant) -> str:
    for entry in hass.config_entries.async_entries(DOMAIN):
        return entry.entry_id
    raise AssertionError("no entry")


async def test_reauth_updates_device_version(hass: HomeAssistant) -> None:
    entry = _entry(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_REAUTH, "entry_id": entry.entry_id},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_VERSION: "E v1/v2"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_DEVICE_VERSION] == "E v1/v2"


async def test_reconfigure_shows_form(hass: HomeAssistant) -> None:
    entry = _entry(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "reconfigure", "entry_id": entry.entry_id},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"


async def test_reconfigure_invalid_port(hass: HomeAssistant) -> None:
    entry = _entry(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "reconfigure", "entry_id": entry.entry_id},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "192.168.1.50",
            CONF_PORT: 70000,
            CONF_UNIT_ID: 1,
            CONF_DEVICE_VERSION: "E v3",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_port"}


async def test_options_menu_shows(hass: HomeAssistant) -> None:
    entry = _entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "menu"


async def test_options_polling_form_shows(hass: HomeAssistant) -> None:
    entry = _entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "polling"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "polling"


async def test_options_connection_invalid_port(hass: HomeAssistant) -> None:
    entry = _entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "connection"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "192.168.1.50",
            CONF_PORT: 70000,
            CONF_UNIT_ID: 1,
            CONF_DEVICE_VERSION: "E v3",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_port"}
