"""Data update coordinator for the Dolphin integration."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    DolphinAppClient,
    DolphinAuthError,
    DolphinClient,
    DolphinConnectionError,
    DolphinDevice,
    DolphinEmptyResponseError,
    DolphinError,
    DolphinFixedSchedule,
    DolphinOfflineError,
    DolphinSchedule,
    DolphinState,
    fixed_schedule_mode,
    parse_state,
    reports_sabbath,
    sabbath_setting,
)
from .const import (
    CONF_SCAN_INTERVAL,
    CONF_SCHEDULES,
    CONF_SHOWERS_TODAY,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SCHEDULES,
    DEFAULT_SHOWERS_TODAY,
    DOMAIN,
    LOGGER,
    MAX_TOLERATED_FAILURES,
    PROBLEM_CLOUD_UNREACHABLE,
    PROBLEM_CONTROLLER_OFFLINE,
    PROBLEM_UNEXPECTED_RESPONSE,
    SCHEDULES_INTERVAL,
    SCHEDULES_RETRY_INTERVAL,
    SHOWERS_TODAY_INTERVAL,
    TEMPERATURE_GRACE_PERIOD,
)

type DolphinConfigEntry = ConfigEntry[DolphinCoordinator]

# Seconds to wait after a command before asking the cloud for the new state.
REFRESH_DELAY = 5


def _problem(err: DolphinError) -> str:
    """Name what kept the integration from getting data."""
    if isinstance(err, DolphinOfflineError):
        return PROBLEM_CONTROLLER_OFFLINE
    if isinstance(err, DolphinConnectionError):
        return PROBLEM_CLOUD_UNREACHABLE
    return PROBLEM_UNEXPECTED_RESPONSE


class DolphinCoordinator(DataUpdateCoordinator[dict[str, DolphinState]]):
    """Fetch the state of every controller linked to one account."""

    config_entry: DolphinConfigEntry

    def __init__(self, hass: HomeAssistant, entry: DolphinConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(
                seconds=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
            ),
            request_refresh_debouncer=Debouncer(
                hass, LOGGER, cooldown=REFRESH_DELAY, immediate=False
            ),
        )
        session = async_get_clientsession(hass)
        self.client = DolphinClient(
            session, entry.data[CONF_EMAIL], entry.data[CONF_PASSWORD]
        )
        self.devices: dict[str, DolphinDevice] = {}
        self.energy_meters: set[str] = set()
        self.showers_today: dict[str, int] = {}
        self.raw: dict[str, Any] = {}
        # Controllers whose last poll failed, with the kind of problem.
        self.problems: dict[str, str] = {}
        self._failures: dict[str, int] = {}

        # Schedules are optional: they need the interface of the mobile app.
        self.app: DolphinAppClient | None = (
            DolphinAppClient(session, entry.data[CONF_EMAIL], entry.data[CONF_PASSWORD])
            if entry.options.get(CONF_SCHEDULES, DEFAULT_SCHEDULES)
            else None
        )
        self.schedules: dict[str, dict[str, DolphinSchedule]] = {}
        self.fixed_schedules: dict[str, dict[str, DolphinFixedSchedule]] = {}
        self.fixed_schedule_mode: dict[str, bool] = {}
        self.raw_settings: dict[str, Any] = {}
        # Sabbath mode as the settings give it, for controllers whose state
        # does not say. Only known while schedules are turned on.
        self.sabbath_setting: dict[str, bool] = {}
        # Controllers whose schedules were read successfully the last time.
        self.schedules_synced: set[str] = set()
        # Unique IDs of the schedules that have a switch.
        self.schedule_unique_ids: set[str] = set()
        # Held while schedules are read or changed, so that a change and the
        # read that follows it are never interleaved with a regular poll.
        self.schedule_lock = asyncio.Lock()
        self._schedules_updated: datetime | None = None
        self._last_temperature: dict[str, tuple[float, datetime]] = {}
        self._showers_enabled: bool = entry.options.get(
            CONF_SHOWERS_TODAY, DEFAULT_SHOWERS_TODAY
        )
        self._showers_updated: datetime | None = None

    @property
    def showers_today_enabled(self) -> bool:
        """Return whether the showers counter was requested in the options."""
        return self._showers_enabled

    async def _async_setup(self) -> None:
        """Log in and discover the controllers."""
        try:
            await self.client.login()
            devices = await self.client.get_devices()
            self.devices = {device.device_name: device for device in devices}
            self.energy_meters = {
                name
                for name in self.devices
                if await self.client.has_energy_meter(name)
            }
        except DolphinAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except DolphinError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err)},
            ) from err

    def connected(self, device_name: str) -> bool:
        """Return whether the last poll got fresh data from a controller."""
        return self.last_update_success and device_name not in self.problems

    async def _async_update_data(self) -> dict[str, DolphinState]:
        """Fetch the state of every controller."""
        previous = self.data or {}
        now = dt_util.utcnow()
        data: dict[str, DolphinState] = {}
        errors: dict[str, DolphinError] = {}
        for name in self.devices:
            last = previous.get(name)
            try:
                raw = await self.client.get_state_raw(name)
                state = parse_state(raw, last)
            except DolphinAuthError as err:
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN, translation_key="invalid_auth"
                ) from err
            except DolphinEmptyResponseError as err:
                # Controllers are reported to answer nothing at all during
                # Sabbath mode. Keep the modes, so that the Sabbath switch
                # stays usable, and drop the measurements.
                if last is None or not last.sabbath:
                    errors[name] = err
                    continue
                raw = None
                state = replace(
                    last,
                    temperature=None,
                    current=0.0,
                    power_w=None,
                    estimated_target_time=None,
                )
            except DolphinError as err:
                errors[name] = err
                continue
            if name in self._failures:
                LOGGER.info("The Dolphin controller %s answers again", name)
            self._failures.pop(name, None)
            self.problems.pop(name, None)
            self.raw[name] = raw
            data[name] = self._with_temperature_grace(name, state, now)

        for name, err in errors.items():
            failures = self._failures[name] = self._failures.get(name, 0) + 1
            self.problems[name] = _problem(err)
            if name in previous and failures <= MAX_TOLERATED_FAILURES:
                LOGGER.debug(
                    "Update of %s failed (%s of %s tolerated): %s",
                    name,
                    failures,
                    MAX_TOLERATED_FAILURES,
                    err,
                )
                data[name] = previous[name]
            elif data and failures == MAX_TOLERATED_FAILURES + 1:
                LOGGER.warning("No data from the Dolphin controller %s: %s", name, err)

        if errors and not data:
            err = next(iter(errors.values()))
            if isinstance(err, DolphinOfflineError):
                raise UpdateFailed(
                    translation_domain=DOMAIN, translation_key="controller_offline"
                ) from err
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err)},
            ) from err

        await self._async_update_showers_today(now)
        async with self.schedule_lock:
            await self._async_update_schedules(now)
        return {
            name: self._with_sabbath_setting(name, state)
            for name, state in data.items()
        }

    def _with_sabbath_setting(self, name: str, state: DolphinState) -> DolphinState:
        """Take Sabbath mode from the settings when the state does not report it."""
        setting = self.sabbath_setting.get(name)
        if setting is None or setting == state.sabbath:
            return state
        if reports_sabbath(self.raw.get(name)):
            return state
        return replace(state, sabbath=setting)

    def _with_temperature_grace(
        self, name: str, state: DolphinState, now: datetime
    ) -> DolphinState:
        """Keep the last valid water temperature through short dropouts."""
        if state.temperature is not None:
            self._last_temperature[name] = (state.temperature, now)
            return state
        if (last := self._last_temperature.get(name)) is not None and (
            now - last[1]
        ).total_seconds() <= TEMPERATURE_GRACE_PERIOD:
            return replace(state, temperature=last[0])
        return state

    async def _async_update_showers_today(self, now: datetime) -> None:
        """Refresh the optional showers counter without failing the update."""
        if not self._showers_enabled:
            return
        if (
            self._showers_updated is not None
            and (now - self._showers_updated).total_seconds() < SHOWERS_TODAY_INTERVAL
        ):
            return
        self._showers_updated = now
        start = dt_util.start_of_local_day()
        end = start + timedelta(days=1)
        for name in self.devices:
            try:
                self.showers_today[name] = await self.client.get_showers_count(
                    name, start, end
                )
            except DolphinAuthError as err:
                # Never retry a refused login in a loop.
                self._showers_enabled = False
                self.showers_today.clear()
                LOGGER.warning(
                    "The Dolphin app API refused the login, the showers counter "
                    "is disabled until the integration is reloaded: %s",
                    err,
                )
                return
            except DolphinError as err:
                self.showers_today.pop(name, None)
                LOGGER.debug("Could not update the showers counter: %s", err)

    async def _async_update_schedules(
        self, now: datetime, device_name: str | None = None
    ) -> None:
        """Read the schedules without failing the update.

        Every controller is read once per interval; naming a controller
        reads that one right away.
        """
        if self.app is None:
            return
        if (
            device_name is None
            and self._schedules_updated is not None
            and (now - self._schedules_updated).total_seconds() < SCHEDULES_INTERVAL
        ):
            return
        if device_name is None:
            self._schedules_updated = now
        for name in [device_name] if device_name else list(self.devices):
            try:
                schedules = await self.app.get_schedules(name)
                fixed = await self.app.get_fixed_schedules(name)
                settings = await self.app.get_settings(name)
            except DolphinAuthError as err:
                # Never retry a refused login in a loop.
                self.app = None
                self.schedules_synced.clear()
                LOGGER.warning(
                    "The Dolphin app API refused the login, schedules are "
                    "disabled until the integration is reloaded: %s",
                    err,
                )
                return
            except DolphinError as err:
                # Keep what is known and try again in a minute.
                self.schedules_synced.discard(name)
                self._schedules_updated = now - timedelta(
                    seconds=SCHEDULES_INTERVAL - SCHEDULES_RETRY_INTERVAL
                )
                LOGGER.debug("Could not read the schedules of %s: %s", name, err)
                continue
            self.schedules[name] = {schedule.id: schedule for schedule in schedules}
            self.fixed_schedules[name] = {schedule.id: schedule for schedule in fixed}
            self.raw_settings[name] = settings
            if (mode := fixed_schedule_mode(settings)) is not None:
                self.fixed_schedule_mode[name] = mode
            if (sabbath := sabbath_setting(settings)) is not None:
                self.sabbath_setting[name] = sabbath
            self.schedules_synced.add(name)

    async def async_fetch_schedules(self, device_name: str) -> bool:
        """Read the schedules of a controller now; return whether that worked.

        The caller holds schedule_lock and updates the entities afterwards.
        """
        await self._async_update_schedules(dt_util.utcnow(), device_name)
        return device_name in self.schedules_synced

    async def async_refresh_schedules(self, device_name: str) -> None:
        """Read the schedules of a controller now and update the entities."""
        async with self.schedule_lock:
            await self._async_update_schedules(dt_util.utcnow(), device_name)
        self.async_update_listeners()

    def async_set_state(self, device_name: str, **changes: Any) -> None:
        """Apply an optimistic change after a successful command."""
        if "sabbath" in changes and device_name in self.sabbath_setting:
            # Home Assistant just set it; the settings are read again later.
            self.sabbath_setting[device_name] = changes["sabbath"]
        if not self.data or device_name not in self.data:
            return
        self.async_set_updated_data(
            {**self.data, device_name: replace(self.data[device_name], **changes)}
        )
