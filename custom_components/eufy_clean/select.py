"""Support for Eufy Clean select entities."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api.controllers import BaseDevice
from .const import DOMAIN
from .coordinator import EufyCleanDataUpdateCoordinator
from .entity import build_device_info

_LOGGER = logging.getLogger(__name__)


def _generic_room_name(name: str, room_id: int) -> bool:
    return name.strip().lower() == f"room {room_id}"


# Cleaning type options
CLEAN_TYPE_OPTIONS = {
    "sweep_only": "Sweep Only",
    "mop_only": "Mop Only",
    "sweep_and_mop": "Sweep and Mop",
}

# Mop water level options
MOP_LEVEL_OPTIONS = {
    "low": "Low",
    "medium": "Medium",
    "high": "High",
}

# Clean extent options
CLEAN_EXTENT_OPTIONS = {
    "normal": "Standard",
    "narrow": "Deep Clean",
    "quick": "Quick Clean",
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Eufy Clean select entities from a config entry."""
    coordinator: EufyCleanDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]

    entities = []
    for device in coordinator.devices.values():
        # Only add these for devices with novel API (mopping support)
        if device.is_novel_api:
            # Clean type and mop level when API reports support (from DPS) or model fallback
            if device.supports_clean_type:
                entities.append(EufyCleanTypeSelect(coordinator, device))
                entities.append(EufyMopLevelSelect(coordinator, device))
            entities.append(EufyCleanExtentSelect(coordinator, device))
            entities.append(EufyRoomSelect(coordinator, device))

    async_add_entities(entities)


class EufyCleanTypeSelect(
    CoordinatorEntity[EufyCleanDataUpdateCoordinator], SelectEntity
):
    """Select entity for cleaning type (sweep, mop, or both)."""

    _attr_has_entity_name = True
    _attr_name = "Clean Type"
    _attr_icon = "mdi:vacuum"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = list(CLEAN_TYPE_OPTIONS.values())

    def __init__(
        self,
        coordinator: EufyCleanDataUpdateCoordinator,
        device: BaseDevice,
    ) -> None:
        """Initialize the select entity."""
        super().__init__(coordinator)
        self._device = device
        self._attr_unique_id = f"{device.device_id}_clean_type"
        self._optimistic_option: str | None = None
        self._device_update_callback = self._handle_device_update

        self._attr_device_info = build_device_info(device)

    async def async_added_to_hass(self) -> None:
        """Subscribe to live device updates."""
        await super().async_added_to_hass()
        self._device.add_update_callback(self._device_update_callback)

    async def async_will_remove_from_hass(self) -> None:
        """Unsubscribe from live device updates."""
        self._device.remove_update_callback(self._device_update_callback)
        await super().async_will_remove_from_hass()

    def _handle_device_update(self) -> None:
        """Refresh when DPS updates arrive via MQTT."""
        if self._device.get_clean_type() is not None:
            self._optimistic_option = None
        self.async_write_ha_state()

    @property
    def current_option(self) -> str | None:
        """Return the current option synced from the vacuum."""
        key: str | None = None
        if self.coordinator.data and self._device.device_id in self.coordinator.data:
            key = self.coordinator.data[self._device.device_id].get("clean_type")
        if key is None:
            key = self._device.get_clean_type()
        if key in CLEAN_TYPE_OPTIONS:
            return CLEAN_TYPE_OPTIONS[key]
        return self._optimistic_option

    async def async_select_option(self, option: str) -> None:
        """Change the selected option."""
        option_key = next(
            (key for key, value in CLEAN_TYPE_OPTIONS.items() if value == option),
            None,
        )
        if option_key:
            await self._device.set_clean_type(option_key)
            self._optimistic_option = option
            self.async_write_ha_state()
            await self.coordinator.async_request_refresh()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        if (
            self.coordinator.data
            and self._device.device_id in self.coordinator.data
            and self.coordinator.data[self._device.device_id].get("clean_type")
            is not None
        ):
            self._optimistic_option = None
        self.async_write_ha_state()


