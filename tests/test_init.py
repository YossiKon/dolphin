"""Tests for setting up and migrating the Dolphin integration."""

from __future__ import annotations

import aiohttp
import pytest
from .helpers import MockConfigEntry

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.dolphin.const import DOMAIN

from .conftest import DEVICE, EMAIL, PASSWORD, SLUG, FakeCloud, setup_entry


async def test_setup_creates_generic_entities(
    hass: HomeAssistant,
    cloud: FakeCloud,
    entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    await setup_entry(hass, entry)
    assert entry.state is ConfigEntryState.LOADED

    (device,) = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    assert device.identifiers == {(DOMAIN, DEVICE)}
    assert device.name == "Boiler"
    assert device.manufacturer == "Dolphin"
    assert device.serial_number == DEVICE

    entities = {
        item.entity_id: item.unique_id
        for item in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    }
    assert entities == {
        "binary_sensor.boiler_cloud_connection": f"{SLUG}_cloud_connection",
        "climate.boiler": f"{SLUG}_climate",
        "sensor.boiler_water_temperature": f"{SLUG}_water_temperature",
        "sensor.boiler_showers_available": f"{SLUG}_showers_available",
        "sensor.boiler_time_to_target_temperature": f"{SLUG}_time_to_target",
        "sensor.boiler_current": f"{SLUG}_current",
        "sensor.boiler_power": f"{SLUG}_power",
        "sensor.boiler_energy": f"{SLUG}_energy",
        "switch.boiler_sabbath_mode": f"{SLUG}_sabbath_mode",
        "switch.boiler_fixed_temperature": f"{SLUG}_fixed_temperature",
        "switch.boiler_1_shower": f"{SLUG}_shower_1",
        "switch.boiler_2_showers": f"{SLUG}_shower_2",
        "switch.boiler_3_showers": f"{SLUG}_shower_3",
        "switch.boiler_4_showers": f"{SLUG}_shower_4",
    }
    assert hass.states.get("switch.boiler_2_showers").name == "Boiler 2 showers"
    assert hass.services.has_service(DOMAIN, "heat_for_showers")

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_no_deprecated_home_assistant_api_is_used(
    hass: HomeAssistant,
    cloud: FakeCloud,
    entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Home Assistant logs a warning when an integration uses an API it retires."""
    await setup_entry(hass, entry)
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": "climate.boiler", "temperature": 50},
        blocking=True,
    )
    warnings = [
        record.getMessage()
        for record in caplog.records
        if "dolphin" in record.getMessage().lower()
        and ("deprecat" in record.getMessage().lower() or record.levelname == "ERROR")
    ]
    assert warnings == []


async def test_device_without_nickname_or_meter(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    cloud.devices = [{"deviceName": DEVICE, "nickname": None}]
    cloud.energy_meter = "0"
    await setup_entry(hass, entry)
    assert hass.states.get("climate.dolphin") is not None
    assert hass.states.get("sensor.dolphin_water_temperature").state == "38"
    assert hass.states.get("sensor.dolphin_current") is None
    assert hass.states.get("sensor.dolphin_energy") is None


async def test_wrong_password_starts_reauth(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    cloud.password = "changed-in-the-app"
    await setup_entry(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


async def test_cloud_down_retries_setup(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    cloud.failures["*"] = aiohttp.ClientConnectionError()
    await setup_entry(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_migration_from_version_1(
    hass: HomeAssistant,
    cloud: FakeCloud,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A version 1 install keeps its entity IDs and loses its dead duplicates."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        title="dolphin",
        data={"Username": EMAIL, "Password": PASSWORD},
    )
    entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, DEVICE)},
        name="Electric current",
    )

    def add(domain: str, unique_id: str, object_id: str) -> None:
        entity_registry.async_get_or_create(
            domain,
            DOMAIN,
            unique_id,
            config_entry=entry,
            device_id=device.id,
            suggested_object_id=object_id,
        )

    # Live version 1 entities, renamed by the user.
    add("climate", f"climate.{SLUG}", "hot_water")
    add("sensor", f"dolphin.{SLUG}_electric_current", "my_current")
    add("switch", f"dolphin.{SLUG}_sabbath_mode", "hot_water_sabbath")
    add("switch", f"dolphin.{SLUG}_fixed_temperature", "hot_water_fixed")
    for index in range(1, 7):
        add("switch", f"dolphin.{SLUG}_drop{index}", f"hot_water_{index}")
    # Dead duplicates version 1 left behind after renames.
    add("sensor", "sensor.my_current", "boiler_electric_current")
    add("sensor", "sensor.boiler_electric_current", f"{SLUG}_electric_current")
    add("switch", "switch.hot_water_sabbath", f"{SLUG}_sabbath_mode")
    add("switch", "switch.hot_water_2", f"{SLUG}_drop2")

    await setup_entry(hass, entry)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.version == 2
    assert entry.data == {CONF_EMAIL: EMAIL, CONF_PASSWORD: PASSWORD}
    assert entry.unique_id == EMAIL
    assert entry.title == EMAIL

    entities = {
        item.entity_id: item.unique_id
        for item in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    }
    # Existing entities kept their entity IDs under new, stable unique IDs.
    assert entities["climate.hot_water"] == f"{SLUG}_climate"
    assert entities["sensor.my_current"] == f"{SLUG}_current"
    assert entities["switch.hot_water_sabbath"] == f"{SLUG}_sabbath_mode"
    assert entities["switch.hot_water_fixed"] == f"{SLUG}_fixed_temperature"
    for index in range(1, 7):
        assert entities[f"switch.hot_water_{index}"] == f"{SLUG}_shower_{index}"
    # The dead duplicates are gone.
    for leftover in (
        "sensor.boiler_electric_current",
        f"sensor.{SLUG}_electric_current",
        f"switch.{SLUG}_sabbath_mode",
        f"switch.{SLUG}_drop2",
    ):
        assert leftover not in entities
    # No unique ID still looks like an entity ID.
    assert not [uid for uid in entities.values() if "." in uid]

    # The migrated entities are alive, and levels 5 and 6 (not offered by
    # the controller right now) are unavailable instead of orphaned.
    assert hass.states.get("climate.hot_water").state == "off"
    assert hass.states.get("sensor.my_current").state == "0.0"
    assert hass.states.get("switch.hot_water_2").state == "off"
    assert hass.states.get("switch.hot_water_5").state == "unavailable"
    assert device_registry.async_get(device.id).name == "Boiler"


async def test_migration_fails_without_credentials(
    hass: HomeAssistant, cloud: FakeCloud
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, version=1, data={"Username": EMAIL})
    entry.add_to_hass(hass)
    await setup_entry(hass, entry)
    assert entry.state is ConfigEntryState.MIGRATION_ERROR


async def test_removing_and_adding_again_keeps_customized_entities(
    hass: HomeAssistant,
    cloud: FakeCloud,
    entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Stable unique IDs let Home Assistant restore what the user renamed."""
    await setup_entry(hass, entry)
    entity_registry.async_update_entity(
        "sensor.boiler_current", new_entity_id="sensor.my_amps", name="My amps"
    )
    await hass.async_block_till_done()
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("climate.boiler") is None

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EMAIL: EMAIL, CONF_PASSWORD: PASSWORD}
    )
    await hass.async_block_till_done()
    assert result["type"].value == "create_entry"

    restored = entity_registry.async_get("sensor.my_amps")
    assert restored is not None
    assert restored.unique_id == f"{SLUG}_current"
    assert restored.name == "My amps"
    assert hass.states.get("sensor.my_amps").state == "0.0"
    assert hass.states.get("sensor.boiler_current") is None
