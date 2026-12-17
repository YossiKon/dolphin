"""Fixtures for the Dolphin tests: a fake Dolphin cloud behind the HTTP mock."""

from __future__ import annotations

from collections.abc import Generator
from datetime import timedelta
import json
import re
from typing import Any

import aiohttp
import pytest
from .helpers import (
    MockConfigEntry,
    async_fire_time_changed,
)
from .helpers import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.dolphin.const import DOMAIN

EMAIL = "user@example.com"
PASSWORD = "correct-password"
DEVICE = "AABBCC112233"
SLUG = "aabbcc112233"
DEVICE_2 = "DDEEFF445566"


class FakeCloud:
    """A stand-in for api.dolphinboiler.com."""

    def __init__(self) -> None:
        self.password = PASSWORD
        self.api_key = "key-1"
        self.app_key = "app-key-1"
        self.devices: list[dict[str, Any]] = [
            {"deviceName": DEVICE, "nickname": "Boiler"}
        ]
        self.energy_meter: Any = "1"
        self.state: dict[str, Any] = {
            "Power": "OFF",
            "Energy": 0,
            "Temperature": 38,
            "targetTemperature": 0,
            "showerTemperature": [
                {"drop": 1, "temp": 41},
                {"drop": 2, "temp": 50},
                {"drop": 3, "temp": 56},
                {"drop": 4, "temp": 65},
            ],
            "Shabbat": "OFF",
            "fixedTemperature": "OFF",
        }
        self.showers_today: Any = 3
        # The interface of the mobile app, used for schedules.
        self.session_token = "session-1"
        self.native_logins = 0
        self.native_login_refused = False
        self.timers: list[dict[str, Any]] = [
            {
                "ID": "11",
                "isActive": "1",
                "time": "06:30:00",
                "day": "Sun,Tue,Thu",
                "isOnce": "0",
                "quantity": "2",
                "label": "Morning",
            },
            {
                "ID": "12",
                "isActive": "0",
                "time": "21:00:00",
                "day": "",
                "isOnce": "1",
                "quantity": "55",
                "label": "",
            },
        ]
        self.fixed_timers: list[dict[str, Any]] = [
            {
                "ID": "31",
                "isActive": "1",
                "beginTime": "17:00",
                "endTime": "21:00",
                "day": "Fri",
                "isOnce": "0",
                "isTargetOnStart": "1",
                "triggerThreshold": "5",
                "temperature": "45",
                "isTemperatureReduction": "1",
                "maxShowers": "3",
                "label": "",
            }
        ]
        self.settings: Any = {
            "isFixedTemperatureEnabled": "0",
            "isShabbatEnabled": "0",
            "vacationMode": "OFF",
            "maxTemperature": 71,
            "ownerPhone": "0501234567",
            "installer": "Someone Private",
            "wifi": {"ssid": "HomeNet", "rssi": -61, "firmware": "4.12.7"},
        }
        self._next_id = 100
        # The real cloud replaces an edited schedule: new ID, enabled again.
        self.edit_replaces = True
        # deviceName -> text to answer getMainScreenData with
        self.device_failures: dict[str, str] = {}
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.logins = 0
        self.app_logins = 0
        # endpoint -> exception to raise, or text to answer with
        self.failures: dict[str, Any] = {}

    def commands(self) -> list[tuple[str, dict[str, Any]]]:
        """Return the calls that change something."""
        ignored = (
            "getAPIkey",
            "getDevices",
            "getMainScreenData",
            "isEnergyMeter",
            "login",
            "getTimers",
            "getFixedTemperatureTimers",
            "getSettings",
        )
        return [call for call in self.calls if call[0] not in ignored]

    @staticmethod
    def _fields(data: Any) -> dict[str, Any]:
        if isinstance(data, aiohttp.FormData):
            return {options["name"]: value for options, _headers, value in data._fields}
        return dict(data or {})

    async def handle(
        self, method: str, url: Any, data: Any
    ) -> AiohttpClientMockResponse:
        """Answer a request."""
        fields = self._fields(data)
        version, endpoint = re.fullmatch(
            r"/(HA/V1|V2|API)/(\w+)\.php", url.path
        ).groups()
        self.calls.append((endpoint, fields))

        failure = self.failures.get(endpoint) or self.failures.get("*")
        if isinstance(failure, BaseException):
            raise failure
        if failure is not None:
            return AiohttpClientMockResponse(method, url, text=failure)

        if version == "V2":
            return AiohttpClientMockResponse(
                method, url, json=self._app(endpoint, fields)
            )
        if version == "API":
            return AiohttpClientMockResponse(
                method, url, json=self._native(endpoint, fields)
            )

        if endpoint == "getAPIkey":
            self.logins += 1
            ok = (
                fields.get("email") == EMAIL and fields.get("password") == self.password
            )
            return AiohttpClientMockResponse(
                method, url, text=self.api_key if ok else "failed"
            )
        if fields.get("email") != EMAIL or fields.get("API_Key") != self.api_key:
            return AiohttpClientMockResponse(method, url, text="failed")

        return AiohttpClientMockResponse(method, url, json=self._api(endpoint, fields))

    def _api(self, endpoint: str, fields: dict[str, Any]) -> Any:
        if endpoint == "getDevices":
            return self.devices
        assert fields["deviceName"] in [d["deviceName"] for d in self.devices]
        if endpoint == "getMainScreenData":
            if (failure := self.device_failures.get(fields["deviceName"])) is not None:
                return json.loads(failure)
            return self.state
        if endpoint == "isEnergyMeter":
            return {"isEnergyMeter": self.energy_meter}
        if endpoint == "turnOnManually":
            self.state.update(Power="ON", targetTemperature=int(fields["temperature"]))
        elif endpoint == "turnOffManually":
            self.state.update(Power="OFF")
        elif endpoint in ("enableShabbat", "disableShabbat"):
            enabled = endpoint == "enableShabbat"
            self.settings["isShabbatEnabled"] = "1" if enabled else "0"
            # Not every controller reports Sabbath mode in its state.
            if "Shabbat" in self.state:
                self.state.update(Shabbat="ON" if enabled else "OFF")
        elif endpoint == "setFixedTemperature":
            self.state.update(
                fixedTemperature="ON", targetTemperature=int(fields["temperature"])
            )
        elif endpoint == "turnOffFixedTemperature":
            self.state.update(fixedTemperature="OFF")
        else:
            raise AssertionError(f"Unexpected endpoint {endpoint}")
        return {"Status": "OK"}

    def _native(self, endpoint: str, fields: dict[str, Any]) -> Any:  # noqa: PLR0911
        """Answer a request to the interface of the mobile app."""
        if endpoint == "login":
            self.native_logins += 1
            if self.native_login_refused or fields.get("password") != self.password:
                return {"Error": "Authentication failure"}
            assert fields["email"] == EMAIL
            return {"sessionToken": self.session_token}
        if fields.get("accessToken") != self.session_token:
            return {"Error": "Session expired"}
        if endpoint == "getTimers":
            return self.timers
        if endpoint == "getFixedTemperatureTimers":
            return self.fixed_timers
        if endpoint == "getSettings":
            return self.settings
        if endpoint in ("enableFixedTemperature", "disableFixedTemperature"):
            self.settings = {
                **self.settings,
                "isFixedTemperatureEnabled": "1" if endpoint.startswith("en") else "0",
            }
            return {"Success": "done"}

        fixed = "FixedTemperature" in endpoint
        timers = self.fixed_timers if fixed else self.timers
        action = endpoint.replace("FixedTemperature", "")
        if action == "setTimer":
            self._next_id += 1
            timers.append({**self._timer(fields), "ID": str(self._next_id)})
            return {"Success": "done"}
        timer = next((t for t in timers if t["ID"] == fields.get("ID")), None)
        if timer is None:
            return {"Error": "No such timer"}
        if action in ("enableTimer", "disableTimer"):
            timer["isActive"] = "1" if action == "enableTimer" else "0"
        elif action == "deleteTimer":
            timers.remove(timer)
        elif action == "editTimer":
            if self.edit_replaces:
                self._next_id += 1
                timer.clear()
                timer.update({**self._timer(fields), "ID": str(self._next_id)})
            else:
                timer.update({**self._timer(fields), "isActive": timer["isActive"]})
        else:
            raise AssertionError(f"Unexpected endpoint {endpoint}")
        return {"Success": "done"}

    @staticmethod
    def _timer(fields: dict[str, Any]) -> dict[str, Any]:
        timer = {
            key: value
            for key, value in fields.items()
            if key not in ("accessToken", "deviceName", "email", "appVersion", "ID")
        }
        return {"isActive": "1", "label": "", **timer}

    def _app(self, endpoint: str, fields: dict[str, Any]) -> Any:
        if endpoint == "getSecretKey":
            self.app_logins += 1
            if fields.get("password") != self.password:
                return {"Error": "authentication failed"}
            return {"access_token": self.app_key}
        if fields.get("secretKey") != self.app_key:
            return {"Error": "authentication failed"}
        assert endpoint == "getAmountOfShowers"
        return {"totalShowers": self.showers_today}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Load the custom integration in every test."""


@pytest.fixture
def cloud(aioclient_mock: AiohttpClientMocker) -> FakeCloud:
    """Return a fake Dolphin cloud that answers every request."""
    fake = FakeCloud()
    aioclient_mock.post(
        re.compile(r"https://api\.dolphinboiler\.com/.*"), side_effect=fake.handle
    )
    return fake


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    """Return a config entry in the current format."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        title=EMAIL,
        unique_id=EMAIL,
        data={CONF_EMAIL: EMAIL, CONF_PASSWORD: PASSWORD},
    )
    config_entry.add_to_hass(hass)
    return config_entry


async def setup_entry(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    """Set up the integration."""
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()


async def advance(hass: HomeAssistant, freezer: Any, seconds: float) -> None:
    """Move time forward and let the scheduled work run."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()


@pytest.fixture
def expected_lingering_timers() -> Generator[bool]:
    """Allow the delayed refresh after a command to outlive a test."""
    yield True
