"""Binary sensor platform for the Dolphin integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import DolphinConfigEntry, DolphinCoordinator
from .entity import DolphinEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DolphinConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Dolphin binary sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        DolphinCloudConnectionSensor(coordinator, device_name)
        for device_name in coordinator.devices
    )


class DolphinCloudConnectionSensor(DolphinEntity, BinarySensorEntity):
    """Whether fresh data arrives from the controller through the cloud.

    The other entities keep their last value through a few failed polls,
    this one reports every failed poll right away.
    """

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "cloud_connection"

    def __init__(self, coordinator: DolphinCoordinator, device_name: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, device_name, "cloud_connection")

    @property
    def available(self) -> bool:
        """Return True: reporting a lost connection is the point of this sensor."""
        return True

    @property
    def is_on(self) -> bool:
        """Return whether the last poll got fresh data."""
        return self.coordinator.connected(self._device_name)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return what is wrong while the connection is down."""
        return {"problem": self.coordinator.problems.get(self._device_name)}
