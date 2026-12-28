# Plejd Dashboard for hass-plejd

The Devices and Log tabs of the sidebar dashboard from [8408323/ha-plejd](https://github.com/8408323/ha-plejd) (MIT, see LICENSE.ha-plejd),
running on top of [thomasloven/hass-plejd](https://github.com/thomasloven/hass-plejd).
hass-plejd keeps doing all Plejd communication; this integration (`plejd_panel`) only adds the panel.

- Rooms = Home Assistant areas that contain hass-plejd lights (hass-plejd creates them from your Plejd rooms).
- Renaming lights/rooms in the panel changes Home Assistant only, never the Plejd app/cloud.
- Not included: Automations, Log and Settings tabs, Add device, holiday mode, room-group lights.

Install: copy `custom_components/plejd_panel` to `<config>/custom_components/`, restart, add the "Plejd Dashboard" integration.
Update the panel from upstream: `scripts/update.sh vX.Y.Z` (needs git, node 22), then commit.

## Log tab (v0.2.0)
Activity log built only from Home Assistant state changes of hass-plejd lights/switches (30 days, 50 000 entries, own Store).
Sources: a person (HA user), automation, script, or - for changes from outside HA - "Switch or remote (likely)" /
"Plejd scene (likely)" / "Plejd motion sensor (likely)" when hass-plejd's event/motion entity fired within 3 s before,
otherwise "Outside Home Assistant". Plejd schedules and app-vs-wall-switch cannot be told apart (hass-plejd has no mesh
knowledge). Night watch alerts work as in ha-plejd.

## Schedules (v0.4.0)
The Log names the cause as "Plejd schedule: <name> (on / off / night mode start / night mode end)".
"off" needs the [plejd_schedule_off](https://github.com/Phiplex/hass-plejd-schedule-off) add-on. A schedule is
recognised as one once it has turned off at least once. Night mode is recognised by Plejd's "<schedule> Nattläge" scene.

## Timing (v0.4.1)
Lamps report back one by one, so a cause is credited for up to 15 s (lamps in the scene), 12 s (scene lamps unknown)
or 10 s (motion, same room). Such entries show the time of the cause.

## Scene check (v0.5.0)
20 s after a Plejd scene or schedule, the Log compares each of its lamps (on/off; dim level too from v0.5.3) with the
site data and adds a line "check: N of M as expected", naming the lamps that differ. It uses the state Home
Assistant has, so it is not proof that each lamp sent a new report. Not checked: single presses and motion.

## Restarts (v0.5.1)
For 60 s after start-up or a lamp reconnecting, changes with no known cause are not logged (or alerted by Night
watch), because they are normally the lamps' real states arriving.

## Check time (v0.5.2)
The check line is placed at the last on/off or level change among the checked lamps (the time the check ran if
none changed), and names when the scene or schedule ran.

## Dim level check (v0.5.3)
A dimmable lamp that should be on must also be within 3 of 255 (about 1%) of the level stored in the scene. A lamp
changed by someone, or still fading, 20 s after the command is listed as different. Lamps that can't be dimmed are
checked for on/off only.

## No-motion timers (v0.6.0)
A dim or off with no other known cause is labelled "No motion: <sensor>" when it fits the lamp's Plejd timer
(delay, dimmed warning time and level, from the site data), counted from the last motion seen by a Plejd motion
sensor in the same room. Home Assistant must have seen that motion. Sensors outside Plejd are not covered.

## Motion labels (v0.6.1)
"Motion: Plejd <sensor> (likely)" and "No motion: Plejd <sensor>". "Plejd" is the default system name; a source
with a `system` value shows that instead. Older log rows get the new wording too.

## Sensor links (v0.7.0)
A Plejd motion sensor is matched to the lamps that list its mesh address in the site data's `outputGroups`, in any
room. If no lamp lists it, the lamps in its room are used as before. "No motion" now also says "(likely)".
