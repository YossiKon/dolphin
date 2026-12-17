"""Client for the Dolphin Boiler cloud API.

The module has no Home Assistant imports, so it can be tested and reused
on its own.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from datetime import datetime
import json
import logging
import math
import re
from typing import Any

import aiohttp

_LOGGER = logging.getLogger(__name__)

API_HOST = "api.dolphinboiler.com"
BASE_URL = f"https://{API_HOST}/HA/V1"
APP_BASE_URL = f"https://{API_HOST}/V2"
# The Dolphin mobile app's own interface, used for schedules. It was worked
# out by Eliyah Weinberg in https://github.com/eliyahweinberg/Dolphin-Boiler.
NATIVE_BASE_URL = f"https://{API_HOST}/API"
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=15)

_AUTH_ERROR = re.compile(
    r"auth|api.?key|secret.?key|password|credential|permission|login|token", re.I
)
_CLOCK_TIME = re.compile(r"([01]?\d|2[0-3]):[0-5]\d")
# "wifi_timeout" and "cell_timeout" are what the cloud answers when it cannot
# reach a controller over Wi-Fi or over its cellular link.
_OFFLINE_ERROR = re.compile(r"timeout|offline|unreachable|disconnect", re.I)
_FAILED_BODIES = {"failed", "fail", "error", "unauthorized"}


class DolphinError(Exception):
    """Base error for the Dolphin API."""


class DolphinConnectionError(DolphinError):
    """The Dolphin cloud could not be reached."""


class DolphinAuthError(DolphinError):
    """The credentials were rejected."""


class DolphinResponseError(DolphinError):
    """The Dolphin cloud returned an unexpected or error response."""


class DolphinOfflineError(DolphinResponseError):
    """The cloud is up but the controller does not answer it."""


class DolphinEmptyResponseError(DolphinResponseError):
    """The cloud answered with nothing at all."""


@dataclass(frozen=True, slots=True)
class DolphinDevice:
    """A Dolphin controller linked to the account."""

    device_name: str
    nickname: str | None = None


@dataclass(frozen=True, slots=True)
class DolphinState:
    """State of a Dolphin controller."""

    power: bool = False
    temperature: float | None = None
    target_temperature: float | None = None
    current: float | None = None
    sabbath: bool = False
    fixed_temperature: bool = False
    shower_temperatures: dict[int, float] = field(default_factory=dict)
    # Reported for accounts with Dolphin Plus (controllers with an energy meter).
    dolphin_plus: bool | None = None
    power_w: float | None = None
    total_energy_wh: float | None = None
    # Local time ("HH:MM") at which the controller expects to reach the target.
    estimated_target_time: str | None = None

    def showers_available(self) -> int | None:
        """Return how many showers the current water temperature allows."""
        if self.temperature is None or not self.shower_temperatures:
            return None
        return sum(
            1 for temp in self.shower_temperatures.values() if temp <= self.temperature
        )


def _to_float(value: Any) -> float | None:
    """Convert an API value to a float, or None when it is not a number."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def as_number(value: float | None) -> float | int | None:
    """Return whole numbers as int, so 38.0 is shown as 38."""
    if value is not None and float(value).is_integer():
        return int(value)
    return value


