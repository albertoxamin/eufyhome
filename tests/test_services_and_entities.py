"""Tests for services, select state sync, entity metadata, diagnostics, and docs."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import tomllib
import yaml
from homeassistant.components.diagnostics import REDACTED
from homeassistant.components.sensor import SensorStateClass
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.eufy_clean.api.controllers import BaseDevice
from custom_components.eufy_clean.api.proto_utils import (
    CLEAN_EXTENT_NARROW,
    CLEAN_TYPE_MOP_ONLY,
    MOP_LEVEL_HIGH,
    encode_clean_param,
)
from custom_components.eufy_clean.const import DOMAIN
from custom_components.eufy_clean.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.eufy_clean.entity import build_device_info
from custom_components.eufy_clean.select import (
    EufyCleanExtentSelect,
    EufyCleanTypeSelect,
    EufyMopLevelSelect,
)
from custom_components.eufy_clean.sensor import (
    SENSOR_DESCRIPTIONS,
    STATION_SENSOR_DESCRIPTIONS,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPONENT_DIR = REPO_ROOT / "custom_components" / "eufy_clean"


def _make_novel_device(device_id: str) -> BaseDevice:
    dev = BaseDevice(
        {
            "device_id": device_id,
            "device_model": "T2280",
            "device_name": f"Vac {device_id}",
            "api_type": "novel",
            "supports_clean_type": True,
        }
    )
    dev.send_command = AsyncMock()
    dev.clean_rooms = AsyncMock()
    dev.start = AsyncMock()
    dev.station_wash_mop = AsyncMock()
    return dev


def test_selects_sync_from_device_dps_and_coordinator() -> None:
    """Clean type, mop level, and clean extent selects reflect actual DPS 154 state."""
    dev = _make_novel_device("T2280-1")
    encoded = encode_clean_param(
        clean_type=CLEAN_TYPE_MOP_ONLY,
        mop_level=MOP_LEVEL_HIGH,
        clean_extent=CLEAN_EXTENT_NARROW,
    )
    dev.map_data({"154": encoded})

    assert dev.get_clean_type() == "mop_only"
    assert dev.get_mop_level() == "high"
    assert dev.get_clean_extent() == "narrow"

    coordinator = MagicMock()
    coordinator.data = {
        "T2280-1": {
            "clean_type": dev.get_clean_type(),
            "mop_level": dev.get_mop_level(),
            "clean_extent": dev.get_clean_extent(),
        }
    }
    coordinator.async_request_refresh = AsyncMock()

    clean_type = EufyCleanTypeSelect(coordinator, dev)
    mop_level = EufyMopLevelSelect(coordinator, dev)
    clean_extent = EufyCleanExtentSelect(coordinator, dev)

    assert clean_type.current_option == "Mop Only"
    assert mop_level.current_option == "High"
    assert clean_extent.current_option == "Deep Clean"
    assert clean_type.entity_category is EntityCategory.CONFIG
    assert mop_level.entity_category is EntityCategory.CONFIG
    assert clean_extent.entity_category is EntityCategory.CONFIG
    assert clean_type.device_info == build_device_info(dev)

    # Proto3 omits zero-valued enum fields inside present submessages
    import base64

    from custom_components.eufy_clean.api.proto_utils import (
        encode_protobuf_field,
        encode_varint,
    )

    zero_inner = (
        encode_protobuf_field(1, 2, b"")
        + encode_protobuf_field(3, 2, b"")
        + encode_protobuf_field(4, 2, b"")
    )
    zero_outer = encode_protobuf_field(1, 2, zero_inner)
    zero_b64 = base64.b64encode(encode_varint(len(zero_outer)) + zero_outer).decode()
    dev.map_data({"154": zero_b64})
    assert dev.get_clean_type() == "sweep_only"
    assert dev.get_clean_extent() == "normal"
    assert dev.get_mop_level() == "low"


async def test_services_target_all_selected_and_avoid_prefix_collision(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_eufy_api
) -> None:
    """Multi-device calls hit every selected device and dev1 never matches dev10."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    dev1 = _make_novel_device("dev1")
    dev10 = _make_novel_device("dev10")
    hass.data[DOMAIN][mock_config_entry.entry_id].devices = {
        "dev1": dev1,
        "dev10": dev10,
    }

    registry = er.async_get(hass)
    e1 = registry.async_get_or_create(
        "vacuum", DOMAIN, "dev1", config_entry=mock_config_entry
    )
    e10 = registry.async_get_or_create(
        "vacuum", DOMAIN, "dev10", config_entry=mock_config_entry
    )

    # Targeting only dev10 must NOT trigger dev1, and single-string options work
    await hass.services.async_call(
        DOMAIN,
        "clean_rooms",
        {
            "entity_id": [e10.entity_id],
            "room_ids": [1, 2],
            "clean_times": 2,
            "suction": "turbo",
            "mop": "high",
            "kind": "both",
        },
        blocking=True,
    )
    dev1.clean_rooms.assert_not_awaited()
    dev10.clean_rooms.assert_awaited_once_with([1, 2], 2, ["turbo"], ["high"], ["both"])

    # Targeting both dev1 and dev10 must trigger both
    await hass.services.async_call(
        DOMAIN,
        "start_clean",
        {"entity_id": [e1.entity_id, e10.entity_id], "clean_times": 1},
        blocking=True,
    )
    dev1.start.assert_awaited_once_with(1, None)
    dev10.start.assert_awaited_once_with(1, None)


