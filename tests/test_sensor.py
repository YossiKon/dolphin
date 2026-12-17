"""Tests for the Dolphin sensors."""

from __future__ import annotations

from typing import Any

import aiohttp
import pytest
from .helpers import (
    MockConfigEntry,
    async_mock_restore_state_shutdown_restart,
    mock_restore_cache_with_extra_data,
)

from homeassistant.core import HomeAssistant, State

from custom_components.dolphin.const import CONF_SHOWERS_TODAY, CONF_VOLTAGE

from .conftest import FakeCloud, advance, setup_entry


async def test_measurements(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    cloud.state.update(Power="ON", Energy=10.2, Temperature=52, targetTemperature=65)
    await setup_entry(hass, entry)

    temperature = hass.states.get("sensor.boiler_water_temperature")
    assert temperature.state == "52"
    assert temperature.attributes["device_class"] == "temperature"
    assert temperature.attributes["state_class"] == "measurement"

    current = hass.states.get("sensor.boiler_current")
    assert current.state == "10.2"
    assert current.attributes["device_class"] == "current"
    assert current.attributes["state_class"] == "measurement"
    assert current.attributes["unit_of_measurement"] == "A"

    power = hass.states.get("sensor.boiler_power")
    assert power.state == "2346"
    assert power.attributes["device_class"] == "power"
    assert power.attributes["unit_of_measurement"] == "W"

    energy = hass.states.get("sensor.boiler_energy")
    assert energy.attributes["device_class"] == "energy"
    assert energy.attributes["state_class"] == "total_increasing"
    assert energy.attributes["unit_of_measurement"] == "kWh"


async def test_showers_available_follows_the_controllers_table(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry, freezer: Any
) -> None:
    cloud.state.update(Temperature=52)
    await setup_entry(hass, entry)
    state = hass.states.get("sensor.boiler_showers_available")
    assert state.state == "2"
    assert state.attributes["shower_temperatures"] == {
        "1": 41,
        "2": 50,
        "3": 56,
        "4": 65,
    }

    cloud.state["showerTemperature"] = [
        {"drop": 1, "temp": 41},
        {"drop": 2, "temp": 47},
        {"drop": 3, "temp": 52},
    ]
    await advance(hass, freezer, 30)
    assert hass.states.get("sensor.boiler_showers_available").state == "3"

    cloud.state.update(Temperature=30)
    await advance(hass, freezer, 30)
    assert hass.states.get("sensor.boiler_showers_available").state == "0"


async def test_energy_adds_up_and_skips_gaps(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry, freezer: Any
) -> None:
    entry_options = {CONF_VOLTAGE: 240}
    hass.config_entries.async_update_entry(entry, options=entry_options)
    cloud.state.update(Power="ON", Energy=10, targetTemperature=65)
    await setup_entry(hass, entry)
    assert hass.states.get("sensor.boiler_power").state == "2400"
    assert float(hass.states.get("sensor.boiler_energy").state) == 0

    # 2400 W for one hour, polled every 30 seconds.
    for _ in range(120):
        await advance(hass, freezer, 30)
    assert float(hass.states.get("sensor.boiler_energy").state) == pytest.approx(2.4)

    # The element stops: no more energy.
    cloud.state.update(Power="OFF", Energy=0)
    await advance(hass, freezer, 30)
    total = float(hass.states.get("sensor.boiler_energy").state)
    for _ in range(20):
        await advance(hass, freezer, 30)
    assert float(hass.states.get("sensor.boiler_energy").state) == total

    # The cloud is unreachable for an hour while heating: the gap is not guessed.
    cloud.state.update(Power="ON", Energy=10)
    await advance(hass, freezer, 30)
    cloud.failures["*"] = aiohttp.ClientConnectionError()
    for _ in range(120):
        await advance(hass, freezer, 30)
    assert hass.states.get("sensor.boiler_energy").state == "unavailable"
    cloud.failures.clear()
    await advance(hass, freezer, 30)
    await advance(hass, freezer, 30)
    after_outage = float(hass.states.get("sensor.boiler_energy").state)
    # Only the tolerated failed polls (90 s) and the minute after recovery count.
    assert after_outage - total == pytest.approx(2.4 * 150 / 3600, abs=0.03)


async def test_energy_is_restored_after_restart(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry, freezer: Any
) -> None:
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("sensor.boiler_energy", "12.5"),
                {"native_value": 12.5, "native_unit_of_measurement": "kWh"},
            )
        ],
    )
    cloud.state.update(Power="ON", Energy=10)
    await setup_entry(hass, entry)
    assert float(hass.states.get("sensor.boiler_energy").state) == 12.5
    for _ in range(4):
        await advance(hass, freezer, 30)
    assert float(hass.states.get("sensor.boiler_energy").state) == pytest.approx(
        12.5 + 2.3 * 120 / 3600, abs=0.001
    )


