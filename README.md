# Dolphin for Home Assistant

[Home Assistant](https://www.home-assistant.io/) integration for the
[Dolphin](https://www.dolphinboiler.com) smart water heater controller.

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://hacs.xyz/)

This is a maintained continuation of
[0xAlon/dolphin](https://github.com/0xAlon/dolphin) by Alon Teplitsky, rewritten
for current Home Assistant. Existing installations are migrated automatically;
see [Upgrading from the original integration](#upgrading-from-the-original-integration).

## What you get

One device per Dolphin controller, named after its nickname in the Dolphin app.

| Entity | Type | Notes |
| --- | --- | --- |
| *(device name)* | Climate | Water temperature, target temperature, on/off, and whether the element is heating or idle. |
| Water temperature | Sensor | For graphs and long-term statistics. |
| Showers available | Sensor | How many showers the current water temperature allows. The `shower_temperatures` attribute holds the controller's own table, which changes with the season. |
| Time to target temperature | Sensor | Minutes left while heating. With Dolphin Plus this is the controller's own finish time (also in the `finish_time` attribute); otherwise it is estimated from a heating rate learned from your boiler. |
| Current | Sensor | Heating current. Dolphin Plus only. |
| Power | Sensor | Heating power as measured by the controller. Dolphin Plus only. |
| Energy | Sensor | The controller's energy meter in kWh, ready for the Energy dashboard. Dolphin Plus only. |
| 1 shower, 2 showers, … | Switch | Heats just enough water for that many showers. The `temperature` attribute is the water temperature it heats to. |
| Fixed temperature | Switch | Keeps the water at the target temperature. |
| Sabbath mode | Switch | |
| Showers today | Sensor | Optional and experimental, see [Options](#options). |

### Dolphin Plus

Accounts with Dolphin Plus (a controller with an energy meter) get the Current,
Power and Energy sensors and the controller's own finish time. They are detected
automatically; nothing has to be configured. Without Dolphin Plus those sensors
are simply not created and everything else works the same.

### Action: `dolphin.heat_for_showers`

Heats just enough water for a number of showers, using the controller's current
temperature table. It does nothing when the water is already hot enough, so it
is safe to call from an automation without checking first.

```yaml
action: dolphin.heat_for_showers
target:
  entity_id: climate.dolphin
data:
  showers: 2
```

### Behaviour worth knowing

- Turning the climate entity on without a temperature heats the whole tank
  (71 °C). Set a temperature, use a shower switch or call the action to heat less.
- Setting a target at or below the water temperature stops the boiler instead
  of heating.
- While Sabbath mode is on, heating commands are refused with a clear message.
  The entities stay available, so the water temperature keeps being recorded.
- Shower switches and the action are refused while fixed temperature mode is on.
- If the Dolphin cloud does not answer, the last values are kept for three
  polls. After that the entities become unavailable instead of showing old data.
- If the password is changed in the Dolphin app, Home Assistant asks for the new
  one. Nothing has to be removed or added again.

## Installation

### HACS

1. In HACS, open the menu and choose **Custom repositories**.
2. Add `https://github.com/YossiKon/dolphin` with the type **Integration**.
3. Download **Dolphin** and restart Home Assistant.

### Manual

Copy the `custom_components/dolphin` folder into the `custom_components` folder
of your Home Assistant configuration and restart Home Assistant.

## Setup

Go to **Settings → Devices & services → Add integration**, search for
**Dolphin** and sign in with the e-mail address and password of your Dolphin
app account.

## Options

**Settings → Devices & services → Dolphin → Configure**

| Option | Default | Notes |
| --- | --- | --- |
| Mains voltage | 230 V | Only used for controllers that report current but not power: power and energy are then calculated with this voltage. |
| Update interval | 30 s | How often the Dolphin cloud is asked for new data. |
| Showers today sensor | off | Counts today's showers. It uses the interface of the Dolphin mobile app instead of the Home Assistant one, so it may stop working when the app changes. If that interface refuses the login, the sensor turns itself off until the integration is reloaded. |

## Upgrading from the original integration

Replace the files (through HACS or manually) and restart. On the first start:

- The saved account is converted, there is no need to sign in again.
- Existing entities keep their entity IDs, names, history and dashboard cards.
- Dead duplicate entities are removed. The original integration created one
  every time an entity was renamed.

What changes:

- Shower switches are called "1 shower", "2 showers", … The temperature moved
  from the name to the `temperature` attribute, because it changes with the season.
- Shower switches now show the real state, including heating that was started in
  the Dolphin app, and stay available while the boiler heats.
- `climate.turn_off` on a boiler that is already off does nothing. The original
  integration switched the boiler **on** at 71 °C in that case.
- New sensors appear: water temperature, showers available, time to target
  temperature, power and energy.

## Troubleshooting

**Settings → Devices & services → Dolphin → ⋮ → Download diagnostics** creates a
file with the integration's state and the last raw answer of the Dolphin cloud.
E-mail address, password, keys and device identifiers are removed. Attach it
when you open an issue.

## Privacy and security

- The integration talks only to `api.dolphinboiler.com`, over HTTPS with
  certificate verification, and has no third-party dependencies.
- The password is stored in Home Assistant's configuration storage, as for any
  cloud integration that signs in with a password. It is needed to get a new API
  key when the cloud retires the old one. It is never written to the log.
- This is a cloud integration: the controller has no local interface, so it
  needs an internet connection.

## Development

```shell
pip install -r requirements_test.txt
pytest
```

The tests run a real Home Assistant against a fake Dolphin cloud. They pass on
Home Assistant 2026.2, 2026.10 and 2026.12.

## Credits

Originally developed by [Alon Teplitsky](https://www.linkedin.com/in/alon-teplitsky/).
Released under the MIT license.
