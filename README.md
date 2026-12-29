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

## Triggers from outside Plejd (v0.8.0)
The action `plejd_panel.trigger` tells the Log what set off a change, for anything that isn't a Plejd button, motion
sensor or scene: a sensor in another system (HomeKit), or any sensor used by a Home Assistant automation. It
switches nothing.

```yaml
- action: plejd_panel.trigger
  continue_on_error: true   # a mistake here must not stop the rest of the automation
  data:
    name: Motion Hall       # required
    system: Eve
    kind: motion            # motion, light_level, wind or other (default)
    lights:                 # hass-plejd lights/switches, and/or scene: a Plejd scene entity
      - light.example
    # value: "12 lx"
    # state: "off"          # only explain changes to off (motion means "on")
```

- The call and the lamp's report may arrive in either order, up to 10 s apart (15 s with a scene).
- A change with no known cause gets the trigger as its cause. An automation, script, scene or schedule keeps its
  name and gets the trigger added. Button presses, Plejd sensors and people are left alone.
- A lamp that doesn't change gets no row. Call the action on every detection anyway: a later dim or off that fits
  the lamp's Plejd motion timer, counted from the last call, is labelled with the trigger. This assumes that each
  detection restarts the timer.
- A night watch alert already sent for a change is not corrected.

## Schedule fade time (v0.9.0)
- A schedule is named "Plejd schedule" from its first run, read from the site data.
- With a fade time (dimtid), the check runs when the fade time plus 20 s has passed, both at on and at off.
- Each dimmable lamp gets its on/off row and one dim row, updated during the fade.
- Settings > Devices & services > Plejd Dashboard > Configure > "Schedule fade: log only the end result" gives one
  row per lamp instead, written when the fade time is over. Night watch still alerts when the lamp goes on.
- A lamp leaves the fade, and the check, when Home Assistant, a motion sensor or `plejd_panel.trigger` changes it,
  when it is switched against the fade, or when a button press comes with an on/off change or a level moving away
  from the target. A change in the same direction as the fade, from the Plejd app for example, can't be told apart from the fade.
- A Home Assistant restart during a fade loses that fade's check.
- Site data is read when hass-plejd starts: reload it after changing a schedule in the Plejd app.
