"""Tests for parsing Dolphin cloud responses."""

from __future__ import annotations

import pytest

from custom_components.dolphin.api import (
    DolphinResponseError,
    DolphinState,
    parse_state,
)

FULL = {
    "Power": "ON",
    "Energy": 10.2,
    "Temperature": 47,
    "targetTemperature": 50,
    "showerTemperature": [{"drop": 1, "temp": 41}, {"drop": 2, "temp": 50}],
    "Shabbat": "OFF",
    "fixedTemperature": "OFF",
}


def test_parse_full_response() -> None:
    state = parse_state(FULL)
    assert state == DolphinState(
        power=True,
        temperature=47,
        target_temperature=50,
        current=10.2,
        sabbath=False,
        fixed_temperature=False,
        shower_temperatures={1: 41, 2: 50},
    )
    assert state.showers_available() == 1


def test_parse_strings_and_positional_showers() -> None:
    state = parse_state(
        {"Power": "OFF", "Temperature": "58.5", "showerTemperature": [41, "47", 53]}
    )
    assert state.temperature == 58.5
    assert state.shower_temperatures == {1: 41, 2: 47, 3: 53}
    assert state.showers_available() == 3


def test_missing_fields_keep_modes_but_not_measurements() -> None:
    previous = parse_state(FULL)
    state = parse_state({"Power": "OFF"}, previous)
    assert state.power is False
    assert state.target_temperature == 50
    assert state.shower_temperatures == {1: 41, 2: 50}
    # Measurements are never carried over: stale values look real.
    assert state.temperature is None
    assert state.current == 0


@pytest.mark.parametrize("temperature", [0, -3, "", None, "n/a", True, float("nan")])
def test_invalid_temperature_is_unknown(temperature: object) -> None:
    state = parse_state({"Power": "OFF", "Temperature": temperature})
    assert state.temperature is None
    assert state.showers_available() is None


def test_zero_target_keeps_last_target() -> None:
    previous = parse_state(FULL)
    assert (
        parse_state(
            {**FULL, "Power": "OFF", "targetTemperature": 0}, previous
        ).target_temperature
        == 50
    )


@pytest.mark.parametrize("payload", [None, [], "ok", {}, {"foo": 1}])
def test_unusable_response_raises(payload: object) -> None:
    with pytest.raises(DolphinResponseError):
        parse_state(payload)


def test_dolphin_plus_fields() -> None:
    state = parse_state(
        {
            **FULL,
            "dolphinPlus": "enabled",
            "PowerW": 2529,
            "TotalEnergyWh": 563246,
            "estimatedTargetTime": " 22:28 ",
        }
    )
    assert state.dolphin_plus is True
    assert state.power_w == 2529
    assert state.total_energy_wh == 563246
    assert state.estimated_target_time == "22:28"

    # The meter never goes back; power and finish time are never carried over.
    later = parse_state({**FULL, "TotalEnergyWh": 100}, state)
    assert later.total_energy_wh == 563246
    assert later.power_w is None
    assert later.estimated_target_time is None
    assert later.dolphin_plus is True


def test_without_dolphin_plus() -> None:
    state = parse_state(FULL)
    assert state.dolphin_plus is None
    assert state.power_w is None
    assert state.total_energy_wh is None
    assert state.estimated_target_time is None


@pytest.mark.parametrize("finish", ["24:00", "9:75", "", None, 2228, "22:28:00"])
def test_invalid_finish_time(finish: object) -> None:
    assert (
        parse_state({**FULL, "estimatedTargetTime": finish}).estimated_target_time
        is None
    )