class EufyMopLevelSelect(
    CoordinatorEntity[EufyCleanDataUpdateCoordinator], SelectEntity
):
    """Select entity for mop water level."""

    _attr_has_entity_name = True
    _attr_name = "Mop Water Level"
    _attr_icon = "mdi:water"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = list(MOP_LEVEL_OPTIONS.values())

    def __init__(
        self,
        coordinator: EufyCleanDataUpdateCoordinator,
        device: BaseDevice,
    ) -> None:
        """Initialize the select entity."""
        super().__init__(coordinator)
        self._device = device
        self._attr_unique_id = f"{device.device_id}_mop_level"
        self._optimistic_option: str | None = None
        self._device_update_callback = self._handle_device_update

        self._attr_device_info = build_device_info(device)

    async def async_added_to_hass(self) -> None:
        """Subscribe to live device updates."""
        await super().async_added_to_hass()
        self._device.add_update_callback(self._device_update_callback)

    async def async_will_remove_from_hass(self) -> None:
        """Unsubscribe from live device updates."""
        self._device.remove_update_callback(self._device_update_callback)
        await super().async_will_remove_from_hass()

    def _handle_device_update(self) -> None:
        """Refresh when DPS updates arrive via MQTT."""
        if self._device.get_mop_level() is not None:
            self._optimistic_option = None
        self.async_write_ha_state()

    @property
    def current_option(self) -> str | None:
        """Return the current option synced from the vacuum."""
        key: str | None = None
        if self.coordinator.data and self._device.device_id in self.coordinator.data:
            key = self.coordinator.data[self._device.device_id].get("mop_level")
        if key is None:
            key = self._device.get_mop_level()
        if key in MOP_LEVEL_OPTIONS:
            return MOP_LEVEL_OPTIONS[key]
        return self._optimistic_option

    async def async_select_option(self, option: str) -> None:
        """Change the selected option."""
        option_key = next(
            (key for key, value in MOP_LEVEL_OPTIONS.items() if value == option),
            None,
        )
        if option_key:
            await self._device.set_mop_level(option_key)
            self._optimistic_option = option
            self.async_write_ha_state()
            await self.coordinator.async_request_refresh()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        if (
            self.coordinator.data
            and self._device.device_id in self.coordinator.data
            and self.coordinator.data[self._device.device_id].get("mop_level")
            is not None
        ):
            self._optimistic_option = None
        self.async_write_ha_state()


class EufyCleanExtentSelect(
    CoordinatorEntity[EufyCleanDataUpdateCoordinator], SelectEntity
):
    """Select entity for cleaning extent/intensity."""

    _attr_has_entity_name = True
    _attr_name = "Clean Intensity"
    _attr_icon = "mdi:speedometer"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = list(CLEAN_EXTENT_OPTIONS.values())

    def __init__(
        self,
        coordinator: EufyCleanDataUpdateCoordinator,
        device: BaseDevice,
    ) -> None:
        """Initialize the select entity."""
        super().__init__(coordinator)
        self._device = device
        self._attr_unique_id = f"{device.device_id}_clean_extent"
        self._optimistic_option: str | None = None
        self._device_update_callback = self._handle_device_update

        self._attr_device_info = build_device_info(device)

    async def async_added_to_hass(self) -> None:
        """Subscribe to live device updates."""
        await super().async_added_to_hass()
        self._device.add_update_callback(self._device_update_callback)

    async def async_will_remove_from_hass(self) -> None:
        """Unsubscribe from live device updates."""
        self._device.remove_update_callback(self._device_update_callback)
        await super().async_will_remove_from_hass()

    def _handle_device_update(self) -> None:
        """Refresh when DPS updates arrive via MQTT."""
        if self._device.get_clean_extent() is not None:
            self._optimistic_option = None
        self.async_write_ha_state()

    @property
    def current_option(self) -> str | None:
        """Return the current option synced from the vacuum."""
        key: str | None = None
        if self.coordinator.data and self._device.device_id in self.coordinator.data:
            key = self.coordinator.data[self._device.device_id].get("clean_extent")
        if key is None:
            key = self._device.get_clean_extent()
        if key in CLEAN_EXTENT_OPTIONS:
            return CLEAN_EXTENT_OPTIONS[key]
        return self._optimistic_option

    async def async_select_option(self, option: str) -> None:
        """Change the selected option."""
        option_key = next(
            (key for key, value in CLEAN_EXTENT_OPTIONS.items() if value == option),
            None,
        )
        if option_key:
            await self._device.set_clean_extent(option_key)
            self._optimistic_option = option
            self.async_write_ha_state()
            await self.coordinator.async_request_refresh()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        if (
            self.coordinator.data
            and self._device.device_id in self.coordinator.data
            and self.coordinator.data[self._device.device_id].get("clean_extent")
            is not None
        ):
            self._optimistic_option = None
        self.async_write_ha_state()


