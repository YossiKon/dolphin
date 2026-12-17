"""Sensor platform for the Dolphin integration."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime
import math
from typing import Any

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import (
    UnitOfElectricCurrent,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.util import dt as dt_util

from .api import DolphinState, as_number
from .const import (
    CONF_VOLTAGE,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_VOLTAGE,
    HEATING_CURRENT_THRESHOLD,
)
from .coordinator import DolphinConfigEntry, DolphinCoordinator
from .entity import DolphinEntity

PARALLEL_UPDATES = 0

# Heating rate estimation: look at most this far back, and only trust an
# estimate that spans enough time and enough temperature rise.
RATE_WINDOW_SECONDS = 20 * 60
RATE_MIN_SECONDS = 5 * 60
RATE_MIN_RISE = 2.0
ATTR_HEATING_RATE = "heating_rate"
ATTR_FINISH_TIME = "finish_time"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DolphinConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Dolphin sensors."""
    coordinator = entry.runtime_data
    voltage = entry.options.get(CONF_VOLTAGE, DEFAULT_VOLTAGE)
    entities: list[SensorEntity] = []
    for device_name in coordinator.devices:
        entities.append(DolphinWaterTemperatureSensor(coordinator, device_name))
        entities.append(DolphinShowersAvailableSensor(coordinator, device_name))
        entities.append(DolphinTimeToTargetSensor(coordinator, device_name))
        state = (coordinator.data or {}).get(device_name)
        # Current, power and energy come with Dolphin Plus (an energy meter).
        if device_name in coordinator.energy_meters or (
            state is not None
            and (state.power_w is not None or state.total_energy_wh is not None)
        ):
            entities.append(DolphinCurrentSensor(coordinator, device_name))
            entities.append(DolphinPowerSensor(coordinator, device_name, voltage))
            entities.append(DolphinEnergySensor(coordinator, device_name, voltage))
        if coordinator.showers_today_enabled:
            entities.append(DolphinShowersTodaySensor(coordinator, device_name))
    async_add_entities(entities)


class DolphinWaterTemperatureSensor(DolphinEntity, SensorEntity):
    """Water temperature in the tank."""

    _attr_translation_key = "water_temperature"
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_suggested_display_precision = 0

    def __init__(self, coordinator: DolphinCoordinator, device_name: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, device_name, "water_temperature")

    @property
    def native_value(self) -> float | int | None:
        """Return the water temperature."""
        return as_number(self.device_state.temperature)


class DolphinShowersAvailableSensor(DolphinEntity, SensorEntity):
    """Number of showers the current water temperature allows."""

    _attr_translation_key = "showers_available"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: DolphinCoordinator, device_name: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, device_name, "showers_available")

    @property
    def native_value(self) -> int | None:
        """Return the number of showers available now."""
        return self.device_state.showers_available()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the water temperature each number of showers needs."""
        return {
            "shower_temperatures": {
                str(showers): as_number(temperature)
                for showers, temperature in self.device_state.shower_temperatures.items()
            }
        }


class DolphinCurrentSensor(DolphinEntity, SensorEntity):
    """Current drawn by the heating element."""

    _attr_translation_key = "current"
    _attr_device_class = SensorDeviceClass.CURRENT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: DolphinCoordinator, device_name: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, device_name, "current")

    @property
    def native_value(self) -> float | None:
        """Return the heating current."""
        return self.device_state.current


class DolphinPowerSensor(DolphinEntity, SensorEntity):
    """Power drawn by the heating element.

    Controllers that report power are read directly. For the others power
    is the measured current times the mains voltage set in the options.
    """

    _attr_translation_key = "power"
    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_suggested_display_precision = 0

    def __init__(
        self, coordinator: DolphinCoordinator, device_name: str, voltage: float
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, device_name, "power")
        self._voltage = voltage

    @property
    def native_value(self) -> float | int | None:
        """Return the heating power."""
        return as_number(_power(self.device_state, self._voltage))


def _power(state: DolphinState, voltage: float) -> float | None:
    """Return the measured power, or an estimate from the current."""
    if state.power_w is not None:
        return state.power_w
    if state.current is None:
        return None
    return round(state.current * voltage, 1)


class DolphinEnergySensor(DolphinEntity, RestoreSensor):
    """Energy used by the heating element.

    Controllers that report a meter reading are read directly. For the
    others, and while a reading is missing, the energy is summed from the
    power readings.
    """

    _attr_translation_key = "energy"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_suggested_display_precision = 2

    def __init__(
        self, coordinator: DolphinCoordinator, device_name: str, voltage: float
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, device_name, "energy")
        self._voltage = voltage
        self._total = 0.0
        self._last_power: float | None = None
        self._last_time: datetime | None = None
        interval = coordinator.update_interval
        seconds = interval.total_seconds() if interval else DEFAULT_SCAN_INTERVAL
        # A longer gap means missed readings: do not guess what happened.
        self._max_gap = max(5 * seconds, 300)

    async def async_added_to_hass(self) -> None:
        """Restore the total after a restart."""
        await super().async_added_to_hass()
        if (last := await self.async_get_last_sensor_data()) is not None:
            try:
                self._total = max(float(last.native_value), 0.0)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                self._total = 0.0
        self._use_meter()
        self._remember()

    def _use_meter(self) -> bool:
        """Take over the controller's meter reading when there is one."""
        if (
            self.available
            and (reading := self.device_state.total_energy_wh) is not None
        ):
            self._total = reading / 1000
            return True
        return False

    def _remember(self) -> None:
        """Remember the latest power reading for the next step."""
        power = _power(self.device_state, self._voltage) if self.available else None
        if power is not None:
            self._last_power = power
            self._last_time = dt_util.utcnow()
        else:
            self._last_power = None
            self._last_time = None

    @callback
    def _handle_coordinator_update(self) -> None:
        """Read the meter, or add the energy used since the previous reading."""
        if (
            not self._use_meter()
            and self._last_power is not None
            and self._last_time is not None
        ):
            elapsed = (dt_util.utcnow() - self._last_time).total_seconds()
            if 0 < elapsed <= self._max_gap:
                self._total += self._last_power * elapsed / 3_600_000
        self._remember()
        super()._handle_coordinator_update()

    @property
    def native_value(self) -> float:
        """Return the total energy."""
        return round(self._total, 4)


