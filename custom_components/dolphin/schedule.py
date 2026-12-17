"""Schedule switches for the Dolphin integration.

Schedules live in the Dolphin cloud and are reached through the interface
of the Dolphin mobile app, which Eliyah Weinberg worked out in
https://github.com/eliyahweinberg/Dolphin-Boiler.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import time
import re
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import slugify

from .api import DolphinAppClient, DolphinFixedSchedule, DolphinSchedule
from .const import DOMAIN, MAX_SCHEDULE_SHOWERS
from .coordinator import DolphinConfigEntry, DolphinCoordinator
from .entity import DolphinEntity, build_unique_id

KEY_SCHEDULE = "schedule"
KEY_FIXED_SCHEDULE = "fixed_schedule"


def _clock(value: time | str) -> str:
    """Return a time of day as "HH:MM"."""
    if isinstance(value, time):
        return value.strftime("%H:%M")
    return str(value)


def schedule_quantity(showers: int | None, temperature: int | None) -> int | None:
    """Return the cloud's single "how much to heat" value.

    Raises when both a number of showers and a temperature are given.
    """
    if showers is not None and temperature is not None:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="schedule_two_targets"
        )
    return showers if showers is not None else temperature


@callback
def async_setup_schedule_switches(
    hass: HomeAssistant,
    entry: DolphinConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a switch per schedule and follow schedules being added and removed."""
    coordinator = entry.runtime_data
    if coordinator.app is None:
        return

    async_add_entities(
        DolphinFixedScheduleModeSwitch(coordinator, device_name)
        for device_name in coordinator.devices
    )

    registry = er.async_get(hass)
    created = coordinator.schedule_unique_ids

    @callback
    def _async_sync() -> None:
        new_entities: list[DolphinScheduleSwitchBase] = []
        for device_name in coordinator.devices:
            wanted: set[str] = set()
            for key, cls, schedules in (
                (KEY_SCHEDULE, DolphinScheduleSwitch, coordinator.schedules),
                (
                    KEY_FIXED_SCHEDULE,
                    DolphinFixedScheduleSwitch,
                    coordinator.fixed_schedules,
                ),
            ):
                for schedule_id in schedules.get(device_name, {}):
                    unique_id = build_unique_id(device_name, f"{key}_{schedule_id}")
                    wanted.add(unique_id)
                    if unique_id not in created:
                        created.add(unique_id)
                        new_entities.append(cls(coordinator, device_name, schedule_id))

            # A schedule that is gone from the cloud takes its switch along,
            # but only when the list was just read without an error.
            if device_name not in coordinator.schedules_synced:
                continue
            pattern = re.compile(
                rf"{re.escape(slugify(device_name))}"
                rf"_({KEY_SCHEDULE}|{KEY_FIXED_SCHEDULE})_.+"
            )
            for registry_entry in er.async_entries_for_config_entry(
                registry, entry.entry_id
            ):
                unique_id = registry_entry.unique_id
                if pattern.fullmatch(unique_id) and unique_id not in wanted:
                    created.discard(unique_id)
                    registry.async_remove(registry_entry.entity_id)
        if new_entities:
            async_add_entities(new_entities)

    _async_sync()
    entry.async_on_unload(coordinator.async_add_listener(_async_sync))