def _to_bool(value: Any) -> bool | None:
    """Convert an API ON/OFF value to a bool, or None when unknown."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("on", "1", "true", "yes", "enabled"):
            return True
        if text in ("off", "0", "false", "no", "disabled"):
            return False
    return None


def _parse_shower_temperatures(value: Any) -> dict[int, float] | None:
    """Parse the list of water temperatures needed per number of showers."""
    if not isinstance(value, list):
        return None
    result: dict[int, float] = {}
    for position, item in enumerate(value, start=1):
        if isinstance(item, dict):
            drop = _to_float(item.get("drop"))
            temp = _to_float(item.get("temp"))
        else:
            drop, temp = None, _to_float(item)
        if temp is None or temp <= 0:
            continue
        index = int(drop) if drop is not None and drop >= 1 else position
        result[index] = temp
    return dict(sorted(result.items()))


def parse_state(data: Any, previous: DolphinState | None = None) -> DolphinState:
    """Build a state from a getMainScreenData response.

    The cloud leaves fields out from time to time. Modes, the target and
    the shower temperatures keep their previous value when missing; the
    measured water temperature and heating current never do.
    """
    if not isinstance(data, dict):
        raise DolphinResponseError("Device state is not a JSON object")
    if not any(key in data for key in ("Power", "Temperature", "targetTemperature")):
        raise DolphinResponseError("Device state has none of the expected fields")

    state = previous or DolphinState()
    changes: dict[str, Any] = {}

    if (power := _to_bool(data.get("Power"))) is not None:
        changes["power"] = power
    if (sabbath := _to_bool(data.get("Shabbat"))) is not None:
        changes["sabbath"] = sabbath
    if (fixed := _to_bool(data.get("fixedTemperature"))) is not None:
        changes["fixed_temperature"] = fixed

    # No valid reading means unknown: a stale value would look like a real one.
    temperature = _to_float(data.get("Temperature"))
    changes["temperature"] = (
        temperature if temperature is not None and temperature > 0 else None
    )
    if "targetTemperature" in data:
        target = _to_float(data["targetTemperature"])
        # The cloud reports 0 while the boiler is off; keep the last real target.
        if target is not None and target > 0:
            changes["target_temperature"] = target
    # The cloud leaves the heating current out while the element is idle.
    current = _to_float(data.get("Energy"))
    changes["current"] = max(current, 0.0) if current is not None else 0.0
    if (
        showers := _parse_shower_temperatures(data.get("showerTemperature"))
    ) is not None:
        changes["shower_temperatures"] = showers

    if (plus := _to_bool(data.get("dolphinPlus"))) is not None:
        changes["dolphin_plus"] = plus

    power_w = _to_float(data.get("PowerW"))
    changes["power_w"] = max(power_w, 0.0) if power_w is not None else None

    # A running meter never goes down. Keeping the last reading through a
    # missing or lower value avoids a false "meter was reset" in statistics.
    total = _to_float(data.get("TotalEnergyWh"))
    if total is not None and total > 0 and total >= (state.total_energy_wh or 0):
        changes["total_energy_wh"] = total

    eta = data.get("estimatedTargetTime")
    changes["estimated_target_time"] = (
        eta.strip()
        if isinstance(eta, str) and _CLOCK_TIME.fullmatch(eta.strip())
        else None
    )

    return replace(state, **changes)


async def _http_post(session: aiohttp.ClientSession, url: str, data: Any) -> str:
    """Send a POST request and return the response body."""
    try:
        async with session.post(url, data=data, timeout=REQUEST_TIMEOUT) as response:
            if response.status in (401, 403):
                raise DolphinAuthError(f"HTTP {response.status}")
            if response.status >= 400:
                raise DolphinResponseError(f"HTTP {response.status}")
            return await response.text(encoding="utf-8", errors="replace")
    except TimeoutError as err:
        raise DolphinConnectionError("Timeout talking to the Dolphin cloud") from err
    except aiohttp.ClientError as err:
        raise DolphinConnectionError(
            f"Error talking to the Dolphin cloud: {type(err).__name__}"
        ) from err


class DolphinClient:
    """Talk to the Dolphin cloud."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        email: str,
        password: str,
        api_key: str | None = None,
    ) -> None:
        """Initialize the client."""
        self._session = session
        self._email = email
        self._password = password
        self._api_key = api_key
        self._app_key: str | None = None
        self._login_lock = asyncio.Lock()

    @property
    def email(self) -> str:
        """Return the account e-mail address."""
        return self._email

    async def _post(self, url: str, data: Any) -> str:
        """Send a POST request and return the response body."""
        return await _http_post(self._session, url, data)

    @staticmethod
    def _decode(body: str) -> Any:
        """Decode a response body and raise on an error response."""
        text = body.strip()
        if text.lower() in _FAILED_BODIES:
            raise DolphinAuthError("Request was refused")
        try:
            payload = json.loads(text)
        except ValueError:
            return text
        if isinstance(payload, dict):
            error = payload.get("Error") or payload.get("error")
            if error:
                message = str(error)[:200]
                if _AUTH_ERROR.search(message):
                    raise DolphinAuthError(message)
                if _OFFLINE_ERROR.search(message):
                    raise DolphinOfflineError(message)
                raise DolphinResponseError(message)
        return payload

    async def login(self) -> str:
        """Exchange the e-mail and password for an API key."""
        body = await self._post(
            f"{BASE_URL}/getAPIkey.php",
            {"email": self._email, "password": self._password},
        )
        key = body.strip().strip('"')
        if not key or key.lower() in _FAILED_BODIES or len(key) > 512:
            raise DolphinAuthError("Invalid e-mail or password")
        if key.startswith(("{", "[", "<")):
            # An error object or an HTML page, never an API key.
            self._decode(body)
            raise DolphinResponseError("Unexpected response to the login request")
        self._api_key = key
        return key

    async def _ensure_key(self) -> str:
        """Return the API key, logging in when there is none yet."""
        if self._api_key is None:
            async with self._login_lock:
                if self._api_key is None:
                    await self.login()
        if self._api_key is None:  # pragma: no cover
            raise DolphinAuthError("No API key")
        return self._api_key

    async def _call(self, endpoint: str, fields: dict[str, Any] | None = None) -> Any:
        """Call an endpoint that needs the API key.

        When the key is refused the client logs in again once. If the fresh
        key is refused as well the problem is not the credentials.
        """
        for attempt in (1, 2):
            key = await self._ensure_key()
            body = await self._post(
                f"{BASE_URL}/{endpoint}",
                {**(fields or {}), "email": self._email, "API_Key": key},
            )
            try:
                return self._decode(body)
            except DolphinAuthError as err:
                if attempt == 2:
                    raise DolphinResponseError(
                        f"{endpoint} was refused with a fresh API key"
                    ) from err
                _LOGGER.debug("API key refused by %s, logging in again", endpoint)
                async with self._login_lock:
                    if self._api_key == key:
                        self._api_key = None
                        await self.login()
        raise DolphinResponseError(endpoint)  # pragma: no cover

    async def get_devices(self) -> list[DolphinDevice]:
        """Return the controllers linked to the account."""
        payload = await self._call("getDevices.php")
        if not isinstance(payload, list):
            raise DolphinResponseError("Device list is not a JSON array")
        devices: list[DolphinDevice] = []
        for item in payload:
            if not isinstance(item, dict) or not item.get("deviceName"):
                continue
            nickname = item.get("nickname")
            devices.append(
                DolphinDevice(
                    device_name=str(item["deviceName"]),
                    nickname=str(nickname).strip() or None if nickname else None,
                )
            )
        return devices

    async def get_state_raw(self, device_name: str) -> dict[str, Any]:
        """Return the raw state of a controller."""
        payload = await self._call("getMainScreenData.php", {"deviceName": device_name})
        if payload in (None, "", {}, []):
            raise DolphinEmptyResponseError("Empty device state")
        if not isinstance(payload, dict):
            raise DolphinResponseError("Device state is not a JSON object")
        return payload

    async def has_energy_meter(self, device_name: str) -> bool:
        """Return whether the controller measures the heating current."""
        payload = await self._call("isEnergyMeter.php", {"deviceName": device_name})
        if isinstance(payload, dict):
            payload = payload.get("isEnergyMeter")
        return _to_bool(payload) is True

    async def turn_on(self, device_name: str, temperature: float) -> None:
        """Heat the water to a temperature, then switch off."""
        await self._call(
            "turnOnManually.php",
            {"deviceName": device_name, "temperature": str(round(temperature))},
        )

    async def turn_off(self, device_name: str) -> None:
        """Stop heating."""
        await self._call("turnOffManually.php", {"deviceName": device_name})

    async def set_sabbath(self, device_name: str, enabled: bool) -> None:
        """Switch Sabbath mode on or off."""
        endpoint = "enableShabbat.php" if enabled else "disableShabbat.php"
        await self._call(endpoint, {"deviceName": device_name})

    async def set_fixed_temperature(self, device_name: str, temperature: float) -> None:
        """Keep the water at a fixed temperature."""
        await self._call(
            "setFixedTemperature.php",
            {"deviceName": device_name, "temperature": str(round(temperature))},
        )

    async def turn_off_fixed_temperature(self, device_name: str) -> None:
        """Stop keeping the water at a fixed temperature."""
        await self._call("turnOffFixedTemperature.php", {"deviceName": device_name})

    # --- Mobile app API (V2), used only for the optional showers counter ---

    async def _app_login(self) -> str:
        """Log in to the mobile app API."""
        form = aiohttp.FormData(default_to_multipart=True)
        form.add_field("email", self._email)
        form.add_field("password", self._password)
        payload = self._decode(
            await self._post(f"{APP_BASE_URL}/getSecretKey.php", form)
        )
        token = payload.get("access_token") if isinstance(payload, dict) else None
        if not token or not isinstance(token, str):
            raise DolphinAuthError("The app API returned no access token")
        self._app_key = token
        return token

    async def get_showers_count(
        self, device_name: str, start: datetime, end: datetime
    ) -> int:
        """Return how many showers were taken between two local times."""
        for attempt in (1, 2):
            key = self._app_key or await self._app_login()
            form = aiohttp.FormData(default_to_multipart=True)
            form.add_field("deviceName", device_name)
            form.add_field("startDateTime", start.strftime("%Y-%m-%dT%H:%M:%S.000Z"))
            form.add_field("endDateTime", end.strftime("%Y-%m-%dT%H:%M:%S.000Z"))
            form.add_field("email", self._email)
            form.add_field("secretKey", key)
            try:
                payload = self._decode(
                    await self._post(f"{APP_BASE_URL}/getAmountOfShowers.php", form)
                )
            except DolphinAuthError:
                self._app_key = None
                if attempt == 2:
                    raise
                continue
            count = (
                _to_float(payload.get("totalShowers"))
                if isinstance(payload, dict)
                else None
            )
            if count is None or count < 0:
                raise DolphinResponseError("No shower count in the response")
            return int(count)
        raise DolphinResponseError("getAmountOfShowers.php")  # pragma: no cover


