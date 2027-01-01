"""Names, storage keys and timing values shared by the integration."""

from __future__ import annotations

from datetime import timedelta

DOMAIN = "plejd_panel"
HASS_PLEJD_DOMAIN = "plejd"  # thomasloven/hass-plejd

# Options
CONF_FADE_END_ONLY = "fade_end_only"  # a schedule fade gives one row per lamp, with the end result

DATA_ACTIVITY = f"{DOMAIN}_activity"

# How an input is set up in the Plejd app (inputSettings.buttonType; "Knappinställning" in Swedish).
# Anything else is treated as a spring push button: only the press switches.
BUTTON_TOGGLE = "Toggle"  # switch without fixed positions: every flip (press and release) toggles
BUTTON_ON_OFF = "WatchDog"  # switch with fixed positions: press is on, release is off

# The longest a spring push button is expected to be held. A later release belongs to a press that was not seen.
HELD_MAX = 30.0

# Log storage
RETENTION = timedelta(days=30)
MAX_ENTRIES = 50000

# How long after something happened a lamp change is still credited to it (seconds).
# Lamps report their new state one by one over the mesh, so the reports after one command can be spread out.
TRIGGER_WINDOW = 3.0  # button press
# The switching command can reach Home Assistant before the button message that belongs to it (seen: 0.1 s).
LATE_BUTTON_WINDOW = 0.3
# A press on a button whose lamps are known from the site data. A lamp's report can be much later than the order
# (seen: 19 s), so such a lamp keeps the credit this long, if its change matches the order on the mesh.
LINKED_BUTTON_WINDOW = 30.0
# Mesh messages kept with an "Outside Home Assistant" row (seconds before and after the change).
MESH_BEFORE = 20.0
MESH_AFTER = 2.0
MESH_MAX = 30  # messages per row
MESH_KEEP = 60.0  # how long a message is held in memory
MESH_ORDER_EARLY = 0.5  # an order can arrive this long before the button message it belongs to
SCENE_WINDOW = 15.0  # lamps that are known to be in the scene or schedule
UNKNOWN_SCENE_WINDOW = 12.0  # the scene's lamps are not known
MOTION_WINDOW = 15.0  # lamps of the motion sensor (seen: a lamp's report 11 s after the sensor's message)
# The last motion is forgotten after this long; no Plejd timer is close to it.
MOTION_KEEP = timedelta(hours=24)
# How far a plejd_panel.trigger call and a lamp's report may be apart, in either order. A system outside Home
# Assistant (HomeKit) switches the lamp and tells us by separate routes, so either one can arrive first.
CAUSE_WINDOW = 10.0

DIM_SETTLE = 3.0  # a dim is finished once the level has stayed put this long
CHECK_DELAY = 20.0  # seconds after a scene or schedule (and its fade) before the lamps are compared with the site data
LEVEL_TOLERANCE = 3  # how far (of 255) a lamp's level may be from the expected one and still count
# pyplejd keeps a motion sensor "on" this long after its last motion report.
MOTION_COOLDOWN = timedelta(seconds=75)
NO_MOTION_TOLERANCE = 15.0  # how far (seconds) a change may be from a lamp's no-motion timer and still match it
# Measured: a 1 min timer started from outside Plejd switches off 16-21 s late; 2 and 3 min timers 1-5 s.
SHORT_TIMER = 60  # seconds
SHORT_TIMER_LATE = 30.0  # how late (seconds) a change may be for such a timer started by plejd_panel.trigger
# hass-plejd shows a lamp as off as soon as it connects; the real state arrives afterwards.
CONNECT_SETTLE = 60.0
# An event entity restores its last event after a restart or reconnect; older timestamps are not news.
MAX_EVENT_AGE = timedelta(seconds=30)
# Plejd's hidden scene for a schedule's night mode is named "<schedule> Nattläge".
NIGHT_SUFFIX = " Nattläge"
NIGHT_MAX = timedelta(hours=24)

LAMP_DOMAINS = ("light", "switch")
IGNORED_STATES = ("unavailable", "unknown")