async def test_time_to_target_learns_the_heating_rate(
    hass: HomeAssistant,
    cloud: FakeCloud,
    entry: MockConfigEntry,
    freezer: Any,
    hass_storage: dict[str, Any],
) -> None:
    await setup_entry(hass, entry)
    sensor = "sensor.boiler_time_to_target_temperature"
    # Not heating: nothing to estimate.
    assert hass.states.get(sensor).state == "unknown"

    cloud.state.update(Power="ON", Energy=10, Temperature=40, targetTemperature=60)
    await advance(hass, freezer, 30)
    # Heating, but no rate learned yet.
    assert hass.states.get(sensor).state == "unknown"

    # The water gains one degree every four minutes.
    for minute in range(1, 13):
        cloud.state.update(Temperature=40 + minute // 4)
        await advance(hass, freezer, 30)
        await advance(hass, freezer, 30)
    state = hass.states.get(sensor)
    assert state.attributes["heating_rate"] == pytest.approx(0.25, abs=0.03)
    # 17 degrees to go at about a quarter of a degree per minute.
    assert int(state.state) == pytest.approx(68, abs=8)
    assert state.attributes["unit_of_measurement"] == "min"

    cloud.state.update(Temperature=60, Power="OFF", Energy=0)
    await advance(hass, freezer, 30)
    assert hass.states.get(sensor).state == "unknown"

    # The learned rate survives a restart and gives an estimate at once.
    await async_mock_restore_state_shutdown_restart(hass)
    extra = {
        item["state"]["entity_id"]: item["extra_data"]
        for item in hass_storage["core.restore_state"]["data"]
    }
    assert extra[sensor]["heating_rate"] == pytest.approx(0.25, abs=0.03)


async def test_time_to_target_uses_the_restored_rate(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    sensor = "sensor.boiler_time_to_target_temperature"
    mock_restore_cache_with_extra_data(
        hass, [(State(sensor, "unknown"), {"heating_rate": 0.5})]
    )
    cloud.state.update(Power="ON", Energy=10, Temperature=40, targetTemperature=50)
    await setup_entry(hass, entry)
    assert hass.states.get(sensor).state == "20"


async def test_showers_today_is_optional_and_fails_quietly(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry, freezer: Any
) -> None:
    hass.config_entries.async_update_entry(entry, options={CONF_SHOWERS_TODAY: True})
    await setup_entry(hass, entry)
    sensor = "sensor.boiler_showers_today"
    assert hass.states.get(sensor).state == "3"
    call = next(data for name, data in cloud.calls if name == "getAmountOfShowers")
    assert call["startDateTime"].endswith("T00:00:00.000Z")
    assert call["endDateTime"] > call["startDateTime"]

    # Asked every five minutes, not on every poll.
    cloud.showers_today = 4
    await advance(hass, freezer, 30)
    assert hass.states.get(sensor).state == "3"
    for _ in range(10):
        await advance(hass, freezer, 30)
    assert hass.states.get(sensor).state == "4"

    # An error only makes this one sensor unavailable.
    cloud.failures["getAmountOfShowers"] = "<html>oops</html>"
    for _ in range(11):
        await advance(hass, freezer, 30)
    assert hass.states.get(sensor).state == "unavailable"
    assert hass.states.get("sensor.boiler_water_temperature").state == "38"

    # A refused login is never retried in a loop.
    cloud.failures.clear()
    cloud.app_key = "rotated"
    cloud.password = "changed"
    logins = cloud.app_logins
    for _ in range(40):
        await advance(hass, freezer, 30)
    assert cloud.app_logins == logins + 1
    assert hass.states.get(sensor).state == "unavailable"


PLUS = {
    "dolphinPlus": "enabled",
    "Power": "ON",
    "Energy": 10.8,
    "PowerW": 2529,
    "TotalEnergyWh": 563246,
    "Temperature": 53,
    "targetTemperature": 54,
}


async def test_dolphin_plus_power_and_energy_come_from_the_controller(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry, freezer: Any
) -> None:
    """Values as reported by a real controller with Dolphin Plus."""
    cloud.state.update(PLUS)
    await setup_entry(hass, entry)
    # Measured power, not current times an assumed voltage (2484 W).
    assert hass.states.get("sensor.boiler_power").state == "2529"
    assert hass.states.get("sensor.boiler_current").state == "10.8"
    assert hass.states.get("sensor.boiler_energy").state == "563.246"

    # The meter decides, however long the element runs between polls.
    for _ in range(10):
        await advance(hass, freezer, 30)
    assert hass.states.get("sensor.boiler_energy").state == "563.246"
    cloud.state.update(TotalEnergyWh=563277)
    await advance(hass, freezer, 30)
    assert hass.states.get("sensor.boiler_energy").state == "563.277"

    # A missing or lower reading must not look like a meter reset.
    for glitch in (0, None, 1200, "n/a"):
        cloud.state.update(TotalEnergyWh=glitch, PowerW=0, Energy=0, Power="OFF")
        await advance(hass, freezer, 30)
        assert hass.states.get("sensor.boiler_energy").state == "563.277", glitch
    del cloud.state["TotalEnergyWh"]
    await advance(hass, freezer, 30)
    assert hass.states.get("sensor.boiler_energy").state == "563.277"
    assert hass.states.get("sensor.boiler_power").state == "0"


async def test_dolphin_plus_meter_replaces_a_restored_estimate(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("sensor.boiler_energy", "563.1"),
                {"native_value": 563.1, "native_unit_of_measurement": "kWh"},
            )
        ],
    )
    cloud.state.update(PLUS)
    await setup_entry(hass, entry)
    assert hass.states.get("sensor.boiler_energy").state == "563.246"


