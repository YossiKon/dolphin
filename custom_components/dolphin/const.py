"""Constants for the Dolphin integration."""

from __future__ import annotations

import logging
from typing import Final

from homeassistant.const import Platform

DOMAIN: Final = "dolphin"
LOGGER: Final = logging.getLogger(__package__)

PLATFORMS: Final = [
    Platform.BINARY_SENSOR,
    Platform.CLIMATE,
    Platform.SENSOR,
    Platform.SWITCH,
]

MANUFACTURER: Final = "Dolphin"
DEFAULT_DEVICE_NAME: Final = "Dolphin"

# Options
CONF_VOLTAGE: Final = "voltage"
CONF_SCAN_INTERVAL: Final = "scan_interval"
CONF_SHOWERS_TODAY: Final = "showers_today"
CONF_SCHEDULES: Final = "schedules"

DEFAULT_VOLTAGE: Final = 230
DEFAULT_SCAN_INTERVAL: Final = 30
MIN_SCAN_INTERVAL: Final = 15
MAX_SCAN_INTERVAL: Final = 600
DEFAULT_SHOWERS_TODAY: Final = False
DEFAULT_SCHEDULES: Final = False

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

# How often the schedules are read from the cloud, in seconds. They are
# also read right after every schedule command.
SCHEDULES_INTERVAL: Final = 300
# How soon a failed read of the schedules is tried again, in seconds.
SCHEDULES_RETRY_INTERVAL: Final = 60

SERVICE_HEAT_FOR_SHOWERS: Final = "heat_for_showers"
ATTR_SHOWERS: Final = "showers"
MAX_SHOWERS: Final = 10

SERVICE_CREATE_SCHEDULE: Final = "create_schedule"
SERVICE_UPDATE_SCHEDULE: Final = "update_schedule"
SERVICE_CREATE_FIXED_SCHEDULE: Final = "create_fixed_schedule"
SERVICE_UPDATE_FIXED_SCHEDULE: Final = "update_fixed_schedule"
SERVICE_DELETE_SCHEDULE: Final = "delete_schedule"

ATTR_TIME: Final = "time"
ATTR_BEGIN_TIME: Final = "begin_time"
ATTR_END_TIME: Final = "end_time"
ATTR_DAYS: Final = "days"
ATTR_TEMPERATURE: Final = "temperature"
ATTR_TRIGGER_THRESHOLD: Final = "trigger_threshold"
ATTR_PREHEAT: Final = "preheat"
ATTR_LABEL: Final = "label"

# A schedule heats for a number of showers or to a temperature. The cloud
# stores both in one field: up to 6 is a number of showers, anything from
# 37 up is a temperature.
MAX_SCHEDULE_SHOWERS: Final = 6
MIN_SCHEDULE_TEMP: Final = 37
MAX_TRIGGER_THRESHOLD: Final = 20
MAX_LABEL_LENGTH: Final = 40

# What keeps the integration from getting fresh data.
PROBLEM_CONTROLLER_OFFLINE: Final = "controller_offline"
PROBLEM_CLOUD_UNREACHABLE: Final = "cloud_unreachable"
PROBLEM_UNEXPECTED_RESPONSE: Final = "unexpected_response"
