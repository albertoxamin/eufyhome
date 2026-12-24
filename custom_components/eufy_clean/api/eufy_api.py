"""Eufy Clean API implementation."""

from __future__ import annotations

import hashlib
import logging
import secrets
from typing import Any

import aiohttp

from ..const import EUFY_CLEAN_DEVICES, EUFY_CLEAN_SUPPORTS_CLEAN_TYPE, NOVEL_DPS_MAP
from .proto_utils import decode_clean_param

_LOGGER = logging.getLogger(__name__)

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)
_AUTH_ERROR_CODES = frozenset({401, 403, 100001, 26006})


class EufyCleanAuthError(Exception):
    """Raised when Eufy Clean authentication fails or expires."""


class EufyCleanConnectionError(Exception):
    """Raised when Eufy Clean API cannot be reached."""


def _check_auth_response(status: int, result: Any) -> None:
    """Raise EufyCleanAuthError if HTTP status or payload indicates auth failure."""
    if status in (401, 403):
        raise EufyCleanAuthError(f"Authentication failed (HTTP {status})")
    if isinstance(result, dict):
        code = result.get("code", result.get("res_code"))
        if code in _AUTH_ERROR_CODES:
            raise EufyCleanAuthError(
                f"Authentication failed (code {code}): {result.get('msg') or result.get('message', '')}"
            )


