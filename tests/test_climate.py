"""Tests for the Dolphin climate entity and the heat_for_showers action."""

from __future__ import annotations

import json
from typing import Any

import aiohttp
import pytest
from .helpers import MockConfigEntry

from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.dolphin.const import DOMAIN

from .conftest import DEVICE, FakeCloud, advance, setup_entry

ENTITY = "climate.boiler"


async def _call(hass: HomeAssistant, service: str, **data: Any) -> None:
    await hass.services.async_call(
        "climate", service, {"entity_id": ENTITY, **data}, blocking=True
    )


async def _heat_for(hass: HomeAssistant, showers: int) -> None:
    await hass.services.async_call(
        DOMAIN,
        "heat_for_showers",
        {"entity_id": ENTITY, "showers": showers},
        blocking=True,
    )


async def test_state_when_off(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    await setup_entry(hass, entry)
    state = hass.states.get(ENTITY)
    assert state.state == "off"
    assert state.attributes["current_temperature"] == 38
    assert state.attributes["temperature"] is None
    assert state.attributes["hvac_action"] == "off"
    assert state.attributes["min_temp"] == 20
    assert state.attributes["max_temp"] == 71
    # Target temperature, turn on and turn off.
    assert state.attributes["supported_features"] == 1 | 128 | 256


async def test_heating_state_follows_the_element(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry, freezer: Any
) -> None:
    cloud.state.update(Power="ON", targetTemperature=50, Energy=10.2)
    await setup_entry(hass, entry)
    state = hass.states.get(ENTITY)
    assert state.state == "heat"
    assert state.attributes["temperature"] == 50
    assert state.attributes["hvac_action"] == "heating"

    # Switched on, but the element draws nothing.
    cloud.state.update(Energy=0)
    await advance(hass, freezer, 30)
    assert hass.states.get(ENTITY).attributes["hvac_action"] == "idle"


async def test_set_temperature_heats(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry, freezer: Any
) -> None:
    await setup_entry(hass, entry)
    await _call(hass, "set_temperature", temperature=50)
    assert cloud.commands() == [
        (
            "turnOnManually",
            {
                "deviceName": DEVICE,
                "temperature": "50",
                "email": "user@example.com",
                "API_Key": "key-1",
            },
        )
    ]
    # The new state is shown at once, before the cloud is asked again.
    state = hass.states.get(ENTITY)
    assert state.state == "heat"
    assert state.attributes["temperature"] == 50

    polls = len(cloud.calls)
    await advance(hass, freezer, 6)
    assert len(cloud.calls) == polls + 1
    assert hass.states.get(ENTITY).state == "heat"


async def test_target_is_remembered_after_heating_ends(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry, freezer: Any
) -> None:
    cloud.state.update(Power="ON", targetTemperature=50)
    await setup_entry(hass, entry)
    cloud.state.update(Power="OFF", targetTemperature=0, Temperature=50)
    await advance(hass, freezer, 30)
    state = hass.states.get(ENTITY)
    assert state.state == "off"
    assert state.attributes["temperature"] == 50


async def test_turning_off_a_boiler_that_is_off_sends_nothing(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    """Version 1 switched the boiler ON to the maximum in this case."""
    await setup_entry(hass, entry)
    await _call(hass, "set_hvac_mode", hvac_mode="off")
    await _call(hass, "turn_off")
    await _call(hass, "set_temperature", temperature=30, hvac_mode="off")
    assert cloud.commands() == []
    assert hass.states.get(ENTITY).state == "off"


async def test_turn_on_heats_the_whole_tank_and_turn_off_stops(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    await setup_entry(hass, entry)
    await _call(hass, "turn_on")
    assert [(name, data["temperature"]) for name, data in cloud.commands()] == [
        ("turnOnManually", "71")
    ]
    # Already on: nothing more to send.
    await _call(hass, "set_hvac_mode", hvac_mode="heat")
    assert len(cloud.commands()) == 1

    await _call(hass, "turn_off")
    assert cloud.commands()[-1][0] == "turnOffManually"
    assert hass.states.get(ENTITY).state == "off"


async def test_target_below_water_temperature(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    cloud.state.update(Temperature=55)
    await setup_entry(hass, entry)
    # Off and already hot enough: nothing to do.
    await _call(hass, "set_temperature", temperature=50)
    assert cloud.commands() == []

    # Heating towards 65, then the target is lowered under the water temperature.
    await _call(hass, "set_temperature", temperature=65)
    await _call(hass, "set_temperature", temperature=45)
    assert [name for name, _ in cloud.commands()] == [
        "turnOnManually",
        "turnOffManually",
    ]
    assert hass.states.get(ENTITY).state == "off"


async def test_unknown_water_temperature_does_not_crash(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    """Version 1 raised a TypeError here."""
    cloud.state.update(Temperature=0)
    await setup_entry(hass, entry)
    assert hass.states.get(ENTITY).attributes["current_temperature"] is None
    await _call(hass, "set_temperature", temperature=47)
    assert cloud.commands()[-1][0] == "turnOnManually"


async def test_sabbath_mode_blocks_heating(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    cloud.state.update(Shabbat="ON")
    await setup_entry(hass, entry)
    # The entity stays available so the water temperature is still shown.
    assert hass.states.get(ENTITY).attributes["current_temperature"] == 38
    for service, data in (
        ("set_temperature", {"temperature": 50}),
        ("turn_on", {}),
    ):
        with pytest.raises(ServiceValidationError) as err:
            await _call(hass, service, **data)
        assert err.value.translation_key == "sabbath_mode_active"
    with pytest.raises(ServiceValidationError):
        await _heat_for(hass, 2)
    assert cloud.commands() == []


async def test_fixed_temperature_mode(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    cloud.state.update(fixedTemperature="ON", targetTemperature=45, Temperature=46)
    await setup_entry(hass, entry)
    state = hass.states.get(ENTITY)
    # On duty between heating cycles.
    assert state.state == "heat"
    assert state.attributes["hvac_action"] == "idle"

    # Already on duty: switching on must not change the kept temperature.
    await _call(hass, "turn_on")
    assert cloud.commands() == []

    # A lower temperature only changes what is kept.
    await _call(hass, "set_temperature", temperature=42)
    assert [(n, d["temperature"]) for n, d in cloud.commands()] == [
        ("setFixedTemperature", "42")
    ]
    # A higher one also starts heating.
    await _call(hass, "set_temperature", temperature=60)
    assert [(n, d["temperature"]) for n, d in cloud.commands()[1:]] == [
        ("turnOnManually", "60"),
        ("setFixedTemperature", "60"),
    ]
    with pytest.raises(ServiceValidationError) as err:
        await _heat_for(hass, 2)
    assert err.value.translation_key == "fixed_temperature_active"

    await _call(hass, "turn_off")
    assert [n for n, _ in cloud.commands()[3:]] == [
        "turnOffManually",
        "turnOffFixedTemperature",
    ]
    assert hass.states.get(ENTITY).state == "off"


async def test_heat_for_showers_uses_the_controllers_own_temperatures(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry, freezer: Any
) -> None:
    await setup_entry(hass, entry)
    await _heat_for(hass, 2)
    assert cloud.commands()[-1][1]["temperature"] == "50"

    # The controller changes its table with the season.
    await _call(hass, "turn_off")
    cloud.state["showerTemperature"] = [
        {"drop": 1, "temp": 41},
        {"drop": 2, "temp": 47},
    ]
    await advance(hass, freezer, 30)
    await _heat_for(hass, 2)
    assert cloud.commands()[-1][1]["temperature"] == "47"

    with pytest.raises(ServiceValidationError) as err:
        await _heat_for(hass, 3)
    assert err.value.translation_key == "invalid_shower_count"
    assert err.value.translation_placeholders == {"showers": "3", "maximum": "2"}


async def test_heat_for_showers_skips_hot_water_and_keeps_a_running_boiler(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    cloud.state.update(Temperature=52, Power="ON", targetTemperature=65)
    await setup_entry(hass, entry)
    await _heat_for(hass, 2)
    assert cloud.commands() == []
    assert hass.states.get(ENTITY).state == "heat"


async def test_command_errors_are_reported(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    await setup_entry(hass, entry)
    cloud.failures["turnOnManually"] = aiohttp.ClientConnectionError()
    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, "set_temperature", temperature=50)
    assert err.value.translation_key == "command_failed"
    assert hass.states.get(ENTITY).state == "off"

    cloud.failures["turnOnManually"] = '{"Error": "bad request"}'
    with pytest.raises(HomeAssistantError, match="bad request"):
        await _call(hass, "set_temperature", temperature=50)

    # The cloud is up, the controller behind it is not.
    for error in ("cell_timeout", "wifi_timeout"):
        cloud.failures["turnOnManually"] = json.dumps({"Error": error})
        with pytest.raises(HomeAssistantError) as err:
            await _call(hass, "set_temperature", temperature=50)
        assert err.value.translation_key == "controller_offline"


async def test_refused_api_key_logs_in_again(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    await setup_entry(hass, entry)
    assert cloud.logins == 1
    cloud.api_key = "key-2"
    await _call(hass, "set_temperature", temperature=50)
    assert cloud.logins == 2
    assert cloud.state["Power"] == "ON"


async def test_changed_password_starts_reauth_on_command(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    await setup_entry(hass, entry)
    cloud.api_key = "key-2"
    cloud.password = "changed-in-the-app"
    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, "set_temperature", temperature=50)
    assert err.value.translation_key == "invalid_auth"
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]
