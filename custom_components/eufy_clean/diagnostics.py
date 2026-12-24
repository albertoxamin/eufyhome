"""Diagnostics support for Eufy Clean."""

from __future__ import annotations

import re
from typing import Any

from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .coordinator import EufyCleanDataUpdateCoordinator

_EMAIL_RE = re.compile(r"[^@\s()]+@[^@\s()]+\.[^@\s()]+")

TO_REDACT = {
    CONF_PASSWORD,
    CONF_USERNAME,
    "email",
    "access_token",
    "user_center_token",
    "gtoken",
    "private_key",
    "certificate_pem",
}


def _redact_title(title: str, username: str | None) -> str:
    """Redact the account email/username from a config entry title."""
    redacted = title
    if username:
        redacted = redacted.replace(username, REDACTED)
    return _EMAIL_RE.sub(REDACTED, redacted)


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator: EufyCleanDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]

    devices_info = {}
    for device_id, device in coordinator.devices.items():
        devices_info[device_id] = {
            "device_name": device.device_name,
            "device_model": device.device_model,
            "api_type": device._api_type,
            "is_novel_api": device.is_novel_api,
            "robovac_data": async_redact_data(device._robovac_data, TO_REDACT),
        }

    return {
        "entry": {
            "title": _redact_title(entry.title, entry.data.get(CONF_USERNAME)),
            "data": async_redact_data(entry.data, TO_REDACT),
        },
        "devices": devices_info,
        "coordinator_data": async_redact_data(coordinator.data, TO_REDACT),
    }
