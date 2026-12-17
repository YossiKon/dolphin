"""Data update coordinator for the Dolphin integration."""

from __future__ import annotations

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
    DolphinAuthError,
    DolphinClient,
    DolphinDevice,
    DolphinError,
    DolphinState,
    parse_state,
)
from .const import (
    CONF_SCAN_INTERVAL,
    CONF_SHOWERS_TODAY,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SHOWERS_TODAY,
    DOMAIN,
    LOGGER,
    MAX_TOLERATED_FAILURES,
    SHOWERS_TODAY_INTERVAL,
    TEMPERATURE_GRACE_PERIOD,
)

type DolphinConfigEntry = ConfigEntry[DolphinCoordinator]

# Seconds to wait after a command before asking the cloud for the new state.
REFRESH_DELAY = 5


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
        self.client = DolphinClient(
            async_get_clientsession(hass),
            entry.data[CONF_EMAIL],
            entry.data[CONF_PASSWORD],
        )
        self.devices: dict[str, DolphinDevice] = {}
        self.energy_meters: set[str] = set()
        self.showers_today: dict[str, int] = {}
        self.raw: dict[str, Any] = {}
        self._failures = 0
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

    async def _async_update_data(self) -> dict[str, DolphinState]:
        """Fetch the state of every controller."""
        previous = self.data or {}
        now = dt_util.utcnow()
        try:
            data: dict[str, DolphinState] = {}
            for name in self.devices:
                raw = await self.client.get_state_raw(name)
                state = parse_state(raw, previous.get(name))
                self.raw[name] = raw
                data[name] = self._with_temperature_grace(name, state, now)
        except DolphinAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except DolphinError as err:
            self._failures += 1
            if previous and self._failures <= MAX_TOLERATED_FAILURES:
                LOGGER.debug(
                    "Update failed (%s of %s tolerated): %s",
                    self._failures,
                    MAX_TOLERATED_FAILURES,
                    err,
                )
                return previous
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err)},
            ) from err

        self._failures = 0
        await self._async_update_showers_today(now)
        return data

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

    def async_set_state(self, device_name: str, **changes: Any) -> None:
        """Apply an optimistic change after a successful command."""
        if not self.data or device_name not in self.data:
            return
        self.async_set_updated_data(
            {**self.data, device_name: replace(self.data[device_name], **changes)}
        )
