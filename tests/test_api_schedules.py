"""Tests for reading schedules from the interface of the Dolphin app."""

from __future__ import annotations

from typing import Any

import pytest

from custom_components.dolphin.api import (
    DolphinFixedSchedule,
    DolphinSchedule,
    _clock,
    parse_fixed_schedule,
    parse_schedule,
)


@pytest.mark.parametrize(
    ("value", "short", "long"),
    [
        ("7:5", "07:05", "07:05:00"),
        ("07:05", "07:05", "07:05:00"),
        (" 23:59:30 ", "23:59", "23:59:30"),
        ("00:00:00", "00:00", "00:00:00"),
    ],
)
def test_clock(value: str, short: str, long: str) -> None:
    assert _clock(value) == short
    assert _clock(value, seconds=True) == long


@pytest.mark.parametrize(
    "value", ["", "24:00", "12:60", "12", "ab:cd", "1:2:3:4", None]
)
def test_clock_rejects_what_is_not_a_time(value: Any) -> None:
    with pytest.raises(ValueError, match="Not a time of day"):
        _clock(value)


def test_parse_schedule() -> None:
    assert parse_schedule(
        {
            "ID": 11,
            "isActive": "1",
            "time": "6:30:00",
            "day": " thu, Sun ,TUE,Nonsense",
            "quantity": "2",
            "label": "  Morning ",
        }
    ) == DolphinSchedule(
        id="11",
        active=True,
        time="06:30",
        days=("Sun", "Tue", "Thu"),
        quantity=2,
        label="Morning",
    )
    once = parse_schedule({"ID": "12", "isActive": 0, "time": "21:00", "day": ""})
    assert once == DolphinSchedule(
        id="12", active=False, time="21:00", days=(), quantity=None
    )
    assert once.once is True


@pytest.mark.parametrize(
    "data",
    [
        None,
        "text",
        [],
        {},
        {"time": "06:30"},
        {"ID": "", "time": "06:30"},
        {"ID": True, "time": "06:30"},
        {"ID": "1"},
        {"ID": "1", "time": "soon"},
    ],
)
def test_parse_schedule_skips_what_it_cannot_read(data: Any) -> None:
    assert parse_schedule(data) is None
    assert parse_fixed_schedule(data) is None


def test_parse_fixed_schedule() -> None:
    assert parse_fixed_schedule(
        {
            "ID": "31",
            "isActive": "1",
            "beginTime": "17:00",
            "endTime": "21:00:00",
            "day": "Fri",
            "isOnce": "0",
            "isTargetOnStart": "1",
            "triggerThreshold": "5",
            "temperature": "45",
            "isTemperatureReduction": "1",
            "maxShowers": "3",
            "label": "Weekend",
        }
    ) == DolphinFixedSchedule(
        id="31",
        active=True,
        begin_time="17:00",
        end_time="21:00",
        days=("Fri",),
        once=False,
        temperature=45,
        trigger_threshold=5,
        preheat=True,
        label="Weekend",
        temperature_reduction=True,
        max_showers=3,
    )
    # Everything optional left out.
    assert parse_fixed_schedule(
        {"ID": "32", "beginTime": "1:00", "endTime": "2:00"}
    ) == DolphinFixedSchedule(
        id="32",
        active=False,
        begin_time="01:00",
        end_time="02:00",
        days=(),
        once=False,
        temperature=None,
        trigger_threshold=0,
        preheat=False,
    )
