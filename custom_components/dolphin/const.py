"""Constants for the Dolphin integration."""

from __future__ import annotations

import logging
from typing import Final

from homeassistant.const import Platform

DOMAIN: Final = "dolphin"
LOGGER: Final = logging.getLogger(__package__)

PLATFORMS: Final = [Platform.CLIMATE, Platform.SENSOR, Platform.SWITCH]

MANUFACTURER: Final = "Dolphin"
DEFAULT_DEVICE_NAME: Final = "Dolphin"

# Options
CONF_VOLTAGE: Final = "voltage"
CONF_SCAN_INTERVAL: Final = "scan_interval"
CONF_SHOWERS_TODAY: Final = "showers_today"

DEFAULT_VOLTAGE: Final = 230
DEFAULT_SCAN_INTERVAL: Final = 30
MIN_SCAN_INTERVAL: Final = 15
MAX_SCAN_INTERVAL: Final = 600
DEFAULT_SHOWERS_TODAY: Final = False

# Config entry data keys used by version 1 of the integration.
LEGACY_CONF_USERNAME: Final = "Username"
LEGACY_CONF_PASSWORD: Final = "Password"

# Limits the Dolphin controller accepts for a manual target temperature.
MIN_TEMP: Final = 20
MAX_TEMP: Final = 71

# Below this current the heating element is considered idle.
HEATING_CURRENT_THRESHOLD: Final = 0.5

# A failed poll keeps the previous data this many times before the
# entities become unavailable, so a single cloud hiccup causes no gaps.
MAX_TOLERATED_FAILURES: Final = 3

# How long the last valid water temperature is kept when the cloud
# stops reporting one, in seconds.
TEMPERATURE_GRACE_PERIOD: Final = 300

# How often the "showers today" figure is refreshed, in seconds.
SHOWERS_TODAY_INTERVAL: Final = 300

SERVICE_HEAT_FOR_SHOWERS: Final = "heat_for_showers"
ATTR_SHOWERS: Final = "showers"
MAX_SHOWERS: Final = 10
