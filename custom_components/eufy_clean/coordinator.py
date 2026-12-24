"""Data update coordinator for Eufy Clean."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import EufyCleanApi, EufyCleanAuthError
from .api.controllers import BaseDevice, CloudDevice, MqttDevice
from .api.map_stream import preload_bundled_icons
from .const import CONF_MAP_ROTATION, DEFAULT_MAP_ROTATION, DOMAIN, UPDATE_INTERVAL

_LOGGER = logging.getLogger(__name__)


class EufyCleanDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Class to manage fetching Eufy Clean data."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        api: EufyCleanApi,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=UPDATE_INTERVAL),
        )
        self.api = api
        self.entry = entry
        self.devices: dict[str, BaseDevice] = {}

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch data from Eufy Clean API."""
        try:
            # Fetch each device list once per poll instead of once per vacuum.
            mqtt_dps_by_id: dict[str, dict[str, Any]] = {}
            if any(isinstance(d, MqttDevice) for d in self.devices.values()):
                for dev in await self.api.get_mqtt_devices():
                    dev_id = dev.get("device_sn", dev.get("id", ""))
                    if dev_id:
                        mqtt_dps_by_id[dev_id] = dev.get("dps", {})

            cloud_dps_by_id: dict[str, dict[str, Any]] = {}
            if any(isinstance(d, CloudDevice) for d in self.devices.values()):
                for dev in await self.api.get_cloud_devices():
                    dev_id = dev.get("id", "")
                    if dev_id:
                        cloud_dps_by_id[dev_id] = dev.get("dps", {})

            # Update all devices
            for device_id, device in self.devices.items():
                try:
                    if isinstance(device, MqttDevice) and device_id in mqtt_dps_by_id:
                        await device.update(prefetched_dps=mqtt_dps_by_id[device_id])
                    elif (
                        isinstance(device, CloudDevice) and device_id in cloud_dps_by_id
                    ):
                        await device.update(prefetched_dps=cloud_dps_by_id[device_id])
                    else:
                        await device.update()
                except EufyCleanAuthError:
                    raise
                except Exception as err:
                    _LOGGER.error("Error updating device %s: %s", device_id, err)

            # Return aggregated device data
            return {
                device_id: {
                    "battery_level": device.get_battery_level(),
                    "state": device.get_state(),
                    "work_status": device.get_work_status(),
                    "work_mode": device.get_work_mode(),
                    "clean_speed": device.get_clean_speed(),
                    "clean_type": device.get_clean_type(),
                    "mop_level": device.get_mop_level(),
                    "clean_extent": device.get_clean_extent(),
                    "error_code": device.get_error_code(),
                    "is_charging": device.is_charging(),
                    "is_docked": device.is_docked(),
                    "volume": device.get_volume(),
                    "scenes": device.get_scenes(),
                    "dnd": device.get_dnd(),
                    "boost_iq": device.get_boost_iq(),
                    "cleaning_statistics": device.get_cleaning_statistics(),
                    "consumables": device.get_consumables(),
                    "station_status": device.get_station_status(),
                    "rooms": device.get_rooms(),
                }
                for device_id, device in self.devices.items()
            }
        except EufyCleanAuthError as err:
            raise ConfigEntryAuthFailed(
                "Eufy Clean authentication expired; please re-authenticate"
            ) from err
        except Exception as err:
            raise UpdateFailed(f"Error communicating with API: {err}") from err

    def apply_map_options(self) -> None:
        """Push saved map-look options to connected devices."""
        for device in self.devices.values():
            apply = getattr(device, "apply_render_options", None)
            if apply is not None:
                apply(self.entry.options)

    async def async_setup(self) -> bool:
        """Set up the coordinator."""
        try:
            # Login to API
            await self.api.login()

            # Get all devices
            devices = await self.api.get_all_devices()

            if not devices:
                _LOGGER.warning("No devices found")
                return False

            # Preload bundled map PNG assets off the event loop before any render
            await self.hass.async_add_executor_job(preload_bundled_icons)

            # Reuse Home Assistant's shared HTTP session
            session = async_get_clientsession(self.hass)

            # Initialize device controllers
            for device_data in devices:
                device_id = device_data.get("device_id", "")
                if not device_id:
                    continue

                is_mqtt = device_data.get("mqtt", False)
                map_rotation = int(
                    self.entry.options.get(CONF_MAP_ROTATION, DEFAULT_MAP_ROTATION)
                )

                if is_mqtt:
                    device = MqttDevice(
                        device_config=device_data,
                        mqtt_credentials=self.api.mqtt_credentials,
                        openudid=self.api.openudid,
                        user_info=self.api.user_info,
                        session=session,
                        map_rotation=map_rotation,
                    )
                    device.apply_render_options(self.entry.options)
                    store = Store(self.hass, 1, f"{DOMAIN}_map_{device_id}")
                    device.attach_map_store(store)
                    saved = await store.async_load()
                    if isinstance(saved, dict):
                        device.restore_map_snapshot(saved)
                else:
                    device = CloudDevice(
                        device_config=device_data,
                        session=session,
                        access_token=self.api._access_token,
                        openudid=self.api.openudid,
                    )

                # Connect to device
                await device.connect()
                self.devices[device_id] = device

                _LOGGER.info(
                    "Initialized device: %s (%s) - %s",
                    device.device_name,
                    device.device_id,
                    "MQTT" if is_mqtt else "Cloud",
                )

            return True

        except EufyCleanAuthError as err:
            raise ConfigEntryAuthFailed(
                "Eufy Clean authentication failed; please re-authenticate"
            ) from err
        except Exception as err:
            _LOGGER.error("Error setting up coordinator: %s", err)
            return False

    async def async_shutdown(self) -> None:
        """Shutdown the coordinator."""
        # Disconnect all MQTT devices
        for device in self.devices.values():
            if isinstance(device, MqttDevice):
                await device.disconnect()

        # Close API session if owned by the client
        await self.api.close()

    def get_device(self, device_id: str) -> BaseDevice | None:
        """Get a device by ID."""
        return self.devices.get(device_id)