@dataclass
class HeatingRateData(ExtraStoredData):
    """Learned heating rate, kept across restarts."""

    rate: float | None

    def as_dict(self) -> dict[str, Any]:
        """Return the data to store."""
        return {ATTR_HEATING_RATE: self.rate}


class DolphinTimeToTargetSensor(DolphinEntity, RestoreEntity, SensorEntity):
    """Estimated time until the water reaches the target temperature.

    The controller's own finish time is used when it reports one. Otherwise
    the estimate comes from a heating rate that is learned from the
    temperature readings and kept across restarts.
    """

    _attr_translation_key = "time_to_target"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_suggested_display_precision = 0

    def __init__(self, coordinator: DolphinCoordinator, device_name: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, device_name, "time_to_target")
        self._samples: deque[tuple[datetime, float]] = deque()
        self._rate: float | None = None  # degrees per minute

    @property
    def extra_restore_state_data(self) -> HeatingRateData:
        """Return the learned heating rate to store."""
        return HeatingRateData(self._rate)

    async def async_added_to_hass(self) -> None:
        """Restore the learned heating rate."""
        await super().async_added_to_hass()
        if (extra := await self.async_get_last_extra_data()) is not None:
            try:
                rate = float(extra.as_dict().get(ATTR_HEATING_RATE))  # type: ignore[arg-type]
            except (TypeError, ValueError):
                rate = None
            if rate is not None and math.isfinite(rate) and rate > 0:
                self._rate = rate

    def _is_heating(self) -> bool:
        """Return whether the heating element is working."""
        state = self.device_state
        if not state.power:
            return False
        if self._device_name in self.coordinator.energy_meters:
            return (state.current or 0) >= HEATING_CURRENT_THRESHOLD
        return True

    @callback
    def _handle_coordinator_update(self) -> None:
        """Learn the heating rate from the latest reading."""
        if self.available and self._is_heating():
            if (temperature := self.device_state.temperature) is not None:
                now = dt_util.utcnow()
                self._samples.append((now, temperature))
                while (now - self._samples[0][0]).total_seconds() > RATE_WINDOW_SECONDS:
                    self._samples.popleft()
                first_time, first_temperature = self._samples[0]
                elapsed = (now - first_time).total_seconds()
                rise = temperature - first_temperature
                if elapsed >= RATE_MIN_SECONDS and rise >= RATE_MIN_RISE:
                    self._rate = rise / (elapsed / 60)
        else:
            self._samples.clear()
        super()._handle_coordinator_update()

    def _minutes_from_controller(self) -> int | None:
        """Return the minutes until the finish time the controller reports."""
        if not (finish := self.device_state.estimated_target_time):
            return None
        hour, minute = (int(part) for part in finish.split(":"))
        now = dt_util.now()
        target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        seconds = (target - now).total_seconds()
        # The controller sends a clock time without a date.
        if seconds < -12 * 3600:
            seconds += 24 * 3600
        elif seconds > 12 * 3600:
            seconds -= 24 * 3600
        return max(0, math.ceil(seconds / 60))

    @property
    def native_value(self) -> int | None:
        """Return the minutes left until the target temperature."""
        state = self.device_state
        if not state.power:
            return None
        if (minutes := self._minutes_from_controller()) is not None:
            return minutes
        if (
            state.temperature is None
            or state.target_temperature is None
            or self._rate is None
        ):
            return None
        remaining = state.target_temperature - state.temperature
        if remaining <= 0:
            return 0
        return math.ceil(remaining / self._rate)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the reported finish time and the learned heating rate."""
        state = self.device_state
        return {
            ATTR_FINISH_TIME: state.estimated_target_time if state.power else None,
            ATTR_HEATING_RATE: round(self._rate, 4) if self._rate is not None else None,
        }


class DolphinShowersTodaySensor(DolphinEntity, SensorEntity):
    """Number of showers taken today, from the Dolphin mobile app API."""

    _attr_translation_key = "showers_today"
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, coordinator: DolphinCoordinator, device_name: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, device_name, "showers_today")

    @property
    def available(self) -> bool:
        """Return whether the app API returned a count."""
        return super().available and self._device_name in self.coordinator.showers_today

    @property
    def native_value(self) -> int | None:
        """Return the number of showers taken today."""
        return self.coordinator.showers_today.get(self._device_name)
