"""Switch platform for the Dolphin integration."""

from __future__ import annotations

import re
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import slugify

from .api import as_number
from .const import MAX_SHOWERS, MIN_TEMP
from .coordinator import DolphinConfigEntry, DolphinCoordinator
from .entity import DolphinEntity
from .schedule import async_setup_schedule_switches

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DolphinConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Dolphin switches."""
    coordinator = entry.runtime_data
    entities: list[SwitchEntity] = []
    for device_name in coordinator.devices:
        entities.append(DolphinSabbathSwitch(coordinator, device_name))
        entities.append(DolphinFixedTemperatureSwitch(coordinator, device_name))
    async_add_entities(entities)

    # The number of shower levels changes with the season. Keep a switch for
    # every level ever seen and add new levels when they show up.
    registry = er.async_get(hass)
    known: dict[str, set[int]] = {name: set() for name in coordinator.devices}
    for registry_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        for device_name in coordinator.devices:
            pattern = rf"{re.escape(slugify(device_name))}_shower_(\d+)"
            if match := re.fullmatch(pattern, registry_entry.unique_id):
                known[device_name].add(int(match.group(1)))
    created: dict[str, set[int]] = {name: set() for name in coordinator.devices}

    @callback
    def _async_add_shower_switches() -> None:
        new_entities: list[SwitchEntity] = []
        for device_name in coordinator.devices:
            wanted = set(known[device_name])
            if coordinator.data and device_name in coordinator.data:
                wanted |= set(coordinator.data[device_name].shower_temperatures)
            for showers in sorted(wanted - created[device_name]):
                if 1 <= showers <= MAX_SHOWERS:
                    created[device_name].add(showers)
                    new_entities.append(
                        DolphinShowerSwitch(coordinator, device_name, showers)
                    )
        if new_entities:
            async_add_entities(new_entities)

    _async_add_shower_switches()
    entry.async_on_unload(coordinator.async_add_listener(_async_add_shower_switches))

    async_setup_schedule_switches(hass, entry, async_add_entities)


class DolphinSabbathSwitch(DolphinEntity, SwitchEntity):
    """Switch for Sabbath mode."""

    _attr_translation_key = "sabbath_mode"

    def __init__(self, coordinator: DolphinCoordinator, device_name: str) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, device_name, "sabbath_mode")

    @property
    def is_on(self) -> bool:
        """Return whether Sabbath mode is active."""
        return self.device_state.sabbath

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable Sabbath mode."""
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable Sabbath mode."""
        await self._async_set(False)

    async def _async_set(self, enabled: bool) -> None:
        await self._async_send(
            self.coordinator.client.set_sabbath(self._device_name, enabled)
        )
        self.coordinator.async_set_state(self._device_name, sabbath=enabled)
        await self.coordinator.async_request_refresh()


class DolphinFixedTemperatureSwitch(DolphinEntity, SwitchEntity):
    """Switch that keeps the water at the target temperature."""

    _attr_translation_key = "fixed_temperature"

    def __init__(self, coordinator: DolphinCoordinator, device_name: str) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, device_name, "fixed_temperature")

    @property
    def is_on(self) -> bool:
        """Return whether fixed temperature mode is active."""
        return self.device_state.fixed_temperature

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Keep the water at the current target temperature."""
        temperature = self.device_state.target_temperature or MIN_TEMP
        await self._async_send(
            self.coordinator.client.set_fixed_temperature(
                self._device_name, temperature
            )
        )
        self.coordinator.async_set_state(
            self._device_name,
            fixed_temperature=True,
            target_temperature=float(temperature),
        )
        await self.coordinator.async_request_refresh()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Stop keeping the water at a fixed temperature."""
        await self._async_send(
            self.coordinator.client.turn_off_fixed_temperature(self._device_name)
        )
        self.coordinator.async_set_state(self._device_name, fixed_temperature=False)
        await self.coordinator.async_request_refresh()


class DolphinShowerSwitch(DolphinEntity, SwitchEntity):
    """Switch that heats just enough water for a number of showers."""

    def __init__(
        self, coordinator: DolphinCoordinator, device_name: str, showers: int
    ) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, device_name, f"shower_{showers}")
        self._showers = showers
        if showers == 1:
            self._attr_translation_key = "shower"
        else:
            self._attr_translation_key = "showers"
            self._attr_translation_placeholders = {"count": str(showers)}

    @property
    def _temperature(self) -> float | None:
        """Return the water temperature this number of showers needs."""
        return self.device_state.shower_temperatures.get(self._showers)

    @property
    def available(self) -> bool:
        """Return whether the controller offers this number of showers."""
        return super().available and self._temperature is not None

    @property
    def is_on(self) -> bool:
        """Return whether the boiler heats for exactly this number of showers."""
        state = self.device_state
        return (
            state.power
            and not state.fixed_temperature
            and state.target_temperature is not None
            and state.target_temperature == self._temperature
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the water temperature this number of showers needs."""
        return {"temperature": as_number(self._temperature) if self.available else None}

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Heat for this number of showers, unless the water is hot enough."""
        self._raise_if_heating_blocked(for_showers=True)
        state = self.device_state
        temperature = self._temperature
        if temperature is None:
            return
        if state.temperature is not None and state.temperature >= temperature:
            return
        await self._async_send(
            self.coordinator.client.turn_on(self._device_name, temperature)
        )
        self.coordinator.async_set_state(
            self._device_name, power=True, target_temperature=float(temperature)
        )
        await self.coordinator.async_request_refresh()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Stop heating, if the boiler heats for this number of showers."""
        if not self.is_on:
            return
        await self._async_send(self.coordinator.client.turn_off(self._device_name))
        self.coordinator.async_set_state(self._device_name, power=False)
        await self.coordinator.async_request_refresh()