class DolphinFixedScheduleModeSwitch(DolphinEntity, SwitchEntity):
    """Switch between heating schedules and fixed temperature schedules."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "fixed_schedule_mode"

    def __init__(self, coordinator: DolphinCoordinator, device_name: str) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, device_name, "use_fixed_schedules")

    @property
    def available(self) -> bool:
        """Return whether the mode is known."""
        return (
            super().available
            and self.coordinator.app is not None
            and self._device_name in self.coordinator.fixed_schedule_mode
        )

    @property
    def is_on(self) -> bool | None:
        """Return whether the controller runs fixed temperature schedules."""
        return self.coordinator.fixed_schedule_mode.get(self._device_name)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Run the fixed temperature schedules."""
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Run the heating schedules."""
        await self._async_set(False)

    async def _async_set(self, enabled: bool) -> None:
        if (app := self.coordinator.app) is None:
            return
        await self._async_send(
            app.set_fixed_schedule_mode(self._device_name, enabled), reauth=False
        )
        self.coordinator.fixed_schedule_mode[self._device_name] = enabled
        self.async_write_ha_state()
        await self.coordinator.async_refresh_schedules(self._device_name)
        await self.coordinator.async_request_refresh()


class DolphinScheduleSwitchBase(DolphinEntity, SwitchEntity):
    """A switch that enables or disables one schedule in the Dolphin cloud."""

    _key: str

    def __init__(
        self, coordinator: DolphinCoordinator, device_name: str, schedule_id: str
    ) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, device_name, f"{self._key}_{schedule_id}")
        self._schedule_id = schedule_id
        self._attr_translation_key = self._key
        self._attr_translation_placeholders = {"name": self._display_name()}

    @property
    def _schedules(self) -> dict[str, Any]:
        """Return the schedules of this kind that the controller has."""
        raise NotImplementedError

    @property
    def _schedule(self) -> Any:
        return self._schedules.get(self._schedule_id)

    def _display_name(self) -> str:
        raise NotImplementedError

    def _active_command(self, active: bool) -> Awaitable[None]:
        """Return the command that enables or disables the schedule."""
        raise NotImplementedError

    @property
    def _app(self) -> DolphinAppClient:
        if (app := self.coordinator.app) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="schedules_disabled"
            )
        return app

    @property
    def available(self) -> bool:
        """Return whether the schedule still exists."""
        return (
            super().available
            and self.coordinator.app is not None
            and self._schedule is not None
        )

    @property
    def is_on(self) -> bool | None:
        """Return whether the schedule is enabled."""
        return self._schedule.active if self._schedule is not None else None

    @callback
    def _handle_coordinator_update(self) -> None:
        """Follow a schedule that got another label or time."""
        if self._schedule is not None:
            placeholders = {"name": self._display_name()}
            if placeholders != self._attr_translation_placeholders:
                self._attr_translation_placeholders = placeholders
                # Home Assistant caches the name; drop the cached value.
                self.__dict__.pop("name", None)
        super()._handle_coordinator_update()

    async def _async_done(self) -> None:
        """Read the schedules back after a change."""
        await self.coordinator.async_refresh_schedules(self._device_name)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the schedule."""
        await self._async_set_active(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the schedule."""
        await self._async_set_active(False)

    async def _async_set_active(self, active: bool) -> None:
        await self._async_send(self._active_command(active), reauth=False)
        await self._async_done()

    async def _async_edit(self, save: Callable[[], Awaitable[None]]) -> None:
        """Send a changed schedule and stay with it.

        The Dolphin cloud does not change a schedule in place: it replaces
        it with a new one that has another ID and is enabled. The switch
        moves to the new ID, so its entity ID and settings in Home Assistant
        stay, and a schedule that was disabled is disabled again.
        """
        coordinator = self.coordinator
        device_name = self._device_name
        async with coordinator.schedule_lock:
            before = set(self._schedules)
            was_active = bool(self._schedule and self._schedule.active)
            await self._async_send(save(), reauth=False)
            if not await coordinator.async_fetch_schedules(device_name):
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="schedule_not_confirmed",
                )
            if self._schedule is None:
                added = [key for key in self._schedules if key not in before]
                if len(added) == 1:
                    self._async_follow(added[0])
            if self._schedule is not None and self._schedule.active and not was_active:
                await self._async_send(self._active_command(False), reauth=False)
                await coordinator.async_fetch_schedules(device_name)
        coordinator.async_update_listeners()

    @callback
    def _async_follow(self, schedule_id: str) -> None:
        """Move the switch to the ID its schedule has now."""
        unique_ids = self.coordinator.schedule_unique_ids
        unique_ids.discard(str(self._attr_unique_id))
        self._schedule_id = schedule_id
        self._attr_unique_id = build_unique_id(
            self._device_name, f"{self._key}_{schedule_id}"
        )
        unique_ids.add(self._attr_unique_id)
        er.async_get(self.hass).async_update_entity(
            self.entity_id, new_unique_id=self._attr_unique_id
        )

    async def async_delete_schedule(self) -> None:
        """Delete the schedule from the Dolphin cloud."""
        raise NotImplementedError


class DolphinScheduleSwitch(DolphinScheduleSwitchBase):
    """A heating schedule: heat for showers or to a temperature at a time."""

    _key = KEY_SCHEDULE

    @property
    def _schedules(self) -> dict[str, DolphinSchedule]:
        return self.coordinator.schedules.get(self._device_name, {})

    def _active_command(self, active: bool) -> Awaitable[None]:
        return self._app.set_schedule_active(self._schedule_id, active)

    def _display_name(self) -> str:
        schedule = self._schedule
        if schedule is None:
            return self._schedule_id
        return schedule.label or schedule.time

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the settings of the schedule."""
        if (schedule := self._schedule) is None:
            return None
        quantity = schedule.quantity
        is_showers = quantity is not None and quantity <= MAX_SCHEDULE_SHOWERS
        return {
            "schedule_id": schedule.id,
            "time": schedule.time,
            "days": [day.lower() for day in schedule.days],
            "once": schedule.once,
            "showers": quantity if is_showers else None,
            "temperature": None if is_showers else quantity,
            "label": schedule.label,
        }

    async def async_update_schedule(
        self,
        *,
        time: time | str | None = None,
        days: list[str] | None = None,
        showers: int | None = None,
        temperature: int | None = None,
        label: str | None = None,
    ) -> None:
        """Change the schedule. Settings that are left out stay as they are."""
        app = self._app
        schedule = self._schedule
        if schedule is None:
            return
        quantity = schedule_quantity(showers, temperature)
        if quantity is None:
            quantity = schedule.quantity
        if quantity is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="schedule_target_required"
            )
        await self._async_edit(
            lambda: app.save_schedule(
                self._device_name,
                time=_clock(time) if time is not None else schedule.time,
                days=days if days is not None else list(schedule.days),
                quantity=quantity,
                label=label if label is not None else schedule.label,
                schedule_id=self._schedule_id,
            )
        )

    async def async_delete_schedule(self) -> None:
        """Delete the schedule from the Dolphin cloud."""
        await self._async_send(
            self._app.delete_schedule(self._schedule_id), reauth=False
        )
        await self._async_done()


