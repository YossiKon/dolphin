"""Tests for the schedules of the Dolphin integration."""

from __future__ import annotations

from typing import Any

import aiohttp
import pytest
from .helpers import MockConfigEntry

from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from custom_components.dolphin.const import DOMAIN

from .conftest import DEVICE, EMAIL, PASSWORD, SLUG, FakeCloud, advance, setup_entry

MORNING = "switch.boiler_schedule_morning"
EVENING = "switch.boiler_schedule_21_00"
FIXED = "switch.boiler_fixed_temperature_schedule_17_00_21_00"
MODE = "switch.boiler_fixed_temperature_schedules"


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    """Return a config entry with schedules turned on."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        title=EMAIL,
        unique_id=EMAIL,
        data={CONF_EMAIL: EMAIL, CONF_PASSWORD: PASSWORD},
        options={"schedules": True},
    )
    config_entry.add_to_hass(hass)
    return config_entry


async def _call(hass: HomeAssistant, service: str, entity_id: str, **data: Any) -> None:
    domain = "switch" if service in ("turn_on", "turn_off") else DOMAIN
    await hass.services.async_call(
        domain, service, {"entity_id": entity_id, **data}, blocking=True
    )


def _schedule_ids(
    entity_registry: er.EntityRegistry, entry: MockConfigEntry
) -> dict[str, str]:
    return {
        item.entity_id: item.unique_id
        for item in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
        if "schedule" in item.unique_id
    }


async def test_schedules_are_off_by_default(
    hass: HomeAssistant, cloud: FakeCloud
) -> None:
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id=EMAIL,
        data={CONF_EMAIL: EMAIL, CONF_PASSWORD: PASSWORD},
    )
    config_entry.add_to_hass(hass)
    await setup_entry(hass, config_entry)

    assert hass.states.get(MORNING) is None
    assert hass.states.get(MODE) is None
    assert cloud.native_logins == 0
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "create_schedule", "climate.boiler", time="06:30", showers=2)
    assert err.value.translation_key == "schedules_disabled"
    with pytest.raises(ServiceValidationError) as err:
        await _call(
            hass,
            "create_fixed_schedule",
            "climate.boiler",
            begin_time="17:00",
            end_time="21:00",
            temperature=45,
        )
    assert err.value.translation_key == "schedules_disabled"
    assert cloud.native_logins == 0


async def test_a_switch_per_schedule(
    hass: HomeAssistant,
    cloud: FakeCloud,
    entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: Any,
) -> None:
    await setup_entry(hass, entry)
    assert _schedule_ids(entity_registry, entry) == {
        MORNING: f"{SLUG}_schedule_11",
        EVENING: f"{SLUG}_schedule_12",
        FIXED: f"{SLUG}_fixed_schedule_31",
        MODE: f"{SLUG}_use_fixed_schedules",
    }

    state = hass.states.get(MORNING)
    assert state.state == "on"
    assert state.name == "Boiler Schedule Morning"
    assert state.attributes["time"] == "06:30"
    assert state.attributes["days"] == ["sun", "tue", "thu"]
    assert state.attributes["once"] is False
    assert state.attributes["showers"] == 2
    assert state.attributes["temperature"] is None

    state = hass.states.get(EVENING)
    assert state.state == "off"
    assert state.name == "Boiler Schedule 21:00"
    assert state.attributes["days"] == []
    assert state.attributes["once"] is True
    assert state.attributes["showers"] is None
    assert state.attributes["temperature"] == 55

    state = hass.states.get(FIXED)
    assert state.state == "on"
    assert state.attributes["begin_time"] == "17:00"
    assert state.attributes["end_time"] == "21:00"
    assert state.attributes["days"] == ["fri"]
    assert state.attributes["temperature"] == 45
    assert state.attributes["trigger_threshold"] == 5
    assert state.attributes["preheat"] is True

    assert hass.states.get(MODE).state == "off"
    assert entity_registry.async_get(MODE).entity_category == "config"

    # One login, and the schedules are read every five minutes, not every poll.
    reads = [call for call in cloud.calls if call[0] == "getTimers"]
    assert cloud.native_logins == 1
    assert len(reads) == 1
    for _ in range(4):
        await advance(hass, freezer, 30)
    assert len([call for call in cloud.calls if call[0] == "getTimers"]) == 1
    await advance(hass, freezer, 300)
    assert len([call for call in cloud.calls if call[0] == "getTimers"]) == 2
    assert cloud.native_logins == 1
    # Nothing was removed by the clean-up of deleted schedules.
    assert len(_schedule_ids(entity_registry, entry)) == 4


async def test_enable_and_disable(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    await setup_entry(hass, entry)

    await _call(hass, "turn_off", MORNING)
    assert cloud.commands()[-1][0] == "disableTimer"
    assert cloud.commands()[-1][1]["ID"] == "11"
    assert hass.states.get(MORNING).state == "off"
    await _call(hass, "turn_on", MORNING)
    assert cloud.commands()[-1][0] == "enableTimer"
    assert hass.states.get(MORNING).state == "on"

    await _call(hass, "turn_off", FIXED)
    assert cloud.commands()[-1][0] == "disableFixedTemperatureTimer"
    assert hass.states.get(FIXED).state == "off"
    await _call(hass, "turn_on", FIXED)
    name, fields = cloud.commands()[-1]
    assert name == "enableFixedTemperatureTimer"
    assert fields["ID"] == "31"
    assert fields["appVersion"] == "3.6"
    assert hass.states.get(FIXED).state == "on"

    await _call(hass, "turn_on", MODE)
    name, fields = cloud.commands()[-1]
    assert name == "enableFixedTemperature"
    assert fields["deviceName"] == DEVICE
    assert hass.states.get(MODE).state == "on"
    await _call(hass, "turn_off", MODE)
    assert cloud.commands()[-1][0] == "disableFixedTemperature"
    assert hass.states.get(MODE).state == "off"

    # The boiler itself was never touched.
    assert not any("Manually" in name for name, _ in cloud.commands())


async def test_create_schedule(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    await setup_entry(hass, entry)

    await _call(
        hass,
        "create_schedule",
        "climate.boiler",
        time="07:15:00",
        days=["thu", "sun"],
        showers=3,
        label="Kids",
    )
    name, fields = cloud.commands()[-1]
    assert name == "setTimer"
    assert {key: fields[key] for key in fields if key != "accessToken"} == {
        "deviceName": DEVICE,
        "email": EMAIL,
        "day": "Sun,Thu",
        "isOnce": "0",
        "quantity": "3",
        "time": "07:15:00",
        "label": "Kids",
    }
    state = hass.states.get("switch.boiler_schedule_kids")
    assert state.state == "on"
    assert state.attributes["showers"] == 3

    # Without days the schedule runs one time; a temperature instead of showers.
    await _call(hass, "create_schedule", "climate.boiler", time="23:05", temperature=60)
    name, fields = cloud.commands()[-1]
    assert name == "setTimer"
    assert fields["day"] == ""
    assert fields["isOnce"] == "1"
    assert fields["quantity"] == "60"
    assert fields["time"] == "23:05:00"
    assert "label" not in fields
    state = hass.states.get("switch.boiler_schedule_23_05")
    assert state.attributes["once"] is True
    assert state.attributes["temperature"] == 60


@pytest.mark.parametrize(
    ("data", "key"),
    [
        ({"time": "07:00"}, "schedule_target_required"),
        ({"time": "07:00", "showers": 2, "temperature": 50}, "schedule_two_targets"),
    ],
)
async def test_create_schedule_needs_one_target(
    hass: HomeAssistant,
    cloud: FakeCloud,
    entry: MockConfigEntry,
    data: dict[str, Any],
    key: str,
) -> None:
    await setup_entry(hass, entry)
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "create_schedule", "climate.boiler", **data)
    assert err.value.translation_key == key
    assert cloud.commands() == []


@pytest.mark.parametrize(
    "data",
    [
        {"time": "25:00", "showers": 2},
        {"time": "07:00", "showers": 7},
        {"time": "07:00", "temperature": 36},
        {"time": "07:00", "temperature": 72},
        {"time": "07:00", "showers": 2, "days": ["someday"]},
        {"time": "07:00", "showers": 2, "label": "x" * 41},
    ],
)
async def test_create_schedule_rejects_bad_values(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry, data: dict[str, Any]
) -> None:
    await setup_entry(hass, entry)
    with pytest.raises(Exception) as err:  # noqa: PT011
        await _call(hass, "create_schedule", "climate.boiler", **data)
    assert "invalid" in type(err.value).__name__.lower()
    assert cloud.commands() == []


async def test_update_schedule_keeps_what_is_left_out(
    hass: HomeAssistant,
    cloud: FakeCloud,
    entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    await setup_entry(hass, entry)

    await _call(hass, "update_schedule", MORNING, time="06:45")
    name, fields = cloud.commands()[-1]
    assert name == "editTimer"
    assert fields["ID"] == "11"
    assert fields["time"] == "06:45:00"
    assert fields["day"] == "Sun,Tue,Thu"
    assert fields["isOnce"] == "0"
    assert fields["quantity"] == "2"
    assert fields["label"] == "Morning"
    assert hass.states.get(MORNING).attributes["time"] == "06:45"

    # The cloud gave the schedule a new ID; the switch moved along with it.
    assert hass.states.get(MORNING).attributes["schedule_id"] == "101"
    assert hass.states.get(MORNING).state == "on"

    # Showers can become a temperature, days can be emptied.
    await _call(hass, "update_schedule", MORNING, temperature=48, days=[])
    fields = cloud.commands()[-1][1]
    assert fields["ID"] == "101"
    assert fields["quantity"] == "48"
    assert fields["day"] == ""
    assert fields["isOnce"] == "1"
    state = hass.states.get(MORNING)
    assert state.attributes["temperature"] == 48
    assert state.attributes["showers"] is None
    assert state.attributes["once"] is True

    # A new label renames the switch; its entity ID stays, so automations
    # and dashboards that use it keep working.
    await _call(hass, "update_schedule", MORNING, label="Early")
    assert hass.states.get(MORNING).name == "Boiler Schedule Early"
    assert entity_registry.async_get(MORNING).unique_id == f"{SLUG}_schedule_103"
    assert set(_schedule_ids(entity_registry, entry)) == {MORNING, EVENING, FIXED, MODE}
    assert hass.states.get(EVENING).state == "off"


async def test_update_keeps_a_disabled_schedule_disabled(
    hass: HomeAssistant,
    cloud: FakeCloud,
    entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: Any,
) -> None:
    """The cloud enables every schedule it replaces."""
    await setup_entry(hass, entry)
    assert hass.states.get(EVENING).state == "off"

    await _call(hass, "update_schedule", EVENING, time="22:00")
    names = [name for name, _ in cloud.commands()]
    assert names == ["editTimer", "disableTimer"]
    assert cloud.commands()[-1][1]["ID"] == "101"
    state = hass.states.get(EVENING)
    assert state.state == "off"
    assert state.attributes["time"] == "22:00"
    assert state.attributes["schedule_id"] == "101"
    assert cloud.timers[1]["isActive"] == "0"

    # An enabled schedule needs no second command.
    await _call(hass, "update_schedule", MORNING, time="06:45")
    assert [name for name, _ in cloud.commands()][2:] == ["editTimer"]
    assert hass.states.get(MORNING).state == "on"

    # The same for fixed temperature schedules.
    await _call(hass, "turn_off", FIXED)
    await _call(hass, "update_fixed_schedule", FIXED, temperature=44)
    assert [name for name, _ in cloud.commands()][-2:] == [
        "editFixedTemperatureTimer",
        "disableFixedTemperatureTimer",
    ]
    assert hass.states.get(FIXED).state == "off"
    assert hass.states.get(FIXED).attributes["temperature"] == 44

    # Nothing is duplicated or lost by the regular reads that follow.
    await advance(hass, freezer, 300)
    assert set(_schedule_ids(entity_registry, entry)) == {MORNING, EVENING, FIXED, MODE}
    assert hass.states.get(EVENING).state == "off"


async def test_update_when_the_cloud_keeps_the_id(
    hass: HomeAssistant,
    cloud: FakeCloud,
    entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    cloud.edit_replaces = False
    await setup_entry(hass, entry)
    await _call(hass, "update_schedule", EVENING, time="22:00")
    assert [name for name, _ in cloud.commands()] == ["editTimer"]
    state = hass.states.get(EVENING)
    assert (state.state, state.attributes["time"]) == ("off", "22:00")
    assert entity_registry.async_get(EVENING).unique_id == f"{SLUG}_schedule_12"


async def test_update_that_cannot_be_read_back_says_so(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    await setup_entry(hass, entry)
    cloud.failures["getTimers"] = aiohttp.ClientConnectionError()
    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, "update_schedule", EVENING, time="22:00")
    assert err.value.translation_key == "schedule_not_confirmed"
    assert cloud.commands()[-1][0] == "editTimer"


async def test_fixed_schedules(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    await setup_entry(hass, entry)

    await _call(
        hass,
        "create_fixed_schedule",
        "climate.boiler",
        begin_time="06:00",
        end_time="08:30",
        temperature=42,
        days=["mon", "wed"],
        label="Weekdays",
    )
    name, fields = cloud.commands()[-1]
    assert name == "setFixedTemperatureTimer"
    assert {key: fields[key] for key in fields if key != "accessToken"} == {
        "deviceName": DEVICE,
        "email": EMAIL,
        "day": "Mon,Wed",
        "isOnce": "0",
        "label": "Weekdays",
        "appVersion": "3.6",
        "beginTime": "06:00",
        "endTime": "08:30",
        "isTargetOnStart": "1",
        "isTemperatureReduction": "0",
        "maxShowers": "0",
        "temperature": "42",
        "triggerThreshold": "0",
    }
    created = "switch.boiler_fixed_temperature_schedule_weekdays"
    assert hass.states.get(created).attributes["temperature"] == 42

    # Changing a schedule keeps the settings of the paid plan it already has.
    await _call(hass, "update_fixed_schedule", FIXED, temperature=47, preheat=False)
    name, fields = cloud.commands()[-1]
    assert name == "editFixedTemperatureTimer"
    assert fields["ID"] == "31"
    assert fields["temperature"] == "47"
    assert fields["isTargetOnStart"] == "0"
    assert fields["beginTime"] == "17:00"
    assert fields["endTime"] == "21:00"
    assert fields["day"] == "Fri"
    assert fields["triggerThreshold"] == "5"
    assert fields["isTemperatureReduction"] == "1"
    assert fields["maxShowers"] == "3"
    state = hass.states.get(FIXED)
    assert state.attributes["temperature"] == 47
    assert state.attributes["preheat"] is False


async def test_delete_schedule(
    hass: HomeAssistant,
    cloud: FakeCloud,
    entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    await setup_entry(hass, entry)

    await _call(hass, "delete_schedule", EVENING)
    name, fields = cloud.commands()[-1]
    assert (name, fields["ID"]) == ("deleteTimer", "12")
    await hass.async_block_till_done()
    assert hass.states.get(EVENING) is None
    assert entity_registry.async_get(EVENING) is None

    await _call(hass, "delete_schedule", FIXED)
    name, fields = cloud.commands()[-1]
    assert (name, fields["ID"]) == ("deleteFixedTemperatureTimer", "31")
    await hass.async_block_till_done()
    assert entity_registry.async_get(FIXED) is None

    # The rest is still there.
    assert hass.states.get(MORNING).state == "on"
    assert hass.states.get(MODE) is not None


async def test_actions_refuse_other_switches(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    await setup_entry(hass, entry)
    for service, target, key in (
        ("delete_schedule", "switch.boiler_sabbath_mode", "not_a_schedule"),
        ("delete_schedule", MODE, "not_a_schedule"),
        ("update_schedule", FIXED, "not_a_heating_schedule"),
        ("update_fixed_schedule", MORNING, "not_a_fixed_schedule"),
    ):
        with pytest.raises(ServiceValidationError) as err:
            await _call(hass, service, target)
        assert err.value.translation_key == key
    assert cloud.commands() == []
    assert hass.states.get("switch.boiler_sabbath_mode") is not None


async def test_schedules_follow_the_app(
    hass: HomeAssistant,
    cloud: FakeCloud,
    entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: Any,
) -> None:
    await setup_entry(hass, entry)

    # A failed read removes nothing and keeps the last known schedules.
    cloud.timers.clear()
    cloud.failures["getTimers"] = aiohttp.ClientConnectionError()
    await advance(hass, freezer, 300)
    assert hass.states.get(MORNING).state == "on"
    assert entity_registry.async_get(MORNING) is not None

    # An answer that is not a list of schedules removes nothing either.
    cloud.failures["getTimers"] = "null"
    await advance(hass, freezer, 60)
    assert entity_registry.async_get(MORNING) is not None

    # It is retried after a minute. Deleted in the app: the switch goes.
    cloud.failures.clear()
    cloud.timers.append(
        {"ID": "40", "isActive": "1", "time": "05:00:00", "day": "Sat", "quantity": 1}
    )
    await advance(hass, freezer, 30)
    assert entity_registry.async_get(MORNING) is not None
    await advance(hass, freezer, 30)
    assert entity_registry.async_get(MORNING) is None
    assert hass.states.get(MORNING) is None
    assert entity_registry.async_get(EVENING) is None
    # Created in the app: a switch appears.
    assert hass.states.get("switch.boiler_schedule_05_00").attributes["showers"] == 1
    # Fixed temperature schedules were not touched.
    assert hass.states.get(FIXED).state == "on"
    assert hass.states.get(MODE).state == "off"

    # Changed in the app: the switch follows.
    cloud.timers[0].update(isActive="0", time="05:30:00", label="שבת")
    await advance(hass, freezer, 300)
    state = hass.states.get("switch.boiler_schedule_05_00")
    assert state.state == "off"
    assert state.attributes["time"] == "05:30"
    assert state.name == "Boiler Schedule שבת"


async def test_expired_session_signs_in_again(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    await setup_entry(hass, entry)
    assert cloud.native_logins == 1
    cloud.session_token = "session-2"
    await _call(hass, "turn_off", MORNING)
    assert cloud.native_logins == 2
    assert hass.states.get(MORNING).state == "off"


async def test_refused_app_login_only_disables_schedules(
    hass: HomeAssistant,
    cloud: FakeCloud,
    entry: MockConfigEntry,
    freezer: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    cloud.native_login_refused = True
    await setup_entry(hass, entry)

    assert entry.state.value == "loaded"
    assert hass.states.get("climate.boiler").state == "off"
    assert hass.states.get(MORNING) is None
    assert hass.states.get(MODE) is None
    assert "schedules are disabled" in caplog.text
    # Nobody is asked for a new password, and the login is not hammered.
    assert not hass.config_entries.flow.async_progress()
    logins = cloud.native_logins
    await advance(hass, freezer, 600)
    assert cloud.native_logins == logins
    assert hass.states.get("sensor.boiler_water_temperature").state == "38"


async def test_refused_login_later_keeps_the_switches(
    hass: HomeAssistant,
    cloud: FakeCloud,
    entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: Any,
) -> None:
    await setup_entry(hass, entry)
    cloud.session_token = "session-2"
    cloud.native_login_refused = True
    await advance(hass, freezer, 300)

    # Unavailable, but not deleted: the next reload brings them back.
    assert hass.states.get(MORNING).state == "unavailable"
    assert entity_registry.async_get(MORNING) is not None
    assert hass.states.get(MODE).state == "unavailable"
    await _call(hass, "turn_off", MORNING)
    assert cloud.commands() == []
    # The boiler itself keeps working.
    assert hass.states.get("climate.boiler").state == "off"


async def test_failed_command_is_reported(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    await setup_entry(hass, entry)
    for failure in (
        aiohttp.ClientConnectionError(),
        '{"Error": "No such timer"}',
        '{"Success": "nope"}',
        "<html>",
    ):
        cloud.failures["disableTimer"] = failure
        with pytest.raises(HomeAssistantError) as err:
            await _call(hass, "turn_off", MORNING)
        assert err.value.translation_key == "command_failed"
        assert hass.states.get(MORNING).state == "on"
    assert not hass.config_entries.flow.async_progress()


async def test_diagnostics_count_schedules_without_their_labels(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    from custom_components.dolphin.diagnostics import (  # noqa: PLC0415
        async_get_config_entry_diagnostics,
    )

    await setup_entry(hass, entry)
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["schedules_enabled"] is True
    device = diagnostics["devices"][0]
    assert device["schedules"] == 2
    assert device["fixed_schedules"] == 1
    assert device["fixed_schedule_mode"] is False
    assert "Morning" not in str(diagnostics)
    assert "session-1" not in str(diagnostics)
    # Settings: flags and small numbers show, everything else is removed.
    assert device["raw_settings"] == {
        "isFixedTemperatureEnabled": "0",
        "isShabbatEnabled": "0",
        "vacationMode": "OFF",
        "maxTemperature": 71,
        "ownerPhone": "**REDACTED**",
        "installer": "**REDACTED**",
        "wifi": {"ssid": "**REDACTED**", "rssi": -61, "firmware": "**REDACTED**"},
    }


SABBATH = "switch.boiler_sabbath_mode"


async def test_sabbath_mode_comes_from_the_settings_when_the_state_lacks_it(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry, freezer: Any
) -> None:
    """Some controllers never say in their state whether Sabbath mode is on."""
    del cloud.state["Shabbat"]
    cloud.settings["isShabbatEnabled"] = "1"
    await setup_entry(hass, entry)
    # Known right after start, not only after the next poll.
    assert hass.states.get(SABBATH).state == "on"

    # Switched off from Home Assistant: it stays off through the next polls,
    # although the settings are only read again minutes later.
    await _call(hass, "turn_off", SABBATH)
    assert cloud.commands()[-1][0] == "disableShabbat"
    assert hass.states.get(SABBATH).state == "off"
    for _ in range(3):
        await advance(hass, freezer, 30)
        assert hass.states.get(SABBATH).state == "off"

    # Switched on in the Dolphin app: Home Assistant follows within 5 minutes.
    cloud.settings["isShabbatEnabled"] = "1"
    await advance(hass, freezer, 300)
    assert hass.states.get(SABBATH).state == "on"
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            "climate",
            "set_temperature",
            {"entity_id": "climate.boiler", "temperature": 50},
            blocking=True,
        )
    assert err.value.translation_key == "sabbath_mode_active"


async def test_a_state_that_reports_sabbath_mode_wins_over_the_settings(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry, freezer: Any
) -> None:
    cloud.state["Shabbat"] = "ON"
    cloud.settings["isShabbatEnabled"] = "0"
    await setup_entry(hass, entry)
    assert hass.states.get(SABBATH).state == "on"
    cloud.state["Shabbat"] = "OFF"
    cloud.settings["isShabbatEnabled"] = "1"
    await advance(hass, freezer, 300)
    assert hass.states.get(SABBATH).state == "off"