# --- Schedules, through the interface of the Dolphin mobile app -------------

DAYS: tuple[str, ...] = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")

_NATIVE_AUTH_ERROR = re.compile(r"auth|token|session|expired|password|login", re.I)
# The mobile app identifies itself with these values.
_NATIVE_LANGUAGE = "english"
_NATIVE_PLATFORM = "ios"
_NATIVE_APP_VERSION = "3.6"


def _clock(value: Any, *, seconds: bool = False) -> str:
    """Normalize "7:5", "07:05" or "07:05:00" to "07:05" (or "07:05:00")."""
    parts = str(value).strip().split(":")
    if len(parts) not in (2, 3) or not all(p.isascii() and p.isdigit() for p in parts):
        raise ValueError(f"Not a time of day: {value!r}")
    hour, minute = int(parts[0]), int(parts[1])
    second = int(parts[2]) if len(parts) == 3 else 0
    if hour > 23 or minute > 59 or second > 59:
        raise ValueError(f"Not a time of day: {value!r}")
    text = f"{hour:02d}:{minute:02d}"
    return f"{text}:{second:02d}" if seconds else text


def _flag(value: Any) -> bool:
    """Read the "1"/"0" flags of the mobile app interface."""
    return _to_bool(value) is True


def _days(value: Any) -> tuple[str, ...]:
    """Read "Sun,Tue" into days in week order, dropping anything unknown."""
    if not isinstance(value, str):
        return ()
    found = {part.strip().capitalize() for part in value.split(",")}
    return tuple(day for day in DAYS if day in found)


