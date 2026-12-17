"""Tests for the Dolphin switches."""

from __future__ import annotations

from typing import Any

import pytest
from .helpers import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from .conftest import FakeCloud, advance, setup_entry


async def _switch(hass: HomeAssistant, entity_id: str, on: bool) -> None:
    await hass.services.async_call(
        "switch",
        "turn_on" if on else "turn_off",
        {"entity_id": entity_id},
        blocking=True,
    )


async def test_sabbath_switch(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    await setup_entry(hass, entry)
    entity = "switch.boiler_sabbath_mode"
    assert hass.states.get(entity).state == "off"
    await _switch(hass, entity, True)
    assert cloud.commands()[-1][0] == "enableShabbat"
    assert hass.states.get(entity).state == "on"
    await _switch(hass, entity, False)
    assert cloud.commands()[-1][0] == "disableShabbat"
    assert hass.states.get(entity).state == "off"


async def test_fixed_temperature_switch(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    cloud.state.update(targetTemperature=55)
    await setup_entry(hass, entry)
    entity = "switch.boiler_fixed_temperature"
    await _switch(hass, entity, True)
    assert cloud.commands()[-1][0] == "setFixedTemperature"
    assert cloud.commands()[-1][1]["temperature"] == "55"
    assert hass.states.get(entity).state == "on"
    assert hass.states.get("climate.boiler").state == "heat"
    await _switch(hass, entity, False)
    assert cloud.commands()[-1][0] == "turnOffFixedTemperature"
    assert hass.states.get(entity).state == "off"


async def test_shower_switches_reflect_the_real_state(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry, freezer: Any
) -> None:
    await setup_entry(hass, entry)
    two = "switch.boiler_2_showers"
    three = "switch.boiler_3_showers"
    assert hass.states.get(two).attributes["temperature"] == 50

    await _switch(hass, two, True)
    assert cloud.commands()[-1][1]["temperature"] == "50"
    assert hass.states.get(two).state == "on"
    # Version 1 made the other switches unavailable while heating.
    assert hass.states.get(three).state == "off"

    # Switching to another level while heating just raises the target.
    await _switch(hass, three, True)
    assert cloud.commands()[-1][1]["temperature"] == "56"
    assert hass.states.get(two).state == "off"
    assert hass.states.get(three).state == "on"

    # Switching off a level that is not active must not stop the boiler.
    await _switch(hass, two, False)
    assert cloud.state["Power"] == "ON"
    await _switch(hass, three, False)
    assert cloud.state["Power"] == "OFF"
    assert hass.states.get(three).state == "off"

    # The state comes from the cloud, so heating started in the Dolphin app
    # (or before a restart) is shown too.
    cloud.state.update(Power="ON", targetTemperature=50)
    await advance(hass, freezer, 30)
    assert hass.states.get(two).state == "on"


async def test_shower_switch_does_nothing_when_water_is_hot_enough(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    cloud.state.update(Temperature=58)
    await setup_entry(hass, entry)
    await _switch(hass, "switch.boiler_3_showers", True)
    assert cloud.commands() == []
    assert hass.states.get("switch.boiler_3_showers").state == "off"


async def test_shower_switches_respect_the_active_mode(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry, freezer: Any
) -> None:
    cloud.state.update(Shabbat="ON")
    await setup_entry(hass, entry)
    with pytest.raises(ServiceValidationError) as err:
        await _switch(hass, "switch.boiler_1_shower", True)
    assert err.value.translation_key == "sabbath_mode_active"

    cloud.state.update(Shabbat="OFF", fixedTemperature="ON")
    await advance(hass, freezer, 30)
    with pytest.raises(ServiceValidationError) as err:
        await _switch(hass, "switch.boiler_1_shower", True)
    assert err.value.translation_key == "fixed_temperature_active"
    assert cloud.commands() == []


async def test_shower_levels_follow_the_season(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry, freezer: Any
) -> None:
    await setup_entry(hass, entry)
    assert hass.states.get("switch.boiler_5_showers") is None

    # A fifth level appears: its switch is added without a restart.
    cloud.state["showerTemperature"].append({"drop": 5, "temp": 70})
    await advance(hass, freezer, 30)
    assert hass.states.get("switch.boiler_5_showers").state == "off"

    # It disappears again: the switch stays, unavailable.
    cloud.state["showerTemperature"].pop()
    await advance(hass, freezer, 30)
    assert hass.states.get("switch.boiler_5_showers").state == "unavailable"

    # After a reload it is still there instead of becoming an orphan.
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("switch.boiler_5_showers").state == "unavailable"
    assert hass.states.get("switch.boiler_4_showers").state == "off"
