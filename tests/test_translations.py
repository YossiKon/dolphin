"""Tests for the translations of the Dolphin integration."""

from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import FakeCloud, setup_entry
from .helpers import MockConfigEntry

TRANSLATIONS = Path(__file__).parents[1] / "custom_components/dolphin/translations"


def _flatten(data: dict, prefix: str = "") -> dict[str, str]:
    result: dict[str, str] = {}
    for key, value in data.items():
        if isinstance(value, dict):
            result.update(_flatten(value, f"{prefix}{key}."))
        else:
            result[f"{prefix}{key}"] = value
    return result


@pytest.mark.parametrize("language", ["he"])
def test_translation_matches_english(language: str) -> None:
    """Home Assistant falls back to English when placeholders differ."""
    english = _flatten(json.loads((TRANSLATIONS / "en.json").read_text("utf-8")))
    other = _flatten(json.loads((TRANSLATIONS / f"{language}.json").read_text("utf-8")))
    assert other.keys() == english.keys()
    for key, text in english.items():
        assert sorted(re.findall(r"{(\w+)}", other[key])) == sorted(
            re.findall(r"{(\w+)}", text)
        ), key


async def test_hebrew_names_and_english_entity_ids(
    hass: HomeAssistant,
    cloud: FakeCloud,
    entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    hass.config.language = "he"
    await setup_entry(hass, entry)

    names = {
        item.entity_id: hass.states.get(item.entity_id).name
        for item in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    }
    assert names["climate.boiler"] == "Boiler"
    assert names["sensor.boiler_water_temperature"] == "Boiler טמפרטורת המים"
    assert names["sensor.boiler_showers_available"] == "Boiler מקלחות זמינות"
    assert names["switch.boiler_1_shower"] == "Boiler מקלחת אחת"
    assert names["switch.boiler_3_showers"] == "Boiler 3 מקלחות"
    assert names["switch.boiler_sabbath_mode"] == "Boiler מצב שבת"
    # Home Assistant keeps units in English so they stay stable in statistics.
    state = hass.states.get("sensor.boiler_showers_available")
    assert state.attributes["unit_of_measurement"] == "showers"
    assert "placeholder" not in caplog.text.lower()


async def test_hebrew_names_of_the_new_entities(
    hass: HomeAssistant,
    cloud: FakeCloud,
    entity_registry: er.EntityRegistry,
) -> None:
    hass.config.language = "he"
    config_entry = MockConfigEntry(
        domain="dolphin",
        version=2,
        unique_id="user@example.com",
        data={"email": "user@example.com", "password": "correct-password"},
        options={"schedules": True},
    )
    config_entry.add_to_hass(hass)
    await setup_entry(hass, config_entry)

    names = {
        item.entity_id: hass.states.get(item.entity_id).name
        for item in er.async_entries_for_config_entry(
            entity_registry, config_entry.entry_id
        )
    }
    # Entity IDs stay English and readable, names are Hebrew.
    assert names["binary_sensor.boiler_cloud_connection"] == "Boiler חיבור לענן"
    assert names["switch.boiler_schedule_morning"] == "Boiler תזמון Morning"
    assert names["switch.boiler_schedule_21_00"] == "Boiler תזמון 21:00"
    assert (
        names["switch.boiler_fixed_temperature_schedule_17_00_21_00"]
        == "Boiler תזמון טמפרטורה קבועה 17:00-21:00"
    )
    assert (
        names["switch.boiler_fixed_temperature_schedules"]
        == "Boiler תזמוני טמפרטורה קבועה"
    )