def _text(value: Any) -> str:
    """Return a string or number as stripped text, anything else as ""."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return ""
    return str(value).strip()


@dataclass(frozen=True, slots=True)
class DolphinSchedule:
    """A heating schedule: heat to a target at a time of day."""

    id: str
    active: bool
    time: str
    days: tuple[str, ...]
    # 1 to 6 is a number of showers, 37 and above a temperature.
    quantity: int | None
    label: str = ""

    @property
    def once(self) -> bool:
        """Return whether the schedule runs one time instead of weekly."""
        return not self.days


@dataclass(frozen=True, slots=True)
class DolphinFixedSchedule:
    """A fixed temperature schedule: keep a temperature during a time window."""

    id: str
    active: bool
    begin_time: str
    end_time: str
    days: tuple[str, ...]
    once: bool
    temperature: int | None
    trigger_threshold: int
    preheat: bool
    label: str = ""
    # Settings of the paid Dolphin plan. They cannot be changed from here and
    # are sent back unchanged when a schedule is edited.
    temperature_reduction: bool = False
    max_showers: int = 0


def parse_schedule(data: Any) -> DolphinSchedule | None:
    """Build a schedule from one entry of getTimers."""
    if not isinstance(data, dict) or not (schedule_id := _text(data.get("ID"))):
        return None
    try:
        time = _clock(data.get("time"))
    except ValueError:
        return None
    quantity = _to_float(data.get("quantity"))
    return DolphinSchedule(
        id=schedule_id,
        active=_flag(data.get("isActive")),
        time=time,
        days=_days(data.get("day")),
        quantity=int(quantity) if quantity is not None else None,
        label=_text(data.get("label")),
    )


def parse_fixed_schedule(data: Any) -> DolphinFixedSchedule | None:
    """Build a fixed temperature schedule from one entry of the cloud's list."""
    if not isinstance(data, dict) or not (schedule_id := _text(data.get("ID"))):
        return None
    try:
        begin_time = _clock(data.get("beginTime"))
        end_time = _clock(data.get("endTime"))
    except ValueError:
        return None
    temperature = _to_float(data.get("temperature"))
    threshold = _to_float(data.get("triggerThreshold"))
    return DolphinFixedSchedule(
        id=schedule_id,
        active=_flag(data.get("isActive")),
        begin_time=begin_time,
        end_time=end_time,
        days=_days(data.get("day")),
        once=_flag(data.get("isOnce")),
        temperature=int(temperature) if temperature is not None else None,
        trigger_threshold=int(threshold) if threshold is not None else 0,
        preheat=_flag(data.get("isTargetOnStart")),
        label=_text(data.get("label")),
        temperature_reduction=_flag(data.get("isTemperatureReduction")),
        max_showers=int(_to_float(data.get("maxShowers")) or 0),
    )


