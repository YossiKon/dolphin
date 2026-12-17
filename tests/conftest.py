"""Fixtures for the Dolphin tests: a fake Dolphin cloud behind the HTTP mock."""

from __future__ import annotations

from collections.abc import Generator
from datetime import timedelta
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
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.logins = 0
        self.app_logins = 0
        # endpoint -> exception to raise, or text to answer with
        self.failures: dict[str, Any] = {}

    def commands(self) -> list[tuple[str, dict[str, Any]]]:
        """Return the calls that change something."""
        ignored = ("getAPIkey", "getDevices", "getMainScreenData", "isEnergyMeter")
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
        version, endpoint = re.fullmatch(r"/(HA/V1|V2)/(\w+)\.php", url.path).groups()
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
        assert fields["deviceName"] == DEVICE
        if endpoint == "getMainScreenData":
            return self.state
        if endpoint == "isEnergyMeter":
            return {"isEnergyMeter": self.energy_meter}
        if endpoint == "turnOnManually":
            self.state.update(Power="ON", targetTemperature=int(fields["temperature"]))
        elif endpoint == "turnOffManually":
            self.state.update(Power="OFF")
        elif endpoint == "enableShabbat":
            self.state.update(Shabbat="ON")
        elif endpoint == "disableShabbat":
            self.state.update(Shabbat="OFF")
        elif endpoint == "setFixedTemperature":
            self.state.update(
                fixedTemperature="ON", targetTemperature=int(fields["temperature"])
            )
        elif endpoint == "turnOffFixedTemperature":
            self.state.update(fixedTemperature="OFF")
        else:
            raise AssertionError(f"Unexpected endpoint {endpoint}")
        return {"Status": "OK"}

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
