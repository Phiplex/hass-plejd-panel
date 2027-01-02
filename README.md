# Plejd Dashboard for hass-plejd

The Devices and Log tabs of the sidebar dashboard from [8408323/ha-plejd](https://github.com/8408323/ha-plejd)
(MIT, see LICENSE.ha-plejd), running on top of [thomasloven/hass-plejd](https://github.com/thomasloven/hass-plejd).
hass-plejd does all Plejd communication; this integration (`plejd_panel`) adds the panel and the Log.

Install: HACS custom repository, or copy `custom_components/plejd_panel` to `<config>/custom_components/`.
Restart, add the "Plejd Dashboard" integration.

**[GUIDE.md](GUIDE.md)** explains how the panel works in detail: the Log's sources and how a cause is decided,
buttons, motion, scenes and fade, the trigger action, mesh messages, storage, timing values and limits.

## Devices tab
Rooms are the Home Assistant areas that contain hass-plejd lights. Control lights, pick lamp symbols, order and size
the room cards, rename. Renaming changes Home Assistant only, never the Plejd app.

## Log tab
Every on/off and dim of a Plejd light or switch (and alarm panels), kept 30 days (at most 50 000 rows), with where
it came from:

| Source | How it is known |
| --- | --- |
| A person, automation, script | Home Assistant's own record |
| Switch or remote (likely) | A button press (for switches also the release) within 3 s (longer for the button's own lamps), see below |
| Plejd scene / schedule (on, off, night mode start, night mode end) | The scene event and the site data |
| Motion / No motion (likely) | A Plejd motion sensor, and the lamp's timer in the site data |
| A trigger from outside Plejd | The `plejd_panel.trigger` action |
| Outside Home Assistant | Nothing above fits (Plejd app, a lamp's own switch) |

- **Input types** (the input's button setting in the Plejd app):
  spring push button: the press (or the release, if the press message was missed); standard switch: press and release; on/off switch: press explains "on",
  release explains "off".
  A button message arriving just after the change (within 0.3 s) is matched too.
- **Which lamps a button can explain:** those listening to its group in the site data, and no others. Their change
  must match the on/off order the button sent. A lamp that reports late still counts, up to 30 s, if no scene or
  other order to it came in between. A button without such a link can explain any lamp, within 3 s.
- **Mesh messages:** an "Outside Home Assistant" row can be tapped to show what was heard on the mesh from 20 s
  before to 2 s after, in words and as raw bytes. Lines about that lamp are highlighted. Other lamps' level reports
  and the clock are left out. Only rows logged from 1.2.0 on have them. Listening only: nothing is sent.
  Tap a message to see it byte by byte, with bit values where a byte is read in bits.
- **Scene check:** 20 s after a scene or schedule (plus its fade time) a row says "check: N of M as expected" and
  names lamps that differ, in on/off and dim level.
- **Fade time (dimtid):** dimmable lamps get their on/off row and one dim row. Configure > "Schedule fade: log only
  the end result" gives one row per lamp instead.
- **Night watch:** notifications for lights going on (and alarm changes) inside a time window.
- "Off" from a schedule needs [plejd_schedule_off](https://github.com/Phiplex/hass-plejd-schedule-off).
- For 60 s after start-up or a lamp reconnecting, unexplained changes are not logged.
- Site data is read when hass-plejd starts: reload it after changes in the Plejd app.

## Action `plejd_panel.trigger`
Tells the Log what set off a change, for anything that isn't a Plejd button, motion sensor or scene. It switches
nothing.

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

The call and the lamp's report may arrive in either order, up to 10 s apart (15 s with a scene).

## Code
| File | Contents |
| --- | --- |
| `activity.py` | Listens to Home Assistant and turns changes into rows |
| `causes.py` | Why a lamp changed |
| `scenes.py` | Scene and schedule names, check, fade |
| `journal.py` | Rows: building, dim merging, storage |
| `mesh.py` | Keeps the mesh messages hass-plejd receives, for the rows and the button crediting |
| `plejd_words.py` | What the mesh messages mean and who is who on the mesh. **Shared:** the identical file is in [pyplejd-ble-log](https://github.com/Phiplex/pyplejd-ble-log), so both explain a message the same way; change it there first |
| `site.py` | Reads hass-plejd's site data for scenes, schedules, timers and buttons |
| `nightwatch.py` | Alerts |
| `api.py` | The action and websocket commands |
| `lamps.py`, `const.py` | Helpers, timing values |
| `room_ws.py`, `panel.py` | Devices tab, sidebar entry |

`www/panel.js` is built from `frontend/` (ha-plejd's dashboard with plejd_panel's changes); see `frontend/README.md`.

Tests: `pip install -r requirements_test.txt && pytest`

## Versions
- **2.2.0** The Log's filters are remembered in the browser until changed; **Reset filters** brings back the
  defaults.
- **2.1.0** An opened "Outside Home Assistant" row has **Show in Plejd BLE log**, when
  [pyplejd-ble-log](https://github.com/Phiplex/pyplejd-ble-log) 3.1.0 or later is installed: it opens that page at the
  time of the lamp's report.
- **2.0.0** The code is tidied without changing how the Log decides where a change came from.
  - The mesh messages of an "Outside Home Assistant" row are explained by the same file as in pyplejd-ble-log, so both
    say the same: more message kinds have names (clock, ask for buttons, thermostat, and the guesses marked "not
    confirmed"), all message types are labelled, sensors, buttons and gateways are named, a scene's byte view lists
    its outputs, and groups say "outputs" instead of "lights".
  - The dashboard's source is in the repository (`frontend/`). The rebuilt dashboard was checked against 1.3.5's
    in a browser, step by step, and shows the same.
  - Renaming a room that does not exist gives a clear error message.
- **1.3.5** Motion is read from the sensor's own message, also when Home Assistant already shows motion. A lamp may
  report up to 15 s after it (was 10 s). The last motion is remembered across a restart, so No motion still works.
- **1.3.4** A spring push button's release without a press counts as a press whose message was lost.
- **1.3.3** Names in the mesh messages include the room.
- **1.3.2** The full level is shown inside the byte drawing, under the two level bytes. The drawing is used
  whenever it fits the screen. `0x002b` and replies to read requests are labelled. "0x" no longer shows as "0×".
- **1.3.1** Clearer names for the two level bytes, and the full level in the byte view.
- **1.3.0** Tap a mesh message to see what each byte means. Sensor reports name the sensor.
- **1.2.0** A button press explains only the lamps it controls, also when they report late. "Outside Home Assistant"
  rows open to show the mesh messages around them in words.
- **1.0.1** A 1 min timer started by `plejd_panel.trigger` may switch off up to 30 s late and still shows No motion
  (measured 16-21 s late). Other timers keep the 15 s margin.
- **1.0.0** Code restructured into small modules. A fade that ends at the level its dim row began shows that level.
  A level reported right after switch-on keeps the switch-on's source. End-only mode keeps the fade's result when
  something cuts the fade short. The Log tab refreshes every minute.
- **0.9.0** Schedule fade time; schedules named from the site data.
- **0.8.0** `plejd_panel.trigger`.
- **0.6.0–0.7.0** No-motion timers; sensors matched to their lamps.
- **0.4.0–0.5.3** Schedule names, scene check, quiet period after restarts.
- **0.2.0** Log tab.
