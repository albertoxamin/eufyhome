"""Shared entity helpers for Eufy Clean."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo

from .api.controllers import BaseDevice
from .const import DOMAIN, EUFY_CLEAN_DEVICES, MANUFACTURER


def build_device_info(device: BaseDevice) -> DeviceInfo:
    """Build shared DeviceInfo for a Eufy Clean device."""
    model_name = EUFY_CLEAN_DEVICES.get(device.device_model, device.device_model)
    return DeviceInfo(
        identifiers={(DOMAIN, device.device_id)},
        name=device.device_name or f"Eufy {model_name}",
        manufacturer=MANUFACTURER,
        model=model_name,
        sw_version=device.device_model,
    )