class EufyRoomSelect(CoordinatorEntity[EufyCleanDataUpdateCoordinator], SelectEntity):
    """Select a room segment to clean."""

    _attr_has_entity_name = True
    _attr_name = "Clean Room"
    _attr_icon = "mdi:floor-plan"
    _attr_translation_key = "clean_room"

    def __init__(
        self,
        coordinator: EufyCleanDataUpdateCoordinator,
        device: BaseDevice,
    ) -> None:
        """Initialize the room select entity."""
        super().__init__(coordinator)
        self._device = device
        self._attr_unique_id = f"{device.device_id}_clean_room"
        self._rooms: dict[int, str] = {}
        self._room_options: dict[str, int] = {}
        self._current_option: str | None = None
        self._room_store: Store | None = None
        self._device_update_callback = self._handle_device_update

        self._attr_device_info = build_device_info(device)
        self._refresh_room_options()

    async def async_added_to_hass(self) -> None:
        """Subscribe to live map/room updates from the device."""
        await super().async_added_to_hass()
        self._room_store = Store(
            self.hass, 1, f"{DOMAIN}_rooms_{self._device.device_id}"
        )
        saved = await self._room_store.async_load()
        if isinstance(saved, dict) and saved:
            self._rooms = {int(room_id): str(name) for room_id, name in saved.items()}
            self._publish_room_options()
        self._device.add_update_callback(self._device_update_callback)
        if self._refresh_room_options():
            self.async_write_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        """Unsubscribe from device updates."""
        await super().async_will_remove_from_hass()
        self._device.remove_update_callback(self._device_update_callback)

    def _handle_device_update(self) -> None:
        """Refresh options when room names arrive from the map stream."""
        if self._refresh_room_options():
            self.async_write_ha_state()

    def _get_rooms(self) -> list[dict[str, Any]]:
        if self.coordinator.data and self._device.device_id in self.coordinator.data:
            rooms = self.coordinator.data[self._device.device_id].get("rooms")
            if rooms:
                return rooms
        return self._device.get_rooms()

    def _refresh_room_options(self) -> bool:
        incoming: list[tuple[int, str]] = []
        for room in self._get_rooms():
            raw_id = room.get("id")
            if raw_id is None:
                continue
            room_id = int(raw_id)
            name = str(room.get("name") or "").strip() or f"Room {room_id}"
            incoming.append((room_id, name))
        if not incoming:
            return False
        has_real_name = any(
            not _generic_room_name(name, room_id) for room_id, name in incoming
        )
        updated = {} if has_real_name else dict(self._rooms)
        for room_id, name in incoming:
            previous = self._rooms.get(room_id)
            if (
                previous
                and _generic_room_name(name, room_id)
                and not _generic_room_name(previous, room_id)
            ):
                name = previous
            updated[room_id] = name
        if updated == self._rooms:
            return False
        self._rooms = updated
        self._publish_room_options()
        self._schedule_room_save()
        return True

    def _publish_room_options(self) -> None:
        self._room_options = {
            f"{name} ({room_id})": room_id
            for room_id, name in sorted(self._rooms.items())
        }
        self._attr_options = list(self._room_options) or ["No rooms discovered"]
        if self._current_option not in self._room_options:
            self._current_option = next(iter(self._room_options), None)

    def _schedule_room_save(self) -> None:
        if self._room_store is None:
            return
        self._room_store.async_delay_save(
            lambda: {str(room_id): name for room_id, name in self._rooms.items()},
            1,
        )

    @property
    def current_option(self) -> str | None:
        """Return the current option."""
        if not self._room_options:
            return "No rooms discovered"
        if self._current_option in self._room_options:
            return self._current_option
        return next(iter(self._room_options))

    async def async_select_option(self, option: str) -> None:
        """Start cleaning the selected room segment."""
        room_id = self._room_options.get(option)
        if room_id is None:
            _LOGGER.warning("Unknown room option selected: %s", option)
            return
        self._current_option = option
        self.async_write_ha_state()
        await self._device.clean_rooms([room_id])
        await self.coordinator.async_request_refresh()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._refresh_room_options()
        self.async_write_ha_state()
