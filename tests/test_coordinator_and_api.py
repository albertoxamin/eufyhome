"""Tests for EufyCleanApi, coordinator polling/auth, MQTT hardening, and asset preload."""

from __future__ import annotations

import os
import threading
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from pytest_homeassistant.common import MockConfigEntry

from custom_components.eufy_clean.api.controllers import BaseDevice, MqttDevice
from custom_components.eufy_clean.api.eufy_api import (
    REQUEST_TIMEOUT,
    EufyCleanApi,
    EufyCleanAuthError,
)
from custom_components.eufy_clean.api.map_stream import (
    _bundled_icon,
    preload_bundled_icons,
)
from custom_components.eufy_clean.coordinator import EufyCleanDataUpdateCoordinator


class _FakeResponse:
    def __init__(self, status: int, payload: dict) -> None:
        self.status = status
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def json(self, **_kwargs):
        return self._payload

    async def text(self):
        return str(self._payload)


async def test_api_shared_session_not_closed_and_timeout_passed() -> None:
    """Shared session is passed timeout and not closed when EufyCleanApi.close() runs."""
    session = MagicMock()
    session.closed = False
    session.close = AsyncMock()
    session.post = MagicMock(return_value=_FakeResponse(401, {"error": "denied"}))

    api = EufyCleanApi("user@example.com", "wrong", session=session)
    with pytest.raises(EufyCleanAuthError):
        await api.login()

    assert session.post.call_args.kwargs["timeout"] == REQUEST_TIMEOUT
    await api.close()
    session.close.assert_not_awaited()


