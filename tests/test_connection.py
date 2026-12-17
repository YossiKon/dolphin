"""Tests for the cloud connection sensor, offline controllers and Sabbath mode."""

from __future__ import annotations

import json
from typing import Any

import aiohttp
import pytest
from .helpers import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import DEVICE_2, FakeCloud, advance, setup_entry

CONNECTION = "binary_sensor.boiler_cloud_connection"
TEMPERATURE = "sensor.boiler_water_temperature"
SABBATH = "switch.boiler_sabbath_mode"


async def test_connection_sensor_reports_every_failed_poll(
    hass: HomeAssistant,
    cloud: FakeCloud,
    entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: Any,
) -> None:
    await setup_entry(hass, entry)
    state = hass.states.get(CONNECTION)
    assert state.state == "on"
    assert state.attributes["device_class"] == "connectivity"
    assert state.attributes["problem"] is None
    assert entity_registry.async_get(CONNECTION).entity_category == "diagnostic"

    # The first failed poll: values are kept, the sensor tells right away.
    cloud.failures["getMainScreenData"] = aiohttp.ClientConnectionError()
    await advance(hass, freezer, 30)
    assert hass.states.get(TEMPERATURE).state == "38"
    state = hass.states.get(CONNECTION)
    assert state.state == "off"
    assert state.attributes["problem"] == "cloud_unreachable"

    # A long outage: everything else is unavailable, the sensor still says why.
    for _ in range(4):
        await advance(hass, freezer, 30)
    assert hass.states.get(TEMPERATURE).state == "unavailable"
    state = hass.states.get(CONNECTION)
    assert state.state == "off"
    assert state.attributes["problem"] == "cloud_unreachable"

    cloud.failures.clear()
    await advance(hass, freezer, 30)
    state = hass.states.get(CONNECTION)
    assert state.state == "on"
    assert state.attributes["problem"] is None
    assert hass.states.get(TEMPERATURE).state == "38"


@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        ('{"Error": "cell_timeout"}', "controller_offline"),
        ('{"Error": "wifi_timeout"}', "controller_offline"),
        ('{"Error": "Something else"}', "unexpected_response"),
        ("<html>maintenance</html>", "unexpected_response"),
    ],
)
async def test_the_problem_is_named(
    hass: HomeAssistant,
    cloud: FakeCloud,
    entry: MockConfigEntry,
    freezer: Any,
    answer: str,
    problem: str,
) -> None:
    await setup_entry(hass, entry)
    cloud.failures["getMainScreenData"] = answer
    await advance(hass, freezer, 30)
    assert hass.states.get(CONNECTION).attributes["problem"] == problem


async def test_offline_controller_gets_a_clear_log_message(
    hass: HomeAssistant,
    cloud: FakeCloud,
    entry: MockConfigEntry,
    freezer: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await setup_entry(hass, entry)
    cloud.failures["getMainScreenData"] = '{"Error": "cell_timeout"}'
    for _ in range(4):
        await advance(hass, freezer, 30)
    assert hass.states.get(TEMPERATURE).state == "unavailable"
    assert "does not answer the Dolphin cloud" in caplog.text
    # The login still works, so nobody is asked for a new password.
    assert not hass.config_entries.flow.async_progress()


async def test_offline_controller_at_startup_is_retried(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    cloud.failures["getMainScreenData"] = '{"Error": "cell_timeout"}'
    await setup_entry(hass, entry)
    assert entry.state.value == "setup_retry"


async def test_one_offline_controller_does_not_take_the_other_down(
    hass: HomeAssistant,
    cloud: FakeCloud,
    entry: MockConfigEntry,
    freezer: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    cloud.devices.append({"deviceName": DEVICE_2, "nickname": "Roof"})
    await setup_entry(hass, entry)
    assert hass.states.get("sensor.roof_water_temperature").state == "38"

    cloud.device_failures[DEVICE_2] = '{"Error": "cell_timeout"}'
    for _ in range(4):
        await advance(hass, freezer, 30)
    assert hass.states.get("sensor.roof_water_temperature").state == "unavailable"
    assert hass.states.get("binary_sensor.roof_cloud_connection").state == "off"
    assert hass.states.get(TEMPERATURE).state == "38"
    assert hass.states.get(CONNECTION).state == "on"
    assert f"No data from the Dolphin controller {DEVICE_2}" in caplog.text

    cloud.device_failures.clear()
    await advance(hass, freezer, 30)
    assert hass.states.get("sensor.roof_water_temperature").state == "38"
    assert hass.states.get("binary_sensor.roof_cloud_connection").state == "on"


@pytest.mark.parametrize("answer", [" ", "null", "{}", "[]"])
async def test_sabbath_mode_survives_empty_answers(
    hass: HomeAssistant,
    cloud: FakeCloud,
    entry: MockConfigEntry,
    freezer: Any,
    answer: str,
) -> None:
    """Controllers are reported to answer nothing at all during Sabbath mode."""
    cloud.state.update(Shabbat="ON")
    await setup_entry(hass, entry)
    assert hass.states.get(SABBATH).state == "on"

    cloud.failures["getMainScreenData"] = answer
    for _ in range(6):
        await advance(hass, freezer, 30)
    assert hass.states.get(SABBATH).state == "on"
    assert hass.states.get("climate.boiler").state != "unavailable"
    assert hass.states.get(CONNECTION).state == "on"
    # The last measurement is bridged for five minutes, never kept for a day.
    assert hass.states.get(TEMPERATURE).state == "38"
    await advance(hass, freezer, 300)
    assert hass.states.get(TEMPERATURE).state == "unknown"

    # Sabbath mode can still be switched off, and data comes back.
    cloud.failures.clear()
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": SABBATH}, blocking=True
    )
    assert cloud.commands()[-1][0] == "disableShabbat"
    await advance(hass, freezer, 30)
    assert hass.states.get(SABBATH).state == "off"
    assert hass.states.get(TEMPERATURE).state == "38"


async def test_empty_answers_outside_sabbath_mode_are_an_outage(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry, freezer: Any
) -> None:
    await setup_entry(hass, entry)
    cloud.failures["getMainScreenData"] = "null"
    await advance(hass, freezer, 30)
    assert hass.states.get(CONNECTION).state == "off"
    for _ in range(3):
        await advance(hass, freezer, 30)
    assert hass.states.get(SABBATH).state == "unavailable"


async def test_diagnostics_name_the_problem(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry, freezer: Any
) -> None:
    from custom_components.dolphin.diagnostics import (  # noqa: PLC0415
        async_get_config_entry_diagnostics,
    )

    await setup_entry(hass, entry)
    cloud.failures["getMainScreenData"] = json.dumps({"Error": "cell_timeout"})
    await advance(hass, freezer, 30)
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["devices"][0]["problem"] == "controller_offline"
    assert diagnostics["schedules_enabled"] is False
