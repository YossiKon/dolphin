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
| Cloud connection | Binary sensor | Diagnostic. Turns off with the first failed poll, and its `problem` attribute says why: `controller_offline` (the cloud is up but the controller does not answer it), `cloud_unreachable` or `unexpected_response`. Use it to get notified about an outage. |
| Schedule … | Switch | Optional and experimental, see [Schedules](#schedules). |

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

### Schedules

Turn on **Schedules** in the [options](#options) to manage the schedules of the
Dolphin app from Home Assistant:

- Every schedule gets a switch that enables or disables it. The switch is named
  after the schedule's label, or its time when it has none, and its attributes
  show the time, days and what it heats to. Schedules created or deleted in the
  app appear and disappear in Home Assistant within five minutes.
- Fixed temperature schedules (keep a temperature during a time window) get
  their own switches, and the **Fixed temperature schedules** switch selects
  which of the two kinds the controller runs.
- Five actions create, change and delete schedules:

```yaml
# Heat for 2 showers at 06:30 on school days. Without days it runs one time.
action: dolphin.create_schedule
target:
  entity_id: climate.dolphin
data:
  time: "06:30"
  days: [sun, mon, tue, wed, thu]
  showers: 2          # or temperature: 50
  label: Morning
```

```yaml
# Only what is given changes.
action: dolphin.update_schedule
target:
  entity_id: switch.dolphin_schedule_morning
data:
  time: "06:45"
```

The Dolphin cloud replaces a schedule when it is changed: the schedule gets a
new ID and is enabled again. The integration hides that. The switch keeps its
entity ID, so automations and dashboards keep working, and a schedule that was
disabled is disabled again right after the change.

`dolphin.create_fixed_schedule` and `dolphin.update_fixed_schedule` take
`begin_time`, `end_time`, `temperature`, `days`, `trigger_threshold`, `preheat`
and `label`. `dolphin.delete_schedule` deletes either kind.
The cloud may store another temperature than the one it was given (on the
author's controller 20 °C became 41 °C). The switch always shows what the cloud
stored.

With schedules turned on, the Sabbath mode switch also follows the Dolphin app:
a change made there shows in Home Assistant within five minutes. Without it,
controllers that do not report Sabbath mode in their state show what Home
Assistant last set.

Schedules are not part of the interface Dolphin offers to Home Assistant. They
use the interface of the Dolphin mobile app, which is undocumented and may
change without notice, so this feature is off by default. If that interface
refuses the login, schedules turn themselves off until the integration is
reloaded; the boiler itself keeps working.

### Behaviour worth knowing

- Turning the climate entity on without a temperature heats the whole tank
  (71 °C). Set a temperature, use a shower switch or call the action to heat less.
- Setting a target at or below the water temperature stops the boiler instead
  of heating.
- While Sabbath mode is on, heating commands are refused with a clear message.
  The entities stay available. If a controller answers nothing at all during
  Sabbath mode, the Sabbath switch stays usable and the measurements show as
  unknown instead of a stale value.
- Shower switches and the action are refused while fixed temperature mode is on.
- If the Dolphin cloud does not answer, the last values are kept for three
  polls. After that the entities become unavailable instead of showing old data.
  The Cloud connection sensor reports the very first failed poll.
- When the cloud is up but the controller does not answer it (the cloud calls
  this `cell_timeout` or `wifi_timeout`), commands fail with a message that says
  so. Check the controller's power and network connection.
- With several controllers on one account, one that stops answering does not
  affect the others.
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
| Schedules | off | Adds the schedule switches and actions, see [Schedules](#schedules). Experimental. |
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

Version 2.2 builds on work in other forks of the original integration:

- [Eliyah Weinberg](https://github.com/eliyahweinberg/Dolphin-Boiler) worked out
  the schedule interface of the Dolphin mobile app, and had the idea of a
  connectivity sensor.
- [Franck Nijhof](https://github.com/frenck/dolphin) added the brand images.
- [gilkomi](https://github.com/gilkomi/dolphin), [orinaor](https://github.com/orinaor/dolphin)
  and [NadavK](https://github.com/NadavK/dolphin) documented how the cloud
  behaves in Sabbath mode and when a controller is offline.

Released under the MIT license.
