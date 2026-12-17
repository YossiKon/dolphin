"""The Dolphin Boiler integration."""

from __future__ import annotations

import re
from typing import Any

import voluptuous as vol

from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity import Entity
from homeassistant.helpers import (
    config_validation as cv,
    entity_registry as er,
    service,
)
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import slugify

from .api import DAYS
from .const import (
    ATTR_BEGIN_TIME,
    ATTR_DAYS,
    ATTR_END_TIME,
    ATTR_LABEL,
    ATTR_PREHEAT,
    ATTR_SHOWERS,
    ATTR_TEMPERATURE,
    ATTR_TIME,
    ATTR_TRIGGER_THRESHOLD,
    DOMAIN,
    LEGACY_CONF_PASSWORD,
    LEGACY_CONF_USERNAME,
    LOGGER,
    MAX_LABEL_LENGTH,
    MAX_SCHEDULE_SHOWERS,
    MAX_SHOWERS,
    MAX_TEMP,
    MAX_TRIGGER_THRESHOLD,
    MIN_SCHEDULE_TEMP,
    MIN_TEMP,
    PLATFORMS,
    SERVICE_CREATE_FIXED_SCHEDULE,
    SERVICE_CREATE_SCHEDULE,
    SERVICE_DELETE_SCHEDULE,
    SERVICE_HEAT_FOR_SHOWERS,
    SERVICE_UPDATE_FIXED_SCHEDULE,
    SERVICE_UPDATE_SCHEDULE,
)
from .coordinator import DolphinConfigEntry, DolphinCoordinator
from .schedule import (
    DolphinFixedScheduleSwitch,
    DolphinScheduleSwitch,
    DolphinScheduleSwitchBase,
)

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


def _day(value: Any) -> str:
    """Validate a day of the week, written like "sun" or "Sun"."""
    day = str(value).strip().lower()
    if day.capitalize() not in DAYS:
        raise vol.Invalid(f"Not a day of the week: {value}")
    return day


_DAYS = vol.All(cv.ensure_list, [_day])
_LABEL = vol.All(cv.string, vol.Length(max=MAX_LABEL_LENGTH))
_SCHEDULE_SHOWERS = vol.All(vol.Coerce(int), vol.Range(min=1, max=MAX_SCHEDULE_SHOWERS))
_SCHEDULE_TEMPERATURE = vol.All(
    vol.Coerce(int), vol.Range(min=MIN_SCHEDULE_TEMP, max=MAX_TEMP)
)
_FIXED_TEMPERATURE = vol.All(vol.Coerce(int), vol.Range(min=MIN_TEMP, max=MAX_TEMP))
_TRIGGER_THRESHOLD = vol.All(
    vol.Coerce(int), vol.Range(min=0, max=MAX_TRIGGER_THRESHOLD)
)

_SCHEDULE_FIELDS = (ATTR_TIME, ATTR_DAYS, ATTR_SHOWERS, ATTR_TEMPERATURE, ATTR_LABEL)
_FIXED_SCHEDULE_FIELDS = (
    ATTR_BEGIN_TIME,
    ATTR_END_TIME,
    ATTR_DAYS,
    ATTR_TEMPERATURE,
    ATTR_TRIGGER_THRESHOLD,
    ATTR_PREHEAT,
    ATTR_LABEL,
)


def _not_a_schedule(entity: Entity, key: str) -> ServiceValidationError:
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders={"entity": entity.entity_id},
    )


async def _async_update_schedule(entity: Entity, call: ServiceCall) -> None:
    """Change a heating schedule."""
    if not isinstance(entity, DolphinScheduleSwitch):
        raise _not_a_schedule(entity, "not_a_heating_schedule")
    await entity.async_update_schedule(
        **{key: call.data[key] for key in _SCHEDULE_FIELDS if key in call.data}
    )


async def _async_update_fixed_schedule(entity: Entity, call: ServiceCall) -> None:
    """Change a fixed temperature schedule."""
    if not isinstance(entity, DolphinFixedScheduleSwitch):
        raise _not_a_schedule(entity, "not_a_fixed_schedule")
    await entity.async_update_fixed_schedule(
        **{key: call.data[key] for key in _FIXED_SCHEDULE_FIELDS if key in call.data}
    )


async def _async_delete_schedule(entity: Entity, call: ServiceCall) -> None:
    """Delete a schedule of either kind."""
    if not isinstance(entity, DolphinScheduleSwitchBase):
        raise _not_a_schedule(entity, "not_a_schedule")
    await entity.async_delete_schedule()


def _async_register_schedule_services(hass: HomeAssistant) -> None:
    """Register the services that create, change and delete schedules."""
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_CREATE_SCHEDULE,
        entity_domain=CLIMATE_DOMAIN,
        schema={
            vol.Required(ATTR_TIME): cv.time,
            vol.Optional(ATTR_DAYS): _DAYS,
            vol.Optional(ATTR_SHOWERS): _SCHEDULE_SHOWERS,
            vol.Optional(ATTR_TEMPERATURE): _SCHEDULE_TEMPERATURE,
            vol.Optional(ATTR_LABEL): _LABEL,
        },
        func="async_create_schedule",
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_UPDATE_SCHEDULE,
        entity_domain=SWITCH_DOMAIN,
        schema={
            vol.Optional(ATTR_TIME): cv.time,
            vol.Optional(ATTR_DAYS): _DAYS,
            vol.Optional(ATTR_SHOWERS): _SCHEDULE_SHOWERS,
            vol.Optional(ATTR_TEMPERATURE): _SCHEDULE_TEMPERATURE,
            vol.Optional(ATTR_LABEL): _LABEL,
        },
        func=_async_update_schedule,
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_CREATE_FIXED_SCHEDULE,
        entity_domain=CLIMATE_DOMAIN,
        schema={
            vol.Required(ATTR_BEGIN_TIME): cv.time,
            vol.Required(ATTR_END_TIME): cv.time,
            vol.Required(ATTR_TEMPERATURE): _FIXED_TEMPERATURE,
            vol.Optional(ATTR_DAYS): _DAYS,
            vol.Optional(ATTR_TRIGGER_THRESHOLD): _TRIGGER_THRESHOLD,
            vol.Optional(ATTR_PREHEAT): cv.boolean,
            vol.Optional(ATTR_LABEL): _LABEL,
        },
        func="async_create_fixed_schedule",
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_UPDATE_FIXED_SCHEDULE,
        entity_domain=SWITCH_DOMAIN,
        schema={
            vol.Optional(ATTR_BEGIN_TIME): cv.time,
            vol.Optional(ATTR_END_TIME): cv.time,
            vol.Optional(ATTR_TEMPERATURE): _FIXED_TEMPERATURE,
            vol.Optional(ATTR_DAYS): _DAYS,
            vol.Optional(ATTR_TRIGGER_THRESHOLD): _TRIGGER_THRESHOLD,
            vol.Optional(ATTR_PREHEAT): cv.boolean,
            vol.Optional(ATTR_LABEL): _LABEL,
        },
        func=_async_update_fixed_schedule,
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_DELETE_SCHEDULE,
        entity_domain=SWITCH_DOMAIN,
        schema=None,
        func=_async_delete_schedule,
    )


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Dolphin integration."""
    _async_register_schedule_services(hass)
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
