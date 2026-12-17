"""Tests for how the Dolphin integration copes with an unreliable cloud."""

from __future__ import annotations

from typing import Any

import aiohttp
from .helpers import MockConfigEntry

from homeassistant.core import HomeAssistant

from .conftest import FakeCloud, advance, setup_entry

TEMPERATURE = "sensor.boiler_water_temperature"


async def test_short_outage_keeps_data_long_outage_goes_unavailable(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry, freezer: Any
) -> None:
    await setup_entry(hass, entry)
    cloud.failures["getMainScreenData"] = aiohttp.ClientConnectionError()

    # Three failed polls are tolerated.
    for _ in range(3):
        await advance(hass, freezer, 30)
        assert hass.states.get(TEMPERATURE).state == "38"
        assert hass.states.get("climate.boiler").state == "off"

    # Version 1 kept showing the old values forever.
    await advance(hass, freezer, 30)
    assert hass.states.get(TEMPERATURE).state == "unavailable"
    assert hass.states.get("climate.boiler").state == "unavailable"
    assert hass.states.get("switch.boiler_sabbath_mode").state == "unavailable"

    cloud.failures.clear()
    cloud.state.update(Temperature=41)
    await advance(hass, freezer, 30)
    assert hass.states.get(TEMPERATURE).state == "41"


async def test_garbage_responses_are_treated_as_an_outage(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry, freezer: Any
) -> None:
    await setup_entry(hass, entry)
    for body in ("<html>502 Bad Gateway</html>", "[]", "{}", '{"Error": "busy"}'):
        cloud.failures["getMainScreenData"] = body
        for _ in range(4):
            await advance(hass, freezer, 30)
        assert hass.states.get(TEMPERATURE).state == "unavailable", body
        cloud.failures.clear()
        await advance(hass, freezer, 30)
        assert hass.states.get(TEMPERATURE).state == "38", body


async def test_http_errors(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry, freezer: Any
) -> None:
    await setup_entry(hass, entry)
    cloud.failures["getMainScreenData"] = TimeoutError()
    for _ in range(4):
        await advance(hass, freezer, 30)
    assert hass.states.get(TEMPERATURE).state == "unavailable"


async def test_missing_temperature_is_bridged_for_five_minutes(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry, freezer: Any
) -> None:
    await setup_entry(hass, entry)
    cloud.state.update(Temperature=0)

    for _ in range(9):
        await advance(hass, freezer, 30)
    assert hass.states.get(TEMPERATURE).state == "38"

    for _ in range(3):
        await advance(hass, freezer, 30)
    assert hass.states.get(TEMPERATURE).state == "unknown"
    assert hass.states.get("climate.boiler").attributes["current_temperature"] is None
    assert hass.states.get("sensor.boiler_showers_available").state == "unknown"

    cloud.state.update(Temperature=44)
    await advance(hass, freezer, 30)
    assert hass.states.get(TEMPERATURE).state == "44"


async def test_refused_key_during_polling_logs_in_again(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry, freezer: Any
) -> None:
    await setup_entry(hass, entry)
    cloud.api_key = "key-2"
    cloud.state.update(Temperature=45)
    await advance(hass, freezer, 30)
    assert cloud.logins == 2
    assert hass.states.get(TEMPERATURE).state == "45"


async def test_changed_password_during_polling_starts_reauth(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry, freezer: Any
) -> None:
    await setup_entry(hass, entry)
    cloud.api_key = "key-2"
    cloud.password = "changed-in-the-app"
    await advance(hass, freezer, 30)
    assert hass.states.get(TEMPERATURE).state == "unavailable"
    flows = hass.config_entries.flow.async_progress_by_handler("dolphin")
    assert [flow["context"]["source"] for flow in flows] == ["reauth"]
    # No login attempts in a loop after the first refusal.
    logins = cloud.logins
    for _ in range(10):
        await advance(hass, freezer, 30)
    assert cloud.logins == logins
