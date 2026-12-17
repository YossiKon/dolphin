"""Climate platform for the Dolphin integration."""

from __future__ import annotations

from datetime import time
from typing import Any

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, PRECISION_WHOLE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import DolphinAppClient
from .const import DOMAIN, HEATING_CURRENT_THRESHOLD, MAX_TEMP, MIN_TEMP
from .coordinator import DolphinConfigEntry, DolphinCoordinator
from .entity import DolphinEntity
from .schedule import schedule_quantity

PARALLEL_UPDATES = 1

# Home Assistant 2026.11 renamed the temperature members of climate entities
# to native_*; the old names stop working in 2027.11. Support both.
_NATIVE_TEMPERATURE_API = hasattr(ClimateEntity, "native_current_temperature")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DolphinConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Dolphin climate entities."""
    coordinator = entry.runtime_data
    async_add_entities(
        DolphinClimate(coordinator, device_name) for device_name in coordinator.devices
    )


class DolphinClimate(DolphinEntity, ClimateEntity):
    """The water heater, shown as a thermostat."""

    _attr_name = None
    _attr_translation_key = "boiler"
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _attr_precision = PRECISION_WHOLE
    _attr_target_temperature_step = 1
    _attr_min_temp = MIN_TEMP
    _attr_max_temp = MAX_TEMP

    def __init__(self, coordinator: DolphinCoordinator, device_name: str) -> None:
        """Initialize the climate entity."""
        super().__init__(coordinator, device_name, "climate")

    def _water_temperature(self) -> float | None:
        """Return the water temperature."""
        return self.device_state.temperature

    def _target_temperature(self) -> float | None:
        """Return the temperature the boiler heats to."""
        return self.device_state.target_temperature

    if _NATIVE_TEMPERATURE_API:
        _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
        native_current_temperature = property(_water_temperature)
        native_target_temperature = property(_target_temperature)
    else:
        _attr_temperature_unit = UnitOfTemperature.CELSIUS
        current_temperature = property(_water_temperature)
        target_temperature = property(_target_temperature)

    @property
    def hvac_mode(self) -> HVACMode:
        """Return whether the boiler is switched on.

        The controller reports power only while it heats towards a target.
        In fixed temperature mode it stays on duty between heating cycles.
        """
        state = self.device_state
        return HVACMode.HEAT if state.power or state.fixed_temperature else HVACMode.OFF

    @property
    def hvac_action(self) -> HVACAction:
        """Return whether the heating element is working right now."""
        state = self.device_state
        if not state.power:
            return HVACAction.IDLE if state.fixed_temperature else HVACAction.OFF
        if (
            self._device_name in self.coordinator.energy_meters
            and (state.current or 0) < HEATING_CURRENT_THRESHOLD
        ):
            return HVACAction.IDLE
        return HVACAction.HEATING

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Switch the boiler on or off.

        Switching on without a temperature heats the whole tank.
        """
        if hvac_mode == HVACMode.OFF:
            await self._async_stop()
        elif self.hvac_mode == HVACMode.OFF:
            await self._async_heat_to(self.max_temp)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Heat the water to a temperature."""
        if kwargs.get(ATTR_HVAC_MODE) == HVACMode.OFF:
            await self._async_stop()
            return
        if (temperature := kwargs.get(ATTR_TEMPERATURE)) is None:
            return
        await self._async_heat_to(temperature)

    async def async_heat_for_showers(self, showers: int) -> None:
        """Heat just enough water for a number of showers.

        Does nothing when the water is already hot enough.
        """
        self._raise_if_heating_blocked(for_showers=True)
        temperatures = self.device_state.shower_temperatures
        if showers not in temperatures:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_shower_count",
                translation_placeholders={
                    "showers": str(showers),
                    "maximum": str(max(temperatures, default=0)),
                },
            )
        await self._async_heat_to(temperatures[showers], stop_when_reached=False)

    def _schedules_app(self) -> DolphinAppClient:
        """Return the schedule client, or explain that schedules are off."""
        if (app := self.coordinator.app) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="schedules_disabled"
            )
        return app

    async def async_create_schedule(
        self,
        *,
        time: time,
        days: list[str] | None = None,
        showers: int | None = None,
        temperature: int | None = None,
        label: str = "",
    ) -> None:
        """Create a heating schedule. Without days it runs one time."""
        app = self._schedules_app()
        quantity = schedule_quantity(showers, temperature)
        if quantity is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="schedule_target_required"
            )
        await self._async_send(
            app.save_schedule(
                self._device_name,
                time=time.strftime("%H:%M"),
                days=days or [],
                quantity=quantity,
                label=label,
            ),
            reauth=False,
        )
        await self.coordinator.async_refresh_schedules(self._device_name)

    async def async_create_fixed_schedule(
        self,
        *,
        begin_time: time,
        end_time: time,
        temperature: int,
        days: list[str] | None = None,
        trigger_threshold: int = 0,
        preheat: bool = True,
        label: str = "",
    ) -> None:
        """Create a fixed temperature schedule. Without days it runs one time."""
        app = self._schedules_app()
        await self._async_send(
            app.save_fixed_schedule(
                self._device_name,
                begin_time=begin_time.strftime("%H:%M"),
                end_time=end_time.strftime("%H:%M"),
                days=days or [],
                temperature=temperature,
                trigger_threshold=trigger_threshold,
                preheat=preheat,
                label=label,
            ),
            reauth=False,
        )
        await self.coordinator.async_refresh_schedules(self._device_name)

    async def _async_heat_to(
        self, temperature: float, *, stop_when_reached: bool = True
    ) -> None:
        """Heat to a temperature.

        A target at or below the water temperature needs no heating: the
        boiler is stopped if it was heating towards a higher target.
        """
        self._raise_if_heating_blocked()
        state = self.device_state
        client = self.coordinator.client
        needs_heat = state.temperature is None or temperature > state.temperature

        if not needs_heat and not state.fixed_temperature:
            if state.power and stop_when_reached:
                await self._async_stop()
            return

        changes: dict[str, Any] = {"target_temperature": float(temperature)}
        if needs_heat:
            await self._async_send(client.turn_on(self._device_name, temperature))
            changes["power"] = True
        if state.fixed_temperature:
            # In fixed temperature mode the controller keeps this temperature.
            await self._async_send(
                client.set_fixed_temperature(self._device_name, temperature)
            )
        self.coordinator.async_set_state(self._device_name, **changes)
        await self.coordinator.async_request_refresh()

    async def _async_stop(self) -> None:
        """Stop heating. Does nothing when the boiler is already off."""
        state = self.device_state
        if not state.power and not state.fixed_temperature:
            return
        client = self.coordinator.client
        if state.power:
            await self._async_send(client.turn_off(self._device_name))
        if state.fixed_temperature:
            await self._async_send(client.turn_off_fixed_temperature(self._device_name))
        self.coordinator.async_set_state(
            self._device_name, power=False, fixed_temperature=False
        )
        await self.coordinator.async_request_refresh()