class EufyCleanApi:
    """Eufy Clean API client."""

    def __init__(
        self,
        username: str,
        password: str,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        """Initialize the API client."""
        self._username = username
        self._password = password
        self._openudid = secrets.token_hex(16)
        self._session: aiohttp.ClientSession | None = session
        self._owns_session = session is None
        self._access_token: str | None = None
        self._user_info: dict[str, Any] | None = None
        self._mqtt_credentials: dict[str, Any] | None = None
        self._eufy_devices: list[dict[str, Any]] = []

    async def _get_session(self) -> aiohttp.ClientSession:
        """Get or create aiohttp session."""
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=REQUEST_TIMEOUT)
            self._owns_session = True
        return self._session

    async def close(self) -> None:
        """Close the API session if owned by this client."""
        if self._owns_session and self._session and not self._session.closed:
            await self._session.close()

    async def login(self) -> dict[str, Any]:
        """Login to Eufy API and get credentials."""
        session = await self._get_session()

        # Login to Eufy
        headers = {
            "category": "Home",
            "Accept": "*/*",
            "openudid": self._openudid,
            "Accept-Language": "en-US;q=1",
            "Content-Type": "application/json",
            "clientType": "2",
            "language": "en",
            "User-Agent": "EufyHome-Android-3.1.3-753",
            "timezone": "Europe/Berlin",
            "country": "US",
            "Connection": "keep-alive",
        }

        data = {
            "email": self._username,
            "password": self._password,
            "client_id": "eufyhome-app",
            "client_secret": "GQCpr9dSp3uQpsOMgJ4xQ",
        }

        try:
            async with session.post(
                "https://home-api.eufylife.com/v1/user/email/login",
                headers=headers,
                json=data,
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                if resp.status in (401, 403):
                    text = await resp.text()
                    _LOGGER.error(
                        "Login rejected with status %s: %s", resp.status, text
                    )
                    raise EufyCleanAuthError(
                        f"Login rejected with status {resp.status}"
                    )
                if resp.status != 200:
                    text = await resp.text()
                    _LOGGER.error("Login failed with status %s: %s", resp.status, text)
                    raise EufyCleanConnectionError(
                        f"Login failed with status {resp.status}: {text}"
                    )
                result = await resp.json(content_type=None)
                if isinstance(result, dict) and result.get("access_token"):
                    self._access_token = result["access_token"]
                    _LOGGER.info("Eufy login successful")
                else:
                    _LOGGER.error("Login failed: %s", result)
                    raise EufyCleanAuthError(f"Login failed: {result}")
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.error("Login failed: %s", err)
            raise EufyCleanConnectionError(f"Login failed: {err}") from err

        # Get user info
        await self._get_user_info()

        # Get MQTT credentials
        await self._get_mqtt_credentials()

        return {
            "access_token": self._access_token,
            "user_info": self._user_info,
            "mqtt_credentials": self._mqtt_credentials,
        }

    async def _get_user_info(self) -> None:
        """Get user center info."""
        session = await self._get_session()

        headers = {
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            "user-agent": "EufyHome-Android-3.1.3-753",
            "timezone": "Europe/Berlin",
            "category": "Home",
            "token": self._access_token,
            "openudid": self._openudid,
            "clienttype": "2",
            "language": "en",
            "country": "US",
        }

        try:
            async with session.get(
                "https://api.eufylife.com/v1/user/user_center_info",
                headers=headers,
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                _check_auth_response(resp.status, None)
                result = await resp.json(content_type=None)
                _check_auth_response(resp.status, result)
                self._user_info = result
                if result.get("user_center_id"):
                    self._user_info["gtoken"] = hashlib.md5(
                        result["user_center_id"].encode()
                    ).hexdigest()
                _LOGGER.debug("Got user info")
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.error("Failed to get user info: %s", err)
            raise EufyCleanConnectionError(f"Failed to get user info: {err}") from err

    async def _get_mqtt_credentials(self) -> None:
        """Get MQTT credentials."""
        session = await self._get_session()

        headers = {
            "content-type": "application/json",
            "user-agent": "EufyHome-Android-3.1.3-753",
            "timezone": "Europe/Berlin",
            "openudid": self._openudid,
            "language": "en",
            "country": "US",
            "os-version": "Android",
            "model-type": "PHONE",
            "app-name": "eufy_home",
            "x-auth-token": self._user_info.get("user_center_token", ""),
            "gtoken": self._user_info.get("gtoken", ""),
        }

        try:
            async with session.post(
                "https://aiot-clean-api-pr.eufylife.com/app/devicemanage/get_user_mqtt_info",
                headers=headers,
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                _check_auth_response(resp.status, None)
                result = await resp.json(content_type=None)
                _check_auth_response(resp.status, result)
                self._mqtt_credentials = result.get("data", {})
                _LOGGER.debug("Got MQTT credentials")
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.error("Failed to get MQTT credentials: %s", err)
            raise EufyCleanConnectionError(
                f"Failed to get MQTT credentials: {err}"
            ) from err

    async def get_cloud_devices(self) -> list[dict[str, Any]]:
        """Get devices from Eufy Cloud API."""
        session = await self._get_session()

        headers = {
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            "user-agent": "EufyHome-Android-3.1.3-753",
            "timezone": "Europe/Berlin",
            "category": "Home",
            "token": self._access_token,
            "openudid": self._openudid,
            "clienttype": "2",
            "language": "en",
            "country": "US",
        }

        try:
            async with session.get(
                "https://api.eufylife.com/v1/device/v2",
                headers=headers,
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                _check_auth_response(resp.status, None)
                result = await resp.json(content_type=None)
                _check_auth_response(resp.status, result)
                data = result.get("data", result)
                devices = data.get("devices", [])
                self._eufy_devices = devices
                _LOGGER.info("Found %d devices via Eufy Cloud", len(devices))
                return devices
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.error("Failed to get cloud devices: %s", err)
            return []

    async def get_mqtt_devices(self) -> list[dict[str, Any]]:
        """Get devices that use MQTT (newer models like X10)."""
        session = await self._get_session()

        headers = {
            "user-agent": "EufyHome-Android-3.1.3-753",
            "timezone": "Europe/Berlin",
            "openudid": self._openudid,
            "language": "en",
            "country": "US",
            "os-version": "Android",
            "model-type": "PHONE",
            "app-name": "eufy_home",
            "x-auth-token": self._user_info.get("user_center_token", ""),
            "gtoken": self._user_info.get("gtoken", ""),
            "content-type": "application/json; charset=UTF-8",
        }

        try:
            async with session.post(
                "https://aiot-clean-api-pr.eufylife.com/app/devicerelation/get_device_list",
                headers=headers,
                json={"attribute": 3},
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                _check_auth_response(resp.status, None)
                result = await resp.json(content_type=None)
                _check_auth_response(resp.status, result)
                data = result.get("data", result)

                devices = []
                if data.get("devices"):
                    for device_obj in data["devices"]:
                        devices.append(device_obj.get("device", device_obj))

                _LOGGER.info("Found %d devices via MQTT API", len(devices))
                return devices
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.error("Failed to get MQTT devices: %s", err)
            return []

    async def get_all_devices(self) -> list[dict[str, Any]]:
        """Get all devices (cloud + MQTT)."""
        await self.get_cloud_devices()

        # Get MQTT devices
        mqtt_devices = await self.get_mqtt_devices()

        all_devices = []

        # Process MQTT devices
        for device in mqtt_devices:
            device_id = device.get("device_sn", device.get("id", ""))
            if not device_id:
                continue

            dps = device.get("dps", {})
            api_type = self._check_api_type(dps)

            device_info = self._find_device_model(device_id)
            if device_info.get("invalid"):
                continue

            supports_clean_type = self._device_supports_clean_type(
                api_type, device_info.get("device_model", ""), dps
            )
            all_devices.append(
                {
                    "device_id": device_id,
                    "device_model": device_info.get("device_model", ""),
                    "device_name": device_info.get("device_name", f"Eufy {device_id}"),
                    "device_model_name": device_info.get("device_model_name", ""),
                    "api_type": api_type,
                    "mqtt": True,
                    "dps": dps,
                    "supports_clean_type": supports_clean_type,
                }
            )

        return all_devices

    def _device_supports_clean_type(
        self, api_type: str, device_model: str, dps: dict[str, Any]
    ) -> bool:
        """True if device supports clean type (sweep/mop) from DPS or fallback model set."""
        if api_type != "novel":
            return False
        dps_key = NOVEL_DPS_MAP.get("CLEANING_PARAMETERS", "154")
        raw = dps.get(dps_key) if isinstance(dps.get(dps_key), str) else None
        if raw:
            decoded = decode_clean_param(raw)
            if decoded and ("clean_type" in decoded or "mop_level" in decoded):
                return True
        return device_model in EUFY_CLEAN_SUPPORTS_CLEAN_TYPE

    def _check_api_type(self, dps: dict[str, Any]) -> str:
        """Check if device uses novel or legacy API."""
        if any(k in dps for k in NOVEL_DPS_MAP.values()):
            return "novel"
        return "legacy"

    def _find_device_model(self, device_id: str) -> dict[str, Any]:
        """Find device model from eufy devices list."""
        for device in self._eufy_devices:
            if device.get("id") == device_id:
                product = device.get("product", {})
                product_code = product.get("product_code", "")[:5]
                device_model = device.get("device_model", "")[:5]
                model_code = product_code or device_model

                return {
                    "device_id": device_id,
                    "device_model": model_code,
                    "device_name": device.get("alias_name")
                    or device.get("device_name")
                    or device.get("name", ""),
                    "device_model_name": EUFY_CLEAN_DEVICES.get(
                        model_code, product.get("name", "")
                    ),
                    "invalid": False,
                }

        return {
            "device_id": device_id,
            "device_model": "",
            "device_name": "",
            "device_model_name": "",
            "invalid": True,
        }

    async def get_device_properties(self, device_model: str) -> dict[str, Any] | None:
        """Get product data points for a device model."""
        session = await self._get_session()

        headers = {
            "user-agent": "EufyHome-Android-3.1.3-753",
            "openudid": self._openudid,
            "os-version": "Android",
            "model-type": "PHONE",
            "app-name": "eufy_home",
            "x-auth-token": self._user_info.get("user_center_token", ""),
            "gtoken": self._user_info.get("gtoken", ""),
            "content-type": "application/json; charset=UTF-8",
        }

        try:
            async with session.post(
                "https://aiot-clean-api-pr.eufylife.com/app/things/get_product_data_point",
                headers=headers,
                json={"code": device_model},
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                _check_auth_response(resp.status, None)
                result = await resp.json(content_type=None)
                _check_auth_response(resp.status, result)
                if resp.status == 200:
                    _LOGGER.debug("Got device properties for %s", device_model)
                    return result.get("data", result)
                _LOGGER.error(
                    "Failed to get device properties for %s: %s",
                    device_model,
                    result,
                )
                return None
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.error("Failed to get device properties: %s", err)
            return None

    @property
    def mqtt_credentials(self) -> dict[str, Any] | None:
        """Get MQTT credentials."""
        return self._mqtt_credentials

    @property
    def user_info(self) -> dict[str, Any] | None:
        """Get user info."""
        return self._user_info

    @property
    def openudid(self) -> str:
        """Get openudid."""
        return self._openudid