async def test_coordinator_setup_raises_auth_failed(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Expired/invalid credentials during setup raise ConfigEntryAuthFailed."""
    api = MagicMock()
    api.login = AsyncMock(side_effect=EufyCleanAuthError("expired"))
    coordinator = EufyCleanDataUpdateCoordinator(hass, mock_config_entry, api)

    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator.async_setup()


async def test_coordinator_fetches_mqtt_device_list_once_per_poll(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Polling multiple MQTT vacuums calls get_mqtt_devices once instead of N times."""
    api = MagicMock()
    api.get_mqtt_devices = AsyncMock(
        return_value=[
            {"device_sn": "dev1", "dps": {"163": 85}},
            {"device_sn": "dev2", "dps": {"163": 42}},
        ]
    )
    coordinator = EufyCleanDataUpdateCoordinator(hass, mock_config_entry, api)

    session = MagicMock()
    dev1 = MqttDevice(
        {"device_id": "dev1", "device_model": "T2280", "api_type": "novel"},
        {},
        "udid",
        {},
        session,
    )
    dev2 = MqttDevice(
        {"device_id": "dev2", "device_model": "T2280", "api_type": "novel"},
        {},
        "udid",
        {},
        session,
    )
    dev1.request_map_download = AsyncMock()
    dev2.request_map_download = AsyncMock()
    coordinator.devices = {"dev1": dev1, "dev2": dev2}

    data = await coordinator._async_update_data()

    api.get_mqtt_devices.assert_awaited_once()
    assert data["dev1"]["battery_level"] == 85
    assert data["dev2"]["battery_level"] == 42


async def test_coordinator_poll_raises_auth_failed_on_expired_token(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Expired token during poll raises ConfigEntryAuthFailed to trigger reauth."""
    api = MagicMock()
    api.get_mqtt_devices = AsyncMock(side_effect=EufyCleanAuthError("token expired"))
    coordinator = EufyCleanDataUpdateCoordinator(hass, mock_config_entry, api)

    dev = MqttDevice(
        {"device_id": "dev1", "device_model": "T2280", "api_type": "novel"},
        {},
        "udid",
        {},
        MagicMock(),
    )
    coordinator.devices = {"dev1": dev}

    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_mqtt_tls_verified_and_disconnect_cleans_certs() -> None:
    """MqttDevice never disables TLS verification and cleans up temp cert files."""
    fake_client = MagicMock()

    dev = MqttDevice(
        {"device_id": "dev1", "device_model": "T2280", "api_type": "novel"},
        {
            "certificate_pem": "CERT",
            "private_key": "KEY",
            "endpoint_addr": "",
            "user_id": "u1",
        },
        "udid",
        {},
        MagicMock(),
    )

    with patch("paho.mqtt.client.Client", return_value=fake_client) as mock_client_cls:
        await dev.connect()

    import paho.mqtt.client as mqtt_client
    from paho.mqtt.packettypes import PacketTypes
    from paho.mqtt.reasoncodes import ReasonCode

    assert (
        mock_client_cls.call_args.kwargs["callback_api_version"]
        is mqtt_client.CallbackAPIVersion.VERSION2
    )
    fake_client.tls_set.assert_called_once()
    fake_client.tls_insecure_set.assert_not_called()
    cert_path, key_path = dev._cert_path, dev._key_path
    assert cert_path and os.path.exists(cert_path)
    assert key_path and os.path.exists(key_path)

    dev._on_connect(
        fake_client, None, {}, ReasonCode(PacketTypes.CONNACK, aName="Success"), None
    )
    assert dev._connected is True
    assert fake_client.subscribe.call_count == 3

    dev._on_disconnect(
        fake_client,
        None,
        {},
        ReasonCode(PacketTypes.DISCONNECT, aName="Normal disconnection"),
        None,
    )
    assert dev._connected is False

    dev._on_connect(
        fake_client,
        None,
        {},
        ReasonCode(PacketTypes.CONNACK, aName="Not authorized"),
        None,
    )
    assert dev._connected is False

    await dev.disconnect()
    fake_client.disconnect.assert_called_once()
    fake_client.loop_stop.assert_called_once()
    assert not os.path.exists(cert_path)
    assert not os.path.exists(key_path)


def test_base_device_map_data_thread_safe() -> None:
    """Concurrent map_data writes from background threads do not corrupt reads."""
    dev = BaseDevice(
        {"device_id": "dev1", "device_model": "T2280", "api_type": "novel"}
    )
    errors: list[Exception] = []

    def writer(start: int) -> None:
        try:
            for i in range(start, start + 50):
                dev.map_data({"163": i % 100})
        except Exception as err:  # pragma: no cover
            errors.append(err)

    threads = [threading.Thread(target=writer, args=(n * 50,)) for n in range(4)]
    for t in threads:
        t.start()
    for _ in range(100):
        _ = dev.get_battery_level()
    for t in threads:
        t.join()

    assert not errors


def test_preload_bundled_icons_caches_nomop() -> None:
    """Preloading bundled map sprites populates the in-memory cache."""
    preload_bundled_icons()
    assert _bundled_icon("nomop.png") is not None
    assert _bundled_icon("nogo.png") is not None


async def test_api_non_json_401_raises_auth_error() -> None:
    """Plain-text/HTML 401 on get_mqtt_devices still raises EufyCleanAuthError."""

    class _Html401:
        status = 401

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def json(self, **_kwargs):
            raise ValueError("not json")

    session = MagicMock()
    session.closed = False
    session.post = MagicMock(return_value=_Html401())
    api = EufyCleanApi("user@example.com", "pw", session=session)
    api._user_info = {"user_center_token": "tok", "gtoken": "g"}

    with pytest.raises(EufyCleanAuthError):
        await api.get_mqtt_devices()


def test_tls_setup_failure_cleans_up_temp_files() -> None:
    """If tls_set raises, _setup_tls_sync deletes the temporary cert and key files."""
    created: list[str] = []
    fake_client = MagicMock()

    def _boom(*, certfile: str, keyfile: str) -> None:
        created.extend([certfile, keyfile])
        raise ValueError("bad cert")

    fake_client.tls_set.side_effect = _boom
    dev = MqttDevice(
        {"device_id": "dev1", "device_model": "T2280", "api_type": "novel"},
        {},
        "udid",
        {},
        MagicMock(),
    )

    with pytest.raises(ValueError, match="bad cert"):
        dev._setup_tls_sync(fake_client, "CERT", "KEY")

    assert len(created) == 2
    assert all(not os.path.exists(p) for p in created)