async def test_plus_sensors_without_the_energy_meter_flag(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    cloud.energy_meter = "0"
    cloud.state.update(PLUS)
    await setup_entry(hass, entry)
    assert hass.states.get("sensor.boiler_power").state == "2529"
    assert hass.states.get("sensor.boiler_energy").state == "563.246"


async def test_time_to_target_uses_the_controllers_finish_time(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry, freezer: Any
) -> None:
    sensor = "sensor.boiler_time_to_target_temperature"
    await hass.config.async_set_time_zone("Asia/Jerusalem")
    freezer.move_to("2026-12-17 20:18:30+00:00")  # 22:18:30 local time
    cloud.state.update(PLUS, estimatedTargetTime="22:28")
    await setup_entry(hass, entry)
    state = hass.states.get(sensor)
    assert state.state == "10"
    assert state.attributes["finish_time"] == "22:28"

    await advance(hass, freezer, 5 * 60)
    assert hass.states.get(sensor).state == "5"
    # The minute has passed but the boiler still heats.
    await advance(hass, freezer, 6 * 60)
    assert hass.states.get(sensor).state == "0"

    # Around midnight the clock time belongs to the next day.
    freezer.move_to("2026-12-17 21:50:00+00:00")  # 23:50 local time
    cloud.state.update(estimatedTargetTime="00:20")
    await advance(hass, freezer, 30)
    assert hass.states.get(sensor).state == "30"

    # Nonsense from the cloud falls back to "unknown" (no learned rate yet).
    cloud.state.update(estimatedTargetTime="soon")
    await advance(hass, freezer, 30)
    assert hass.states.get(sensor).state == "unknown"

    cloud.state.update(Power="OFF", estimatedTargetTime="00:20")
    await advance(hass, freezer, 30)
    state = hass.states.get(sensor)
    assert state.state == "unknown"
    assert state.attributes["finish_time"] is None
