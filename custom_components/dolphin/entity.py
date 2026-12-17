"""Base entity for the Dolphin integration."""

from __future__ import annotations

from collections.abc import Awaitable

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import slugify

from .api import DolphinAuthError, DolphinError, DolphinOfflineError, DolphinState
from .const import DEFAULT_DEVICE_NAME, DOMAIN, MANUFACTURER
from .coordinator import DolphinCoordinator


def build_unique_id(device_name: str, key: str) -> str:
    """Return the unique ID of an entity."""
    return f"{slugify(device_name)}_{key}"


class DolphinEntity(CoordinatorEntity[DolphinCoordinator]):
    """Base class for Dolphin entities."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: DolphinCoordinator, device_name: str, key: str
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self._device_name = device_name
        self._attr_unique_id = build_unique_id(device_name, key)
        device = coordinator.devices[device_name]
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_name)},
            name=device.nickname or DEFAULT_DEVICE_NAME,
            manufacturer=MANUFACTURER,
            serial_number=device_name,
        )

    @property
    def device_state(self) -> DolphinState:
        """Return the latest state of the controller."""
        return self.coordinator.data[self._device_name]

    @property
    def available(self) -> bool:
        """Return whether the entity has data."""
        return (
            super().available
            and self.coordinator.data is not None
            and self._device_name in self.coordinator.data
        )

    def _raise_if_heating_blocked(self, *, for_showers: bool = False) -> None:
        """Refuse a heating command that conflicts with the active mode."""
        if self.device_state.sabbath:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="sabbath_mode_active"
            )
        if for_showers and self.device_state.fixed_temperature:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="fixed_temperature_active"
            )

    async def _async_send(
        self, command: Awaitable[None], *, reauth: bool = True
    ) -> None:
        """Send a command and turn API errors into Home Assistant errors.

        A refused password asks the user for a new one, except for commands
        to the app interface: the password it refuses may well be right.
        """
        try:
            await command
        except DolphinAuthError as err:
            if not reauth:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="command_failed",
                    translation_placeholders={"error": str(err)},
                ) from err
            self.coordinator.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except DolphinOfflineError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="controller_offline"
            ) from err
        except DolphinError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"error": str(err)},
            ) from err
