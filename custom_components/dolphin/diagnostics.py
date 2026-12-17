"""Diagnostics for the Dolphin integration."""

from __future__ import annotations

from dataclasses import asdict
import re
from typing import Any

from homeassistant.core import HomeAssistant

from .coordinator import DolphinConfigEntry

REDACTED = "**REDACTED**"

# The cloud responses are not documented, so anything that could identify
# the account, the controller or its location is removed by key name.
_SENSITIVE_KEY = re.compile(
    r"mail|pass|key|token|secret|serial|name|nick|phone|address|city|street"
    r"|latitude|longitude|location|mac|ssid|user|unique|^(ip|lat|lon|lng|id)$",
    re.I,
)


def _redact(value: Any) -> Any:
    """Redact sensitive values in arbitrarily nested data."""
    if isinstance(value, dict):
        return {
            str(key): REDACTED
            if _SENSITIVE_KEY.search(str(key)) and item not in (None, "")
            else _redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: DolphinConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    devices = []
    for index, name in enumerate(coordinator.devices, start=1):
        state = (coordinator.data or {}).get(name)
        devices.append(
            {
                "device": index,
                "has_energy_meter": name in coordinator.energy_meters,
                "state": asdict(state) if state else None,
                "raw_response": _redact(coordinator.raw.get(name)),
                "showers_today": coordinator.showers_today.get(name),
                "problem": coordinator.problems.get(name),
                "schedules": len(coordinator.schedules.get(name, {})),
                "fixed_schedules": len(coordinator.fixed_schedules.get(name, {})),
                "fixed_schedule_mode": coordinator.fixed_schedule_mode.get(name),
            }
        )
    return {
        "entry": {
            "version": entry.version,
            "data": _redact(dict(entry.data)),
            "options": dict(entry.options),
        },
        "last_update_success": coordinator.last_update_success,
        "schedules_enabled": coordinator.app is not None,
        "devices": devices,
    }
