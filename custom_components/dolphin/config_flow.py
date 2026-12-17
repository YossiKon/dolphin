"""Config flow for the Dolphin integration."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    DolphinAuthError,
    DolphinClient,
    DolphinConnectionError,
    DolphinError,
)
from .const import (
    CONF_SCAN_INTERVAL,
    CONF_SCHEDULES,
    CONF_SHOWERS_TODAY,
    CONF_VOLTAGE,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SCHEDULES,
    DEFAULT_SHOWERS_TODAY,
    DEFAULT_VOLTAGE,
    DOMAIN,
    LOGGER,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)
from .coordinator import DolphinConfigEntry

_EMAIL_SELECTOR = TextSelector(
    TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")
)
_PASSWORD_SELECTOR = TextSelector(
    TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
)

USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_EMAIL): _EMAIL_SELECTOR,
        vol.Required(CONF_PASSWORD): _PASSWORD_SELECTOR,
    }
)
PASSWORD_SCHEMA = vol.Schema({vol.Required(CONF_PASSWORD): _PASSWORD_SELECTOR})

OPTIONS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_VOLTAGE, default=DEFAULT_VOLTAGE): NumberSelector(
            NumberSelectorConfig(
                min=100,
                max=250,
                step=1,
                mode=NumberSelectorMode.BOX,
                unit_of_measurement="V",
            )
        ),
        vol.Required(CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL): NumberSelector(
            NumberSelectorConfig(
                min=MIN_SCAN_INTERVAL,
                max=MAX_SCAN_INTERVAL,
                step=1,
                mode=NumberSelectorMode.BOX,
                unit_of_measurement="s",
            )
        ),
        vol.Required(
            CONF_SHOWERS_TODAY, default=DEFAULT_SHOWERS_TODAY
        ): BooleanSelector(),
        vol.Required(CONF_SCHEDULES, default=DEFAULT_SCHEDULES): BooleanSelector(),
    }
)


def _unique_id(email: str) -> str:
    """Return the config entry unique ID for an account."""
    return email.strip().lower()


class DolphinConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Dolphin."""

    VERSION = 2

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: DolphinConfigEntry) -> DolphinOptionsFlow:
        """Return the options flow."""
        return DolphinOptionsFlow()

    async def _async_validate(self, email: str, password: str) -> dict[str, str]:
        """Check the credentials against the Dolphin cloud."""
        client = DolphinClient(async_get_clientsession(self.hass), email, password)
        try:
            await client.login()
            if not await client.get_devices():
                return {"base": "no_devices"}
        except DolphinAuthError:
            return {"base": "invalid_auth"}
        except DolphinConnectionError:
            return {"base": "cannot_connect"}
        except DolphinError as err:
            LOGGER.warning("Unexpected response from the Dolphin cloud: %s", err)
            return {"base": "unknown"}
        except Exception:
            LOGGER.exception("Unexpected error while validating the credentials")
            return {"base": "unknown"}
        return {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the step started by the user."""
        errors: dict[str, str] = {}
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            await self.async_set_unique_id(_unique_id(email))
            self._abort_if_unique_id_configured()
            errors = await self._async_validate(email, user_input[CONF_PASSWORD])
            if not errors:
                return self.async_create_entry(
                    title=email,
                    data={CONF_EMAIL: email, CONF_PASSWORD: user_input[CONF_PASSWORD]},
                )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                USER_SCHEMA, {CONF_EMAIL: (user_input or {}).get(CONF_EMAIL)}
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle a rejected password."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the new password."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await self._async_validate(
                entry.data[CONF_EMAIL], user_input[CONF_PASSWORD]
            )
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]}
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=PASSWORD_SCHEMA,
            errors=errors,
            description_placeholders={"email": entry.data[CONF_EMAIL]},
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the password of the configured account."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await self._async_validate(
                entry.data[CONF_EMAIL], user_input[CONF_PASSWORD]
            )
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]}
                )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=PASSWORD_SCHEMA,
            errors=errors,
            description_placeholders={"email": entry.data[CONF_EMAIL]},
        )


class DolphinOptionsFlow(OptionsFlowWithReload):
    """Handle the Dolphin options."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            return self.async_create_entry(
                data={
                    CONF_VOLTAGE: int(user_input[CONF_VOLTAGE]),
                    CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL]),
                    CONF_SHOWERS_TODAY: bool(user_input[CONF_SHOWERS_TODAY]),
                    CONF_SCHEDULES: bool(user_input[CONF_SCHEDULES]),
                }
            )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA, self.config_entry.options
            ),
        )
