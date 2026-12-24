"""Tests for Eufy Clean config flow, reauth flow, and options flow."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry

from custom_components.eufy_clean.api import (
    EufyCleanAuthError,
    EufyCleanConnectionError,
)
from custom_components.eufy_clean.const import CONF_MAP_ROTATION, DOMAIN


def _mock_api(
    *,
    login_side_effect=None,
    devices: list[dict] | None = None,
) -> MagicMock:
    api = MagicMock()
    api.login = AsyncMock(side_effect=login_side_effect)
    api.get_all_devices = AsyncMock(
        return_value=devices
        if devices is not None
        else [{"device_id": "T2280-1", "device_name": "RoboVac"}]
    )
    api.close = AsyncMock()
    return api


async def test_user_flow_success(hass: HomeAssistant) -> None:
    """Valid credentials create a config entry and close the API helper."""
    api = _mock_api()
    with patch(
        "custom_components.eufy_clean.config_flow.EufyCleanApi", return_value=api
    ) as cls:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        assert result["type"] is FlowResultType.FORM

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "alice@example.com", CONF_PASSWORD: "pw"},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Eufy Clean (alice@example.com)"
    assert result["data"] == {CONF_USERNAME: "alice@example.com", CONF_PASSWORD: "pw"}
    # Shared HA ClientSession is passed in
    assert cls.call_args.kwargs.get("session") is not None
    api.close.assert_awaited_once()


@pytest.mark.parametrize(
    ("exc", "expected_error"),
    [
        (EufyCleanAuthError("bad password"), "invalid_auth"),
        (EufyCleanConnectionError("timeout"), "cannot_connect"),
    ],
)
async def test_user_flow_errors_and_cleanup(
    hass: HomeAssistant, exc: Exception, expected_error: str
) -> None:
    """Auth and connection errors surface the right error key and still close."""
    api = _mock_api(login_side_effect=exc)
    with patch(
        "custom_components.eufy_clean.config_flow.EufyCleanApi", return_value=api
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "alice@example.com", CONF_PASSWORD: "wrong"},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected_error}
    api.close.assert_awaited_once()


async def test_user_flow_no_devices(hass: HomeAssistant) -> None:
    """An account with zero vacuums returns no_devices."""
    api = _mock_api(devices=[])
    with patch(
        "custom_components.eufy_clean.config_flow.EufyCleanApi", return_value=api
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "alice@example.com", CONF_PASSWORD: "pw"},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "no_devices"}
    api.close.assert_awaited_once()


async def test_reauth_flow_updates_credentials(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_eufy_api
) -> None:
    """Reauth flow updates credentials on success and reports invalid_auth on failure."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    bad_api = _mock_api(login_side_effect=EufyCleanAuthError("expired"))
    with patch(
        "custom_components.eufy_clean.config_flow.EufyCleanApi", return_value=bad_api
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_REAUTH,
                "entry_id": mock_config_entry.entry_id,
            },
            data=mock_config_entry.data,
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reauth_confirm"

        failed = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "user@example.com", CONF_PASSWORD: "bad"},
        )
        assert failed["type"] is FlowResultType.FORM
        assert failed["errors"] == {"base": "invalid_auth"}
        bad_api.close.assert_awaited_once()

    good_api = _mock_api()
    with patch(
        "custom_components.eufy_clean.config_flow.EufyCleanApi", return_value=good_api
    ):
        ok = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "user@example.com", CONF_PASSWORD: "new-secret"},
        )

    assert ok["type"] is FlowResultType.ABORT
    assert ok["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_PASSWORD] == "new-secret"
    good_api.close.assert_awaited_once()


async def test_options_flow_map_rotation_saves_int(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_eufy_api
) -> None:
    """SelectSelector string values for map_rotation validate and persist as int."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM

    saved = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_MAP_ROTATION: "180", "next_action": "save"},
    )
    assert saved["type"] is FlowResultType.CREATE_ENTRY
    assert saved["data"][CONF_MAP_ROTATION] == 180
    assert isinstance(saved["data"][CONF_MAP_ROTATION], int)