async def test_diagnostics_redacts_email_in_title_and_data(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_eufy_api
) -> None:
    """Diagnostics redact username, password, and the email inside entry.title."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    diag = await async_get_config_entry_diagnostics(hass, mock_config_entry)
    assert "user@example.com" not in diag["entry"]["title"]
    assert REDACTED in diag["entry"]["title"]
    assert diag["entry"]["data"][CONF_USERNAME] == REDACTED
    assert diag["entry"]["data"][CONF_PASSWORD] == REDACTED


def test_numeric_sensors_have_state_class() -> None:
    """Every numeric sensor defines a SensorStateClass for long-term statistics."""
    by_key = {d.key: d for d in (*SENSOR_DESCRIPTIONS, *STATION_SENSOR_DESCRIPTIONS)}
    assert by_key["battery"].state_class is SensorStateClass.MEASUREMENT
    assert by_key["clean_water_level"].state_class is SensorStateClass.MEASUREMENT
    for key in (
        "rolling_brush_usage",
        "side_brush_usage",
        "filter_usage",
        "mop_pad_usage",
        "total_cleans",
        "total_area_cleaned",
        "total_cleaning_time",
    ):
        assert by_key[key].state_class is SensorStateClass.TOTAL_INCREASING
        assert by_key[key].entity_category is EntityCategory.DIAGNOSTIC


def test_metadata_and_service_docs_in_sync() -> None:
    """manifest.json, hacs.json, pyproject.toml, services.yaml, and translations align."""
    manifest = json.loads((COMPONENT_DIR / "manifest.json").read_text())
    hacs = json.loads((REPO_ROOT / "hacs.json").read_text())
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    services = yaml.safe_load((COMPONENT_DIR / "services.yaml").read_text())
    strings = json.loads((COMPONENT_DIR / "strings.json").read_text())
    en = json.loads((COMPONENT_DIR / "translations" / "en.json").read_text())

    assert "min_homassistant_version" not in manifest
    assert pyproject["project"]["version"] == manifest["version"]
    assert set(hacs["domains"]) == {
        "vacuum",
        "sensor",
        "binary_sensor",
        "button",
        "select",
        "camera",
        "number",
        "scene",
        "switch",
        "time",
    }
    assert strings == en
    assert set(strings["services"].keys()) == set(services.keys())
    for svc_name, svc_def in services.items():
        assert set(strings["services"][svc_name]["fields"].keys()) == set(
            svc_def["fields"].keys()
        )
