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
