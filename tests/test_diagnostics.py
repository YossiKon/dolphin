"""Tests for the Dolphin diagnostics."""

from __future__ import annotations

import json

from .helpers import MockConfigEntry

from homeassistant.core import HomeAssistant

from custom_components.dolphin.diagnostics import async_get_config_entry_diagnostics

from .conftest import DEVICE, EMAIL, PASSWORD, FakeCloud, setup_entry


async def test_diagnostics_show_raw_data_without_secrets(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    # Fields the integration does not know about must show up, so new
    # features of the cloud can be found; identifying ones must not.
    cloud.state.update(
        newFeature={"mode": "eco", "ownerEmail": EMAIL},
        deviceName=DEVICE,
        wifiSSID="HomeNetwork",
    )
    await setup_entry(hass, entry)
    result = await async_get_config_entry_diagnostics(hass, entry)

    dump = json.dumps(result)
    for secret in (EMAIL, PASSWORD, DEVICE, "key-1", "HomeNetwork"):
        assert secret not in dump

    (device,) = result["devices"]
    assert device["has_energy_meter"] is True
    assert device["state"]["temperature"] == 38
    assert device["raw_response"]["Temperature"] == 38
    assert device["raw_response"]["showerTemperature"][1] == {"drop": 2, "temp": 50}
    assert device["raw_response"]["newFeature"] == {
        "mode": "eco",
        "ownerEmail": "**REDACTED**",
    }
    assert result["entry"]["data"] == {
        "email": "**REDACTED**",
        "password": "**REDACTED**",
    }
