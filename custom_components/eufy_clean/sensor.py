"""Support for Eufy Clean sensors."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api.controllers import BaseDevice
from .const import DOMAIN
from .coordinator import EufyCleanDataUpdateCoordinator
from .entity import build_device_info

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class EufyCleanSensorEntityDescription(SensorEntityDescription):
    """Describes Eufy Clean sensor entity."""

    value_fn: Callable[[dict[str, Any]], Any]


SENSOR_DESCRIPTIONS: tuple[EufyCleanSensorEntityDescription, ...] = (
    EufyCleanSensorEntityDescription(
        key="battery",
        translation_key="battery",
        name="Battery",
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=PERCENTAGE,
        value_fn=lambda data: data.get("battery_level"),
    ),
    EufyCleanSensorEntityDescription(
        key="work_status",
        translation_key="work_status",
        name="Work Status",
        icon="mdi:robot-vacuum",
        value_fn=lambda data: data.get("work_status", "unknown"),
    ),
    EufyCleanSensorEntityDescription(
        key="work_mode",
        translation_key="work_mode",
        name="Work Mode",
        icon="mdi:cog",
        value_fn=lambda data: data.get("work_mode", "unknown"),
    ),
    EufyCleanSensorEntityDescription(
        key="clean_speed",
        translation_key="clean_speed",
        name="Clean Speed",
        icon="mdi:speedometer",
        value_fn=lambda data: data.get("clean_speed", "standard"),
    ),
    EufyCleanSensorEntityDescription(
        key="error_code",
        translation_key="error_code",
        name="Error",
        icon="mdi:alert-circle",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.get("error_code", "none"),
    ),
    # Consumable usage sensors (DPS 168) - values are usage hours
    EufyCleanSensorEntityDescription(
        key="rolling_brush_usage",
        translation_key="rolling_brush_usage",
        name="Rolling Brush Usage",
        icon="mdi:brush",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=UnitOfTime.HOURS,
        value_fn=lambda data: data.get("consumables", {}).get("rolling_brush"),
    ),
    EufyCleanSensorEntityDescription(
        key="side_brush_usage",
        translation_key="side_brush_usage",
        name="Side Brush Usage",
        icon="mdi:brush",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=UnitOfTime.HOURS,
        value_fn=lambda data: data.get("consumables", {}).get("side_brush"),
    ),
    EufyCleanSensorEntityDescription(
        key="filter_usage",
        translation_key="filter_usage",
        name="Filter Usage",
        icon="mdi:air-filter",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=UnitOfTime.HOURS,
        value_fn=lambda data: data.get("consumables", {}).get("filter"),
    ),
    EufyCleanSensorEntityDescription(
        key="mop_pad_usage",
        translation_key="mop_pad_usage",
        name="Mop Pad Usage",
        icon="mdi:square-rounded",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=UnitOfTime.HOURS,
        value_fn=lambda data: data.get("consumables", {}).get("mop_pad"),
    ),
    # Cleaning statistics sensors (DPS 167)
    EufyCleanSensorEntityDescription(
        key="total_cleans",
        translation_key="total_cleans",
        name="Total Cleans",
        icon="mdi:counter",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.get("cleaning_statistics", {}).get("total_cleans"),
    ),
    EufyCleanSensorEntityDescription(
        key="total_area_cleaned",
        translation_key="total_area_cleaned",
        name="Total Area Cleaned",
        icon="mdi:texture-box",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement="m²",
        value_fn=lambda data: (
            round(data.get("cleaning_statistics", {}).get("total_area", 0) / 10000, 1)
            if data.get("cleaning_statistics", {}).get("total_area")
            else None
        ),
    ),
    EufyCleanSensorEntityDescription(
        key="total_cleaning_time",
        translation_key="total_cleaning_time",
        name="Total Cleaning Time",
        icon="mdi:clock-outline",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=UnitOfTime.HOURS,
        value_fn=lambda data: (
            round(data.get("cleaning_statistics", {}).get("total_time_min", 0) / 60, 1)
            if data.get("cleaning_statistics", {}).get("total_time_min")
            else None
        ),
    ),
)

# Station-specific sensors (novel API only)
STATION_SENSOR_DESCRIPTIONS: tuple[EufyCleanSensorEntityDescription, ...] = (
    EufyCleanSensorEntityDescription(
        key="station_operation",
        translation_key="station_operation",
        name="Station Activity",
        icon="mdi:washing-machine",
        value_fn=lambda data: data.get("station_status", {}).get("operation_label"),
    ),
    EufyCleanSensorEntityDescription(
        key="dock_status",
        translation_key="dock_status",
        name="Dock Status",
        icon="mdi:home-circle",
        value_fn=lambda data: _derive_dock_status(data.get("station_status", {})),
    ),
    EufyCleanSensorEntityDescription(
        key="clean_water_level",
        translation_key="clean_water_level",
        name="Clean Water Level",
        icon="mdi:water-percent",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        value_fn=lambda data: data.get("station_status", {}).get("clean_water_pct"),
    ),
)


def _derive_dock_status(station: dict[str, Any]) -> str | None:
    """Derive a human-readable dock status from station_status dict."""
    if not station.get("connected", False):
        return None
    operation = station.get("operation_label")
    if operation and station.get("is_busy"):
        return operation
    if station.get("collecting_dust", False):
        return "Emptying dust bin"
    state = station.get("state", "idle")
    if state == "washing":
        return "Washing mop"
    if state == "drying":
        return "Drying mop"
    if state == "removing_scale":
        return "Removing scale"
    return "Idle"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Eufy Clean sensors from a config entry."""
    coordinator: EufyCleanDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]

    entities = []
    for device in coordinator.devices.values():
        for description in SENSOR_DESCRIPTIONS:
            entities.append(EufyCleanSensor(coordinator, device, description))
        if device.is_novel_api:
            for description in STATION_SENSOR_DESCRIPTIONS:
                entities.append(
                    EufyCleanStationSensor(coordinator, device, description)
                )
        if hasattr(device, "get_robot_room"):
            entities.append(EufyCleanRoomSensor(coordinator, device))

    async_add_entities(entities)


