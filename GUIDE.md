# Plejd panel: guide

How the Plejd dashboard ([hass-plejd-panel](https://github.com/Phiplex/hass-plejd-panel), integration `plejd_panel`)
works, as of version 2.2.0. Examples with names come from one Plejd installation; yours will differ.

## 1. What it is

A sidebar page, **Plejd**, with two tabs, on top of [hass-plejd](https://github.com/thomasloven/hass-plejd):

| Tab | What it does |
|---|---|
| **Devices** | Rooms with their lights: on/off, brightness, colour temperature, lamp symbols, card order and size, renaming |
| **Log** | Every on/off and dim of a hass-plejd light or switch (and alarm panels), with **where it came from** |

- hass-plejd does all Plejd communication. The panel never switches a lamp while it logs; only the Devices tab and
  "Turn everything off" send commands, through Home Assistant.
- Renaming changes Home Assistant only, never the Plejd app.
- Do not install ha-plejd as well: it uses the same domain `plejd` and would clash.

## 2. What the panel reads

| Input | Comes from | Used for |
|---|---|---|
| State changes of lights, switches, alarm panels | Home Assistant | A row in the Log |
| Button and scene events (`press`, `release`, `activated`, `deactivated`) | hass-plejd's event entities | Causes |
| Automation, script and action calls | Home Assistant | Who did it |
| The mesh messages hass-plejd receives | hass-plejd's message handler, copied read-only | Which lamps a button's order reached, motion, and the messages shown on "Outside Home Assistant" rows |
| Site data (scenes, schedules, timers, buttons, addresses) | hass-plejd's copy of the Plejd cloud data | What a scene, schedule or timer should do, and who is who on the mesh |

- The site data says what **should** happen; the state changes and messages say what **did** happen.
- hass-plejd fetches the site data when it starts or reloads. After a change in the Plejd app, reload hass-plejd.
- An event older than 30 s is ignored: Home Assistant restores the last one after a restart.
- The panel sees every received mesh message except read requests (pyplejd does not pass those on). It sees nothing
  Home Assistant sends. For everything, use [pyplejd-ble-log](https://github.com/Phiplex/pyplejd-ble-log).

## 3. The Log's sources

| The Log says | How it is known |
|---|---|
| *Name* via Home Assistant, Automation: *name*, Script: *name* | Home Assistant's own record (a fact) |
| Switch or remote: *name* (likely) | A button press or release, see section 4 |
| Plejd scene: *name* | The scene's event, and its lamps from the site data |
| Plejd schedule: *name* (on / off / night mode start / night mode end) | The scene's event and the site data |
| Motion: Plejd *sensor* (likely) | The motion sensor's own mesh message, see section 5 |
| No motion: Plejd *sensor* (likely) | The lamp's no-motion timer in the site data, counted from the last motion |
| Motion / Light level / Wind / Trigger: *system name* (likely) | A `plejd_panel.trigger` call, see section 7 |
| Plejd timer after *system name* (likely) | A lamp's timer, counted from a trigger call |
| Changed by *name* | An alarm panel's own integration |
| Outside Home Assistant | Nothing above fits: the Plejd app, Google Home, a lamp's own switch, or a message that was missed |

"(likely)" means the cause is worked out from timing and the site data, not reported as a fact.

### How the cause is decided

The first rule that fits wins.

| Order | Evidence | Label |
|---|---|---|
| 1 | Home Assistant's context, but a Plejd report came after Home Assistant's command | The Plejd report's label |
| 2 | Home Assistant's context: automation, script or person | Automation / Script / *Name* via Home Assistant |
| 3 | A scene started from Home Assistant in the last 6 s | Whoever started that scene |
| 4 | The newest Plejd report that fits the lamp and the change (buttons and scenes before motion) | Switch or remote / Plejd scene / Plejd schedule / Motion |
| 5 | Nothing | Outside Home Assistant |

Then two additions:

- A recent `plejd_panel.trigger` call for the lamp replaces "Outside Home Assistant", or is added to an automation,
  script, scene or schedule ("Plejd scene: X · Wind: Netatmo Vind"). It never overrides a button, a Plejd sensor or a
  person.
- An otherwise unexplained off or dim that fits the lamp's no-motion timer gets "No motion" (section 5).

Each report is used once per lamp: a second change of the same lamp needs another explanation. One exception (soft
start): a level reported within 3 s after the lamp went on keeps the source that turned it on.

A button pressed up to 3 s before a scene is added to the scene's name, such as "Bad - Off, TakLampan 1 pressed".

## 4. Buttons

### Input types

The input's button setting in the Plejd app decides what a press and a release can explain.

| Setting | Press explains | Release explains |
|---|---|---|
| Spring push button | Any change | Nothing; but a release without a press in the last 30 s counts as the press (its message was lost): "(press message missed)" |
| Standard switch (toggle) | Any change | Any change |
| On/off switch | On | Off |

### Which lamps a press can explain

- **The button's own lamps**, when the site data links the button's group address to outputs: only those lamps, and
  the change must match the on/off order the button sent on the mesh. A lamp may report up to 30 s later and still
  count, if no scene or other order to that lamp came in between (reports after one order can be spread out: 19 s has
  been seen).
- **A button without such a link** can explain any lamp, within 3 s.
- A button message that arrives just after the change (within 0.3 s) is matched too.

## 5. Motion

- **Motion** comes from the sensor's own mesh message (a sensor data message whose source is motion). It counts also
  when Home Assistant already shows motion, so every movement is seen.
- Home Assistant's motion on/off is used only when no message from that sensor was heard in the last 90 s.
- A motion can explain a lamp switching **on**, within 15 s, for the lamps linked to the sensor in the site data (or,
  without a link, the lamps in the sensor's room; if neither is known, any lamp within 3 s). Repeated motion while the lamp is already on explains nothing
  more: a dim then has another cause.
- **No motion:** a lamp's timer (timeout, plus warning time at the warning level) counted from the last motion. A dim
  to the warning level or an off within 15 s of the timer gets "No motion". While a linked sensor still sees motion,
  no timer label is given.
- The last motion is remembered across a restart (for 24 hours), so "No motion" still works after one.
- pyplejd keeps a motion sensor "on" 75 s after its last motion.

## 6. Scenes, schedules, checks and fade

### Naming

| If | The Log says |
|---|---|
| The scene's name ends in " Nattläge" | Plejd schedule: *name* (night mode start) |
| The main scene comes back within 24 h of that | Plejd schedule: *name* (night mode end) |
| The site data marks the scene as a schedule's | Plejd schedule: *name* (on) |
| It has turned off before (backup rule) | Plejd schedule: *name* (on) |
| A `deactivated` event | Plejd schedule: *name* (off) |
| Otherwise | Plejd scene: *name* |

A schedule turning off needs [plejd_schedule_off](https://github.com/Phiplex/hass-plejd-schedule-off).

A scene or schedule explains its own lamps for 15 s (any lamp for 12 s when its lamps are not known).

### The check

- 20 s after a scene or schedule (plus its fade time) a row says "check: N of M as expected" and names the lamps that
  differ.
- It compares on/off, and the level (within 3 of 255) for lamps that should be on and can dim.
- A newer scene or schedule takes over the lamps they share.

### Fade (dimtid)

| Configure > "Schedule fade: log only the end result" | Rows for a dimmable lamp |
|---|---|
| Off (default) | The on or off row, plus one dim row that grows as the lamp reports |
| On | One row with the end result, when the fade is over or cut short |

A fade that ends where its dim row began shows the level ("on · 90%") instead of "dimmed 90% → 90%".

A lamp leaves the fade (and the check) when something else takes over: a Home Assistant command, automation or HA
scene, a `plejd_panel.trigger` call naming it, motion from a linked sensor, switching against the fade, or a button
press together with a switch or a level moving away from the target.

## 7. The action `plejd_panel.trigger`

Tells the Log what set off a change when it isn't a Plejd button, sensor or scene, such as a HomeKit sensor. It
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

- The call and the lamp's report may come in either order, up to 10 s apart (15 s with a scene).
- Each call is also the start of the lamp's Plejd timer: a later dim or off that fits it gets "Plejd timer after …"
  (or "No motion" for `kind: motion`). A 1-minute timer may be up to 30 s late; others 15 s.

## 8. Mesh messages on "Outside Home Assistant" rows

- Such a row keeps the mesh messages from 20 s before to 2 s after the change, at most 30. Other lamps' level reports,
  the clock and "ask for buttons" are left out.
- Tap the row (▸) to see them in words, with the time from the change. Lines about that lamp are highlighted.
- Tap a message to see it byte by byte, with bit values where a byte is read in bits.
- **Show in Plejd BLE log ↗** at the bottom opens [pyplejd-ble-log](https://github.com/Phiplex/pyplejd-ble-log) at
  the lamp's own report: every message from 20 s before to 20 s after, which can be widened or narrowed there. There,
  **Note here** on a message writes down what caused the change. The button shows only when pyplejd-ble-log is
  installed.
- What the messages mean comes from `plejd_words.py`, the same file as in
  [pyplejd-ble-log](https://github.com/Phiplex/pyplejd-ble-log), so both explain a message the same way.

## 9. The Devices tab

- A room is a Home Assistant area that contains hass-plejd lights (hass-plejd puts each device in its Plejd room).
- Control lights, pick lamp symbols, order and size the room cards, and rename lights and rooms (in Home Assistant).
- "Turn everything off" turns off every hass-plejd light.

## 10. Night watch

- A notification when a light turns on (and, if chosen, when the alarm changes) inside a time window, 23:00–06:00 by
  default. Set up in the Log tab.
- Off by default. Automations, scripts and Plejd schedules are planned, so they don't alert unless ticked.
- Sent to the chosen notify services and, by default, as a Home Assistant notification.

## 11. Storage

| In `/config/.storage/` | Content |
|---|---|
| `plejd_panel.activity.<entry>` | Log rows: 30 days, at most 50,000, saved 10 s after a change |
| `plejd_panel.activity_alerts.<entry>` | Night watch settings |
| `plejd_panel.motion.<entry>` | The last motion per sensor or trigger, for "No motion" after a restart |
| `plejd_panel.light_styles` | Lamp symbols |
| `plejd_panel.room_layout` | Room card order and size |

Pending checks and fades are kept in memory only: a restart during a fade loses its check.

## 12. Timing values

From `const.py`.

| Value | Meaning |
|---|---|
| 3 s | A button press as cause (buttons without known lamps); soft start; dim steps closer than this share a row |
| 0.3 s | A button message just after the change |
| 30 s | A button's own lamps that report late; the longest a spring push button is held |
| 15 s / 12 s | A scene or schedule as cause (lamps known / not known) |
| 15 s | Motion as cause |
| 10 s | A trigger call and a report apart (15 s with a scene) |
| 20 s | Wait before the check, added to any fade time |
| 3 of 255 | Allowed level difference in the check |
| 75 s | pyplejd's motion hold time |
| 15 s | Allowed difference from a lamp's timer (30 s late for a 1-minute trigger timer) |
| 24 h | The last motion is remembered; the longest night mode |
| 60 s | Quiet period after start-up or a lamp reconnecting: unexplained changes are not logged |
| 30 s | Older events are ignored |

## 13. Limits

- A scene started from Home Assistant can be credited with any lamp that changes in the next 6 s.
- A button without known lamps can be credited with any lamp that changes within 3 s.
- The Plejd app, Google Home and a lamp's own switch all show as "Outside Home Assistant".
- During a fade, a change in the same direction from the Plejd app counts as the fade.
- Whether Plejd fades at night mode end is not known; the panel waits the fade time there.
- The whole log is rewritten on each save (at most once every 10 s).

## 14. Settings

| Where | Setting |
|---|---|
| Settings > Devices & services > Plejd Dashboard > Configure | Schedule fade: log only the end result |
| Log tab | Night watch |
| Log tab | The filters (search, period, on/off, dimming, alarm, source, room, only between): remembered in the browser until changed. **Reset filters** brings back the defaults |

## 15. Install or update

1. Install hass-plejd and set it up. Check that the Plejd rooms appear as Areas and that the lights are in them.
2. HACS > menu > Custom repositories: add `https://github.com/Phiplex/hass-plejd-panel`, type Integration (first
   time only). Or copy `custom_components/plejd_panel` into `<config>/custom_components/`.
3. Download or update **Plejd Dashboard (for hass-plejd)** in HACS.
4. Restart Home Assistant.
5. First time: Settings > Devices & services > Add integration > "Plejd Dashboard (for hass-plejd)".
6. Reload the browser page. "Plejd" appears in the sidebar (admin users only).

## 16. The code

| File | Contents |
|---|---|
| `activity.py` | Listens to Home Assistant and turns changes into rows |
| `causes.py` | Why a lamp changed: Home Assistant's context, Plejd reports, triggers, motion timers |
| `scenes.py` | Scene and schedule names, check, fade |
| `journal.py` | Rows: building, dim merging, storage |
| `mesh.py` | Keeps the mesh messages hass-plejd receives |
| `plejd_words.py` | What the messages mean, who is who on the mesh. Shared with pyplejd-ble-log (identical file) |
| `site.py` | Reads the site data for scenes, schedules, timers and buttons |
| `nightwatch.py` | Alerts |
| `api.py` | The trigger action and the Log's commands |
| `room_ws.py`, `panel.py` | Devices tab, sidebar entry |
| `lamps.py`, `const.py` | Helpers, timing values |
| `www/panel.js` | The page, built from `frontend/` (ha-plejd's dashboard with this integration's changes; see `frontend/README.md`) |

The version history is in the [README](README.md).