class DolphinFixedScheduleSwitch(DolphinScheduleSwitchBase):
    """A fixed temperature schedule: keep a temperature during a time window."""

    _key = KEY_FIXED_SCHEDULE

    @property
    def _schedules(self) -> dict[str, DolphinFixedSchedule]:
        return self.coordinator.fixed_schedules.get(self._device_name, {})

    def _active_command(self, active: bool) -> Awaitable[None]:
        return self._app.set_fixed_schedule_active(self._schedule_id, active)

    def _display_name(self) -> str:
        schedule = self._schedule
        if schedule is None:
            return self._schedule_id
        return schedule.label or f"{schedule.begin_time}-{schedule.end_time}"

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the settings of the schedule."""
        if (schedule := self._schedule) is None:
            return None
        return {
            "schedule_id": schedule.id,
            "begin_time": schedule.begin_time,
            "end_time": schedule.end_time,
            "days": [day.lower() for day in schedule.days],
            "once": schedule.once,
            "temperature": schedule.temperature,
            "trigger_threshold": schedule.trigger_threshold,
            "preheat": schedule.preheat,
            "label": schedule.label,
        }

    async def async_update_fixed_schedule(
        self,
        *,
        begin_time: time | str | None = None,
        end_time: time | str | None = None,
        days: list[str] | None = None,
        temperature: int | None = None,
        trigger_threshold: int | None = None,
        preheat: bool | None = None,
        label: str | None = None,
    ) -> None:
        """Change the schedule. Settings that are left out stay as they are."""
        app = self._app
        schedule = self._schedule
        if schedule is None:
            return
        if temperature is None:
            temperature = schedule.temperature
        if temperature is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="schedule_target_required"
            )
        await self._async_edit(
            lambda: app.save_fixed_schedule(
                self._device_name,
                begin_time=_clock(begin_time) if begin_time else schedule.begin_time,
                end_time=_clock(end_time) if end_time else schedule.end_time,
                days=days if days is not None else list(schedule.days),
                temperature=temperature,
                trigger_threshold=(
                    trigger_threshold
                    if trigger_threshold is not None
                    else schedule.trigger_threshold
                ),
                preheat=preheat if preheat is not None else schedule.preheat,
                label=label if label is not None else schedule.label,
                temperature_reduction=schedule.temperature_reduction,
                max_showers=schedule.max_showers,
                schedule_id=self._schedule_id,
            )
        )

    async def async_delete_schedule(self) -> None:
        """Delete the schedule from the Dolphin cloud."""
        await self._async_send(
            self._app.delete_fixed_schedule(self._schedule_id), reauth=False
        )
        await self._async_done()
