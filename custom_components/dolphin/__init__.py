"""The Dolphin Boiler integration."""

from __future__ import annotations

import re

import voluptuous as vol

from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import (
    config_validation as cv,
    entity_registry as er,
    service,
)
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import slugify

from .const import (
    ATTR_SHOWERS,
    DOMAIN,
    LEGACY_CONF_PASSWORD,
    LEGACY_CONF_USERNAME,
    LOGGER,
    MAX_SHOWERS,
    PLATFORMS,
    SERVICE_HEAT_FOR_SHOWERS,
)
from .coordinator import DolphinConfigEntry, DolphinCoordinator

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

# Unique IDs written by version 1: "dolphin.<device>_<key>" for switches and
# the sensor, "climate.<device>" for the climate entity.
_LEGACY_UNIQUE_ID = re.compile(
    r"dolphin\.(?P<device>.+)_(?P<key>drop\d+|sabbath_mode|fixed_temperature|electric_current)"
)
_LEGACY_KEYS = {
    "sabbath_mode": "sabbath_mode",
    "fixed_temperature": "fixed_temperature",
    "electric_current": "current",
}


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Dolphin integration."""
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_HEAT_FOR_SHOWERS,
        entity_domain=CLIMATE_DOMAIN,
        schema={
            vol.Required(ATTR_SHOWERS): vol.All(
                vol.Coerce(int), vol.Range(min=1, max=MAX_SHOWERS)
            )
        },
        func="async_heat_for_showers",
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: DolphinConfigEntry) -> bool:
    """Set up Dolphin from a config entry."""
    coordinator = DolphinCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: DolphinConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_migrate_entry(hass: HomeAssistant, entry: DolphinConfigEntry) -> bool:
    """Migrate a config entry created by an older version."""
    if entry.version > 2:
        # Created by a newer version of the integration.
        return False

    if entry.version == 1:
        email = entry.data.get(CONF_EMAIL) or entry.data.get(LEGACY_CONF_USERNAME)
        password = entry.data.get(CONF_PASSWORD) or entry.data.get(LEGACY_CONF_PASSWORD)
        if not email or not password:
            LOGGER.error("Cannot migrate the Dolphin entry: credentials are missing")
            return False

        await _async_migrate_entities(hass, entry)

        unique_id = str(email).strip().lower()
        taken = any(
            other.unique_id == unique_id and other.entry_id != entry.entry_id
            for other in hass.config_entries.async_entries(DOMAIN)
        )
        hass.config_entries.async_update_entry(
            entry,
            data={CONF_EMAIL: str(email).strip(), CONF_PASSWORD: password},
            title=str(email).strip(),
            unique_id=entry.unique_id if taken else unique_id,
            version=2,
        )
        LOGGER.info("Migrated the Dolphin config entry to version 2")

    return True


async def _async_migrate_entities(
    hass: HomeAssistant, entry: DolphinConfigEntry
) -> None:
    """Give version 1 entities stable unique IDs and drop its leftovers.

    Version 1 derived unique IDs from entity IDs, so every rename left a
    dead duplicate behind. Those duplicates have an entity ID as unique ID.
    """
    registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(registry, entry.entry_id)

    for entity in entries:
        domain = entity.entity_id.partition(".")[0]
        if domain != CLIMATE_DOMAIN and re.fullmatch(
            r"(switch|sensor)\..+", entity.unique_id
        ):
            LOGGER.info("Removing leftover Dolphin entity %s", entity.entity_id)
            registry.async_remove(entity.entity_id)

    @callback
    def _new_unique_id(entity: er.RegistryEntry) -> dict[str, str] | None:
        domain = entity.entity_id.partition(".")[0]
        new_unique_id: str | None = None
        if match := _LEGACY_UNIQUE_ID.fullmatch(entity.unique_id):
            key = match.group("key")
            if key.startswith("drop"):
                key = f"shower_{int(key.removeprefix('drop'))}"
            else:
                key = _LEGACY_KEYS[key]
            new_unique_id = f"{slugify(match.group('device'))}_{key}"
        elif domain == CLIMATE_DOMAIN and entity.unique_id.startswith("climate."):
            device = entity.unique_id.removeprefix("climate.")
            new_unique_id = f"{slugify(device)}_climate"
        if new_unique_id is None or new_unique_id == entity.unique_id:
            return None
        if registry.async_get_entity_id(domain, DOMAIN, new_unique_id):
            return None
        return {"new_unique_id": new_unique_id}

    await er.async_migrate_entries(hass, entry.entry_id, _new_unique_id)