class EufyCleanSensor(CoordinatorEntity[EufyCleanDataUpdateCoordinator], SensorEntity):
    """Representation of a Eufy Clean sensor."""

    _attr_has_entity_name = True
    entity_description: EufyCleanSensorEntityDescription

    def __init__(
        self,
        coordinator: EufyCleanDataUpdateCoordinator,
        device: BaseDevice,
        description: EufyCleanSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._device = device
        self.entity_description = description
        self._attr_unique_id = f"{device.device_id}_{description.key}"
        self._attr_device_info = build_device_info(device)

    @property
    def native_value(self) -> Any:
        """Return the state of the sensor."""
        if self.coordinator.data and self._device.device_id in self.coordinator.data:
            return self.entity_description.value_fn(
                self.coordinator.data[self._device.device_id]
            )
        return None

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self.async_write_ha_state()


class EufyCleanStationSensor(
    CoordinatorEntity[EufyCleanDataUpdateCoordinator], SensorEntity
):
    """Representation of a Eufy Clean station sensor."""

    _attr_has_entity_name = True
    entity_description: EufyCleanSensorEntityDescription

    def __init__(
        self,
        coordinator: EufyCleanDataUpdateCoordinator,
        device: BaseDevice,
        description: EufyCleanSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._device = device
        self.entity_description = description
        self._attr_unique_id = f"{device.device_id}_{description.key}"
        self._attr_device_info = build_device_info(device)

    @property
    def available(self) -> bool:
        """Return True if station is connected."""
        if self.coordinator.data and self._device.device_id in self.coordinator.data:
            station = self.coordinator.data[self._device.device_id].get(
                "station_status", {}
            )
            return station.get("connected", False)
        return False

    @property
    def native_value(self) -> Any:
        """Return the state of the sensor."""
        if self.coordinator.data and self._device.device_id in self.coordinator.data:
            return self.entity_description.value_fn(
                self.coordinator.data[self._device.device_id]
            )
        return None

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self.async_write_ha_state()


class EufyCleanRoomSensor(
    CoordinatorEntity[EufyCleanDataUpdateCoordinator], SensorEntity
):
    """Room under the robot, read from the map mask at the live pose."""

    _attr_has_entity_name = True
    _attr_translation_key = "robot_room"
    _attr_name = "Room"
    _attr_icon = "mdi:floor-plan"

    def __init__(
        self,
        coordinator: EufyCleanDataUpdateCoordinator,
        device: BaseDevice,
    ) -> None:
        """Initialize the room sensor."""
        super().__init__(coordinator)
        self._device = device
        self._attr_unique_id = f"{device.device_id}_robot_room"
        self._attr_device_info = build_device_info(device)

    async def async_added_to_hass(self) -> None:
        """Subscribe to live pose updates, not only the 30s poll."""
        await super().async_added_to_hass()
        self._device.add_update_callback(self._handle_device_update)

    async def async_will_remove_from_hass(self) -> None:
        """Drop the live pose subscription."""
        self._device.remove_update_callback(self._handle_device_update)
        await super().async_will_remove_from_hass()

    def _handle_device_update(self) -> None:
        """Refresh when the MQTT stream moves the robot."""
        self.async_write_ha_state()

    @property
    def native_value(self) -> str | None:
        """Return the room name, or None outside every room."""
        return self._device.get_robot_room()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the room id used by clean_rooms."""
        return {"room_id": self._device.get_robot_room_id()}