def fixed_schedule_mode(settings: dict[str, Any]) -> bool | None:
    """Read from the settings whether fixed temperature schedules run."""
    if "isFixedTemperatureEnabled" not in settings:
        return None
    return _flag(settings["isFixedTemperatureEnabled"])


def sabbath_setting(settings: dict[str, Any]) -> bool | None:
    """Read from the settings whether Sabbath mode is on."""
    if "isShabbatEnabled" not in settings:
        return None
    return _flag(settings["isShabbatEnabled"])


def reports_sabbath(state: Any) -> bool:
    """Return whether a getMainScreenData response says if Sabbath mode is on.

    Not every controller does: some leave the field out in either mode.
    """
    return isinstance(state, dict) and _to_bool(state.get("Shabbat")) is not None


class DolphinAppClient:
    """Manage schedules through the interface of the Dolphin mobile app.

    This interface is not documented and may change without notice, so it
    is only used for schedules, which the Home Assistant interface lacks.
    """

    def __init__(
        self, session: aiohttp.ClientSession, email: str, password: str
    ) -> None:
        """Initialize the client."""
        self._session = session
        self._email = email
        self._password = password
        self._token: str | None = None
        self._login_lock = asyncio.Lock()

    @staticmethod
    def _decode(body: str) -> Any:
        """Decode a response body and raise on an error response."""
        try:
            payload = json.loads(body)
        except ValueError as err:
            raise DolphinResponseError("Response is not JSON") from err
        if isinstance(payload, dict):
            for key, value in payload.items():
                if isinstance(key, str) and key.lower() == "error" and _text(value):
                    message = _text(value)[:200]
                    if _NATIVE_AUTH_ERROR.search(message):
                        raise DolphinAuthError(message)
                    if _OFFLINE_ERROR.search(message):
                        raise DolphinOfflineError(message)
                    raise DolphinResponseError(message)
        return payload

    async def login(self) -> str:
        """Sign in and return the session token."""
        payload = self._decode(
            await _http_post(
                self._session,
                f"{NATIVE_BASE_URL}/login.php",
                {
                    "email": self._email,
                    "password": self._password,
                    "language": _NATIVE_LANGUAGE,
                    "platform": _NATIVE_PLATFORM,
                },
            )
        )
        token = payload.get("sessionToken") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token.strip():
            raise DolphinAuthError("The app interface returned no session token")
        self._token = token.strip()
        return self._token

    async def _call(self, endpoint: str, fields: dict[str, str]) -> Any:
        """Call an endpoint, signing in again once when the session expired."""
        for attempt in (1, 2):
            async with self._login_lock:
                token = self._token or await self.login()
            try:
                return self._decode(
                    await _http_post(
                        self._session,
                        f"{NATIVE_BASE_URL}/{endpoint}",
                        {**fields, "accessToken": token},
                    )
                )
            except DolphinAuthError:
                if attempt == 2:
                    raise
                async with self._login_lock:
                    if self._token == token:
                        self._token = None
        raise DolphinResponseError(endpoint)  # pragma: no cover

    async def _command(self, endpoint: str, fields: dict[str, str]) -> None:
        """Call an endpoint that answers {"Success": "done"}."""
        payload = await self._call(endpoint, fields)
        success = None
        if isinstance(payload, dict):
            success = next(
                (v for k, v in payload.items() if str(k).lower() == "success"), None
            )
        if _text(success).lower() != "done":
            raise DolphinResponseError(f"{endpoint} was not confirmed")

    async def _list(self, endpoint: str, device_name: str) -> list[Any]:
        payload = await self._call(endpoint, {"deviceName": device_name})
        if not isinstance(payload, list):
            raise DolphinResponseError(f"{endpoint} did not return a list")
        return payload

    async def get_schedules(self, device_name: str) -> list[DolphinSchedule]:
        """Return the heating schedules of a controller."""
        items = await self._list("getTimers.php", device_name)
        return [s for s in map(parse_schedule, items) if s is not None]

    async def get_fixed_schedules(self, device_name: str) -> list[DolphinFixedSchedule]:
        """Return the fixed temperature schedules of a controller."""
        items = await self._list("getFixedTemperatureTimers.php", device_name)
        return [s for s in map(parse_fixed_schedule, items) if s is not None]

    async def get_settings(self, device_name: str) -> dict[str, Any]:
        """Return the settings of a controller, as the cloud sends them."""
        payload = await self._call(
            "getSettings.php", {"deviceName": device_name, "email": self._email}
        )
        if not isinstance(payload, dict):
            raise DolphinResponseError("getSettings.php did not return an object")
        return payload

    async def get_fixed_schedule_mode(self, device_name: str) -> bool | None:
        """Return whether the controller runs fixed temperature schedules."""
        return fixed_schedule_mode(await self.get_settings(device_name))

    async def set_fixed_schedule_mode(self, device_name: str, enabled: bool) -> None:
        """Switch between heating schedules and fixed temperature schedules."""
        endpoint = (
            "enableFixedTemperature.php" if enabled else "disableFixedTemperature.php"
        )
        await self._command(endpoint, {"deviceName": device_name})

    async def set_schedule_active(self, schedule_id: str, active: bool) -> None:
        """Enable or disable a heating schedule."""
        endpoint = "enableTimer.php" if active else "disableTimer.php"
        await self._command(endpoint, {"ID": schedule_id})

    async def delete_schedule(self, schedule_id: str) -> None:
        """Delete a heating schedule."""
        await self._command("deleteTimer.php", {"ID": schedule_id})

    def _common(
        self, device_name: str, days: tuple[str, ...] | list[str], label: str
    ) -> dict[str, str]:
        wanted = {str(day).strip().capitalize() for day in days}
        ordered = [day for day in DAYS if day in wanted]
        fields = {
            "deviceName": device_name,
            "email": self._email,
            "day": ",".join(ordered),
            "isOnce": "0" if ordered else "1",
        }
        if label.strip():
            fields["label"] = label.strip()
        return fields

    async def save_schedule(
        self,
        device_name: str,
        *,
        time: str,
        days: tuple[str, ...] | list[str],
        quantity: int,
        label: str = "",
        schedule_id: str | None = None,
    ) -> None:
        """Create a heating schedule, or change the one with schedule_id."""
        fields = {
            **self._common(device_name, days, label),
            "quantity": str(int(quantity)),
            "time": _clock(time, seconds=True),
        }
        if schedule_id is None:
            await self._command("setTimer.php", fields)
        else:
            await self._command("editTimer.php", {**fields, "ID": schedule_id})

    async def set_fixed_schedule_active(self, schedule_id: str, active: bool) -> None:
        """Enable or disable a fixed temperature schedule."""
        if active:
            await self._command(
                "enableFixedTemperatureTimer.php",
                {"ID": schedule_id, "appVersion": _NATIVE_APP_VERSION},
            )
        else:
            await self._command("disableFixedTemperatureTimer.php", {"ID": schedule_id})

    async def delete_fixed_schedule(self, schedule_id: str) -> None:
        """Delete a fixed temperature schedule."""
        await self._command("deleteFixedTemperatureTimer.php", {"ID": schedule_id})

    async def save_fixed_schedule(
        self,
        device_name: str,
        *,
        begin_time: str,
        end_time: str,
        days: tuple[str, ...] | list[str],
        temperature: int,
        trigger_threshold: int = 0,
        preheat: bool = True,
        label: str = "",
        temperature_reduction: bool = False,
        max_showers: int = 0,
        schedule_id: str | None = None,
    ) -> None:
        """Create a fixed temperature schedule, or change the one with schedule_id."""
        fields = {
            **self._common(device_name, days, label),
            "appVersion": _NATIVE_APP_VERSION,
            "beginTime": _clock(begin_time),
            "endTime": _clock(end_time),
            "isTargetOnStart": "1" if preheat else "0",
            "isTemperatureReduction": "1" if temperature_reduction else "0",
            "maxShowers": str(int(max_showers)),
            "temperature": str(int(temperature)),
            "triggerThreshold": str(int(trigger_threshold)),
        }
        if schedule_id is None:
            await self._command("setFixedTemperatureTimer.php", fields)
        else:
            await self._command(
                "editFixedTemperatureTimer.php", {**fields, "ID": schedule_id}
            )
