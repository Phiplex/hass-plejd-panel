"""Activity log for the dashboard's Log tab, built from Home Assistant's own state changes.

Logs on/off and dimming of hass-plejd lights and switches (and alarm panels), with where each change came
from. Home Assistant's context says when it came from a person, automation or script. For changes from outside
Home Assistant the source is guessed from what Plejd reported just before: a wall-panel button press, a motion
sensor or a scene activation (all "likely"); otherwise it is "outside Home Assistant". The plejd_panel.trigger
action lets anything else (another system, another sensor) say that it set a change off. Kept in its own Store so
the log survives restarts and recorder purges.
"""

from __future__ import annotations

import json
import logging
import time
from collections import OrderedDict, deque
from datetime import UTC, datetime, timedelta
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import CONF_FADE_END_ONLY, DOMAIN, HASS_PLEJD_DOMAIN

_LOGGER = logging.getLogger(__name__)

DATA_ACTIVITY = f"{DOMAIN}_activity"
RETENTION = timedelta(days=30)
MAX_ENTRIES = 50000
DIM_SETTLE = 3.0  # a dim is finished once the level has stayed put this long
# How long after a Plejd button press, motion or scene a light change is credited to it.
TRIGGER_WINDOW = 3.0
# Lamps report their new state one by one over the mesh, so the reports after one command can be spread out.
SCENE_WINDOW = 15.0  # lamps that are known to be in the scene or schedule
UNKNOWN_SCENE_WINDOW = 12.0  # the scene's lamps are not known
MOTION_WINDOW = 10.0  # lamps in the motion sensor's room
# How far a plejd_panel.trigger call and a lamp's report may be apart, in either order. A system outside Home
# Assistant (HomeKit) switches the lamp and tells us by separate routes, so either one can arrive first.
CAUSE_WINDOW = 10.0
TRIGGER_KINDS = ("motion", "light_level", "wind", "other")
# Causes that a trigger is added to rather than replacing: what did the switching, when something else set it off.
_CAUSE_JOINS = ("automation", "script", "plejd_scene", "plejd_schedule")
# pyplejd keeps a motion sensor "on" this long after its last motion report.
MOTION_COOLDOWN = timedelta(seconds=75)
NO_MOTION_TOLERANCE = 15.0  # how far (seconds) a change may be from a lamp's no-motion timer and still match it
# hass-plejd shows a lamp as off as soon as it connects; the real state arrives afterwards.
CONNECT_SETTLE = 60.0
CHECK_DELAY = 20.0  # seconds after a scene or schedule before its lamps are compared with the site data
LEVEL_TOLERANCE = 3  # how far (of 255) a lamp's level may be from the scene's and still count as expected
# An event entity restores its last event after a restart or reconnect; older timestamps are not news.
MAX_EVENT_AGE = timedelta(seconds=30)
# Plejd's hidden scene for a schedule's night mode is named "<schedule> Nattläge".
NIGHT_SUFFIX = " Nattläge"
NIGHT_MAX = timedelta(hours=24)
_TRACKED_DOMAINS = ("light", "switch")
_SCHEDULE_SCENE_TYPES = ("TimeEventScene", "AstroEventScene")
_IGNORED_STATES = ("unavailable", "unknown")
_ALERT_STORE_KEY = f"{DOMAIN}.activity_alerts"
_STORE_KEY = f"{DOMAIN}.activity"
DEFAULT_ALERTS: dict[str, Any] = {
    "enabled": False,
    "start": "23:00",
    "end": "06:00",
    "targets": [],
    "persistent": True,
    "ignore": ["automation", "script", "plejd_schedule"],
    "alarm": False,
}
_RUN_TTL = 24 * 3600
_MAX_CONTEXTS = 5000
_MAX_CALLS = 500
_DATA_RUNS = f"{DOMAIN}_activity_runs"
_DATA_CALLS = f"{DOMAIN}_activity_calls"


class PlejdActivityLog:
    """Listens to state changes and keeps the newest MAX_ENTRIES of them."""

    def __init__(self, hass: HomeAssistant, entry) -> None:
        self.hass = hass
        self._entry = entry
        self._store: Store = Store(hass, 1, f"{_STORE_KEY}.{entry.entry_id}")
        self._alert_store: Store = Store(hass, 1, f"{_ALERT_STORE_KEY}.{entry.entry_id}")
        self.entries: list[dict[str, Any]] = []  # oldest first
        self._runs: OrderedDict[str, tuple[float, dict[str, str]]] = hass.data.setdefault(_DATA_RUNS, OrderedDict())
        self._calls: OrderedDict[str, float] = hass.data.setdefault(_DATA_CALLS, OrderedDict())
        self._can_save = False  # off until the stored log has been read: saving after a failed read would replace it
        self._dims: dict[str, tuple[float, dict[str, Any]]] = {}
        self._triggers: list[dict[str, Any]] = []  # recent Plejd button/motion/scene reports
        self._scene_call: tuple[float, dict[str, Any]] | None = None  # a scene run from HA: when, by whom
        self._nights: dict[str, datetime] = {}  # schedules now in night mode: name -> start
        self.alerts: dict[str, Any] = dict(DEFAULT_ALERTS)
        self._unsubs: list = []
        self._started = 0.0
        self._online: dict[str, float] = {}  # lamps that recently (re)connected: entity_id -> when
        # Plejd sensor or trigger -> (last motion or trigger, or None while a sensor still sees motion;
        # the cause to give a timer's dim or off; linked lamps; room)
        self._motion: dict[Any, tuple[datetime | None, dict[str, Any], set[str] | None, str | None]] = {}
        self._causes: list[dict[str, Any]] = []  # recent plejd_panel.trigger calls
        self._rows: deque[tuple[float, dict[str, Any]]] = deque(maxlen=500)  # newest rows, for late triggers
        self._checks: list[dict[str, Any]] = []  # scenes and schedules waiting to be verified
        self._fades: dict[str, dict[str, Any]] = {}  # lamps now fading under a schedule: entity_id -> fade

    async def async_load(self) -> None:
        self.entries = list((await self._store.async_load() or {}).get("entries", []))[-MAX_ENTRIES:]
        self._can_save = True
        self.prune()
        self.alerts = {**DEFAULT_ALERTS, **(await self._alert_store.async_load() or {})}

    async def async_set_alerts(self, alerts: dict[str, Any]) -> None:
        self.alerts = {**DEFAULT_ALERTS, **alerts}
        await self._alert_store.async_save(self.alerts)

    @callback
    def async_start(self) -> None:
        bus = self.hass.bus
        self._started = time.monotonic()
        self._unsubs = [
            bus.async_listen("state_changed", self._on_state_changed),
            bus.async_listen("automation_triggered", self._on_run),
            bus.async_listen("script_started", self._on_run),
            bus.async_listen("call_service", self._on_call_service),
        ]

    async def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs = []
        for check in self._checks:
            check["cancel"]()
            self._end_fades(check)
        self._checks = []
        if self._can_save:
            await self._store.async_save({"entries": self.entries})

    # ---- where a change came from -------------------------------------------------------------

    @callback
    def _on_run(self, event) -> None:
        kind = "automation" if event.event_type == "automation_triggered" else "script"
        if event.context.id in self._runs:
            return  # a script called by an automation keeps the automation as its source
        now = time.monotonic()
        self._runs[event.context.id] = (
            now,
            {
                "kind": kind,
                "name": event.data.get("name") or event.data.get("entity_id", ""),
                "entity_id": event.data.get("entity_id", ""),
                **({"trigger": event.data["source"]} if event.data.get("source") else {}),
            },
        )
        while self._runs and (len(self._runs) > _MAX_CONTEXTS or now - next(iter(self._runs.values()))[0] > _RUN_TTL):
            self._runs.popitem(last=False)

    @callback
    def _on_call_service(self, event) -> None:
        self._calls[event.context.id] = time.monotonic()
        self._calls.move_to_end(event.context.id)
        while len(self._calls) > _MAX_CALLS:
            self._calls.popitem(last=False)
        if event.data.get("domain") == "scene" and event.data.get("service") == "turn_on":
            # A scene run from HA changes its lights without the call's context.
            if (source := self._ha_source(event.context)) is not None:
                self._scene_call = (time.monotonic(), source)

    def _ha_source(self, ctx) -> dict[str, Any] | None:
        run = self._runs.get(ctx.id) or (self._runs.get(ctx.parent_id) if ctx.parent_id else None)
        if run:
            return dict(run[1])
        if ctx.user_id:
            return {"kind": "user", "user_id": ctx.user_id}
        return None

    def _note_trigger(
        self,
        source: dict[str, Any],
        *,
        window: float = TRIGGER_WINDOW,
        members: set[str] | None = None,
        want: str | None = None,
        room: str | None = None,
    ) -> None:
        now = time.monotonic()
        self._triggers = [t for t in self._triggers if now - t["time"] <= SCENE_WINDOW][-20:]
        self._triggers.append(
            {
                "time": now,
                "at": dt_util.utcnow().isoformat(),
                "source": source,
                "window": window,
                "members": members,  # only these lamps, if known
                "want": want,  # only changes to "on" or "off"
                "room": room,  # only lamps in this room
                "used": set(),  # lamps already credited: a later change has another cause
            }
        )

    def _recent_trigger(self, state, since: float | None = None) -> dict[str, Any] | None:
        """The newest Plejd report that can explain this change (and came after `since`, if given)."""
        now = time.monotonic()
        entity_id = state.entity_id
        for t in reversed(self._triggers):
            if now - t["time"] > t["window"] or (since is not None and t["time"] <= since):
                continue
            if t["want"] and state.state != t["want"]:
                continue
            if t["members"] is not None and entity_id not in t["members"]:
                continue
            if entity_id in t["used"]:
                continue
            if t["room"] is not None and self._room_of(entity_id) != t["room"]:
                continue
            return t
        return None

    def _claim(self, trigger: dict[str, Any], entity_id: str) -> dict[str, Any]:
        trigger["used"].add(entity_id)
        return {**trigger["source"], "_at": trigger["at"]}

    def _sensor_lamps(self, unique_id: str) -> set[str] | None:
        """The lamps a Plejd motion sensor controls: those listing its mesh address among their groups.

        None if the site data shows no such link."""
        groups: set[str] = set()
        try:
            device_id, _, number = unique_id.split(":")
            for site in self.hass.data.get(HASS_PLEJD_DOMAIN, {}).values():
                raw = site.manager.cloud._details_raw
                address = raw["inputAddress"].get(device_id, {}).get(number)
                if address is None or address == 255:
                    continue
                for lamp_id, outputs in raw["outputGroups"].items():
                    groups.update(f"{lamp_id}:O:{o}" for o, listed in outputs.items() if address in listed)
        except (AttributeError, KeyError, TypeError, ValueError):
            return None  # not the data we expect
        lamps = {
            e.entity_id
            for e in er.async_get(self.hass).entities.values()
            if e.platform == HASS_PLEJD_DOMAIN and e.domain in _TRACKED_DOMAINS and e.unique_id in groups
        }
        return lamps or None

    def _timers(self, unique_id: str) -> list[tuple[int, int, int]]:
        """A lamp's active Plejd no-motion timers from the site data: (timeout s, dimmed warning s, warning level)."""
        timers = []
        try:
            for site in self.hass.data.get(HASS_PLEJD_DOMAIN, {}).values():
                for out in site.manager.cloud._details_raw["outputSettings"]:
                    if f"{out.get('deviceId')}:O:{out.get('output')}" != unique_id:
                        continue
                    for mode in ("dayMode", "nightMode"):
                        t = (out.get("proximityTimer") or {}).get(mode) or {}
                        if t.get("active") and t.get("timeout"):
                            timers.append((t["timeout"], t.get("warningTime") or 0, t.get("warningLevel") or 0))
        except (AttributeError, KeyError, TypeError):
            return []  # not the data we expect
        return timers

    def _no_motion(self, source: dict[str, Any], state, reg: er.RegistryEntry) -> dict[str, Any]:
        """Credit an otherwise unexplained off or dim to a lamp's Plejd motion timer, if its timing fits."""
        if source["kind"] != "external":
            return source
        room = self._room_name(reg)
        # Sensors and triggers linked to this lamp; a sensor with no known link counts for the lamps in its room.
        seen = [
            (when, cause)
            for when, cause, lamps, sensor_room in self._motion.values()
            if (reg.entity_id in lamps if lamps is not None else room is not None and sensor_room == room)
        ]
        if not seen or any(when is None for when, _ in seen):
            return source
        last = max(seen, key=lambda item: item[0])
        elapsed = (state.last_updated - last[0]).total_seconds()
        brightness = state.attributes.get("brightness")
        for timeout, warning, level in self._timers(reg.unique_id):
            if state.state == "off":
                due = timeout + warning
            elif warning and brightness is not None and abs(brightness - level) <= LEVEL_TOLERANCE:
                due = timeout
            else:
                continue
            if abs(elapsed - due) <= NO_MOTION_TOLERANCE:
                return dict(last[1])
        return source

    def _scene_lamps(self, unique_id: str) -> dict[str, tuple[str | None, int | None]] | None:
        """The lamps in a Plejd scene and what each should be: ("on"/"off", level 0-255). None if unknown."""
        scene_id = unique_id.split(":")[0]
        exact: dict[str, tuple[str, Any]] = {}
        loose: dict[str, tuple[str, Any]] = {}
        try:
            for site in self.hass.data.get(HASS_PLEJD_DOMAIN, {}).values():
                for step in site.manager.cloud._details_raw["sceneSteps"]:
                    if step.get("sceneId") != scene_id or step.get("dirtyRemoved"):
                        continue
                    target = (str(step.get("state", "")).lower(), step.get("value"))
                    if step.get("output") is None:
                        loose[f"{step['deviceId']}:O:"] = target
                    else:
                        exact[f"{step['deviceId']}:O:{step['output']}"] = target
        except (AttributeError, KeyError, TypeError):
            return None  # not the data we expect (another hass-plejd version)
        lamps: dict[str, tuple[str | None, int | None]] = {}
        for e in er.async_get(self.hass).entities.values():
            if e.platform != HASS_PLEJD_DOMAIN or e.domain not in _TRACKED_DOMAINS:
                continue
            target = exact.get(e.unique_id)
            if target is None:
                target = next((v for k, v in loose.items() if e.unique_id.startswith(k)), None)
            if target is not None:
                state, value = target
                level = value if isinstance(value, int) and 0 < value <= 255 else None
                lamps[e.entity_id] = (state if state in ("on", "off") else None, level)
        return lamps or None

    def _schedule_info(self, unique_id: str) -> tuple[bool, int]:
        """Whether a scene belongs to a Plejd schedule, and that schedule's fade time in seconds (site data)."""
        scene_id = unique_id.split(":")[0]
        scheduled, fade = False, 0
        try:
            for site in self.hass.data.get(HASS_PLEJD_DOMAIN, {}).values():
                raw = site.manager.cloud._details_raw
                for scene in raw.get("scenes") or []:
                    if scene.get("sceneId") == scene_id:
                        kind = json.loads(scene.get("settings") or "{}").get("SceneType")
                        scheduled = scheduled or kind in _SCHEDULE_SCENE_TYPES
                for event in [*(raw.get("timeEvents") or []), *(raw.get("astroEvents") or [])]:
                    if event.get("sceneId") != scene_id or event.get("dirtyRemove"):
                        continue
                    scheduled = True
                    if isinstance(seconds := event.get("fadeTime"), int):
                        fade = max(fade, seconds)
        except (AttributeError, KeyError, TypeError, ValueError):
            return False, 0  # not the data we expect (another hass-plejd version)
        return scheduled, fade

    def _dimmable(self, entity_id: str) -> bool:
        state = self.hass.states.get(entity_id)
        modes = state.attributes.get("supported_color_modes") if state else None
        return entity_id.startswith("light.") and bool(set(modes or ()) - {"onoff"})

    def _start_check(
        self,
        source: dict[str, Any],
        reg: er.RegistryEntry,
        expected: dict[str, tuple[str, int | None]],
        fade: int = 0,
    ) -> None:
        for older in self._checks:  # a newer command decides what these lamps should be
            for entity_id in expected:
                older["expected"].pop(entity_id, None)
        check = {
            "expected": dict(expected),
            "at": dt_util.utcnow().isoformat(),
            "source": source,
            "entity_id": reg.entity_id,
        }
        if fade:
            since = time.monotonic()
            for entity_id, (want, level) in expected.items():
                if self._dimmable(entity_id):  # other lamps switch at once and are logged as usual
                    target = 0 if want == "off" else round(level / 255 * 100) if level else None  # percent
                    self._fades[entity_id] = {
                        "check": check, "since": since, "want": want, "target": target, "row": None, "last": None
                    }

        @callback
        def done(_now) -> None:
            self._finish_check(check)

        check["cancel"] = async_call_later(self.hass, fade + CHECK_DELAY, done)
        self._checks.append(check)

    def _note_checked(self, old, new) -> None:
        """Remember when a lamp that is waiting to be checked last changed on/off or level."""
        if new.state in _IGNORED_STATES or old.state in _IGNORED_STATES:
            return
        if old.state == new.state and old.attributes.get("brightness") == new.attributes.get("brightness"):
            return
        for check in self._checks:
            if new.entity_id in check["expected"]:
                check["last"] = new.last_updated.isoformat()

    @callback
    def _finish_check(self, check: dict[str, Any]) -> None:
        self._checks.remove(check)
        self._end_fades(check)
        if not (expected := check["expected"]):
            return
        wrong = []
        for entity_id, (want, level) in expected.items():
            state = self.hass.states.get(entity_id)
            # Lamps that can't be dimmed have no brightness, so only on/off is compared for them.
            brightness = state.attributes.get("brightness") if state and want == "on" and level else None
            off_level = brightness is not None and abs(brightness - level) > LEVEL_TOLERANCE
            if state is None or state.state != want or off_level:
                name = state.attributes.get("friendly_name", entity_id) if state else entity_id
                room = self._room_of(entity_id)
                got, should = state.state if state else "missing", want
                if off_level and state.state == want:
                    got, should = f"{_pct(state)}%", f"{round(level / 255 * 100)}%"
                wrong.append(f"{name}{f' ({room})' if room else ''} is {got}, expected {should}")
        result = f"check: {len(expected) - len(wrong)} of {len(expected)} as expected"
        if wrong:
            result += f" - {'; '.join(wrong[:10])}" + (f" and {len(wrong) - 10} more" if len(wrong) > 10 else "")
        self._add(
            {
                # Placed at the last change among the checked lamps, or now if none of them changed.
                "t": check.get("last") or dt_util.utcnow().isoformat(),
                "type": "state",
                "entity_id": check["entity_id"],
                "name": f"{check['source']['name']}, run {_clock(check['at'])}",
                "state": result,
                "source": check["source"],
            }
        )

    def _note_scene(self, source: dict[str, Any], reg: er.RegistryEntry, want: str | None = None) -> None:
        lamps = self._scene_lamps(reg.unique_id)
        members = set(lamps) if lamps else None
        _LOGGER.debug("%s: %s", source["name"], f"{len(members)} lamps" if members else "lamps unknown")
        # A button pressed just before the scene is most likely what started it.
        now = time.monotonic()
        for t in reversed(self._triggers):
            if t["source"]["kind"] == "plejd_input" and now - t["time"] <= TRIGGER_WINDOW:
                source = {**source, "name": f"{source['name']}, {t['source']['name']}"}
                self._triggers.remove(t)
                break
        window = SCENE_WINDOW if members else UNKNOWN_SCENE_WINDOW
        for entity_id in members or ():  # a newer command ends an older fade
            self._fades.pop(entity_id, None)
        self._note_trigger(source, window=window, members=members, want=want)
        if lamps:
            # A schedule turning off switches its lamps off, whatever the scene stores.
            expected = {e: (want or state, None if want else level) for e, (state, level) in lamps.items() if want or state}
            if expected:
                fade = self._schedule_info(reg.unique_id)[1] if source["kind"] == "plejd_schedule" else 0
                self._start_check(source, reg, expected, fade)

    # ---- schedule fade (dimtid) ------------------------------------------------------------------

    def _fade_interrupted(self, fade: dict[str, Any], old, new) -> bool:
        """Whether something other than the fade made this change of a fading lamp."""
        entity_id = new.entity_id
        since = fade["since"]
        switched = old.state != new.state
        # A fade towards on never turns a lamp off, and one towards off never turns it on.
        if switched and new.state != fade["want"] and (fade["want"] == "on" or new.state == "on"):
            return True
        called = self._calls.get(new.context.id)
        if called is not None and called >= since and self._ha_source(new.context):
            return True
        now = time.monotonic()
        if self._scene_call and self._scene_call[0] >= since and now - self._scene_call[0] <= TRIGGER_WINDOW * 2:
            return True
        if any(
            c["time"] >= since and now - c["time"] <= c["window"] and entity_id in c["members"] for c in self._causes
        ):
            return True
        before, after = _pct(old), _pct(new)
        target = fade["target"]
        backwards = None not in (before, after, target) and abs(after - target) > abs(before - target)
        for t in self._triggers:
            if t["time"] < since or now - t["time"] > t["window"]:
                continue
            kind = t["source"]["kind"]
            # A button press says nothing about which lamps it controls, so the change must also look like one.
            if kind == "plejd_input" and (switched or backwards):
                return True
            if kind == "plejd_motion" and (
                entity_id in t["members"] if t["members"] is not None else t["room"] in (None, self._room_of(entity_id))
            ):
                return True
        return False

    def _fade_entry(self, reg: er.RegistryEntry, state, source: dict[str, Any]) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "t": state.last_updated.isoformat(),
            "type": "state",
            "entity_id": state.entity_id,
            "name": state.attributes.get("friendly_name", state.entity_id),
            "state": state.state,
            "source": dict(source),
        }
        if room := self._room_name(reg):
            entry["room"] = room
        if (pct := _pct(state)) is not None:
            entry["brightness"] = pct
        return entry

    def _fade_step(self, fade: dict[str, Any], reg: er.RegistryEntry, old, new) -> None:
        """A change made by a fading schedule: one row for switching and one dim row, or only the end result."""
        before, after = _pct(old), _pct(new)
        if old.state == new.state and (new.state != "on" or before == after):
            return
        fade["last"] = new.last_updated.isoformat()
        source = fade["check"]["source"]
        self._dims.pop(new.entity_id, None)
        end_only = self._entry.options.get(CONF_FADE_END_ONLY, False)
        if old.state != new.state:
            entry = self._fade_entry(reg, new, source)
            if not end_only:
                self._add(entry)
            self._maybe_alert(entry)  # night watch must not wait for the end of the fade
        elif not end_only and before is not None and after is not None:
            if (row := fade["row"]) is None:
                row = fade["row"] = {**self._fade_entry(reg, new, source), "type": "dim", "from": before, "to": after}
                row.pop("brightness", None)
                self._add(row)
            else:
                row["to"], row["t_end"] = after, new.last_updated.isoformat()
                self._save()

    def _end_fades(self, check: dict[str, Any]) -> None:
        """The check's fades are over. When only end results are wanted, this is where their rows are written."""
        for entity_id in [e for e, f in self._fades.items() if f["check"] is check]:
            fade = self._fades.pop(entity_id)
            if not self._entry.options.get(CONF_FADE_END_ONLY, False) or fade["last"] is None:
                continue
            state = self.hass.states.get(entity_id)
            reg = self._plejd_entry(entity_id)
            if state is None or reg is None or state.state in _IGNORED_STATES:
                continue
            self._add({**self._fade_entry(reg, state, check["source"]), "t": fade["last"]})

    def _source(self, state, tracked_light: bool) -> dict[str, Any]:
        ha = self._ha_source(state.context)
        called = self._calls.get(state.context.id)
        if ha:
            # HA keeps a call's context on the entity for a few seconds, so a wall switch pressed just after
            # an HA command would wear that command's context: a Plejd report after the call explains it better.
            if called is not None and (trigger := self._recent_trigger(state, since=called)):
                return self._claim(trigger, state.entity_id)
            return ha
        if not tracked_light:  # an alarm panel: its own integration may know who changed it
            changed_by = state.attributes.get("changed_by")
            return {"kind": "alarm", "name": changed_by} if changed_by else {"kind": "external"}
        if self._scene_call and time.monotonic() - self._scene_call[0] <= TRIGGER_WINDOW * 2:
            return dict(self._scene_call[1])
        if trigger := self._recent_trigger(state):
            return self._claim(trigger, state.entity_id)
        return {"kind": "external"}

    # ---- plejd_panel.trigger -------------------------------------------------------------------

    @callback
    def async_trigger(self, data: dict[str, Any]) -> None:
        """Note that something outside Plejd set off a change of these lamps. Switches nothing."""
        lamps: set[str] = set()
        for entity_id in data.get("lights", []):
            reg = self._plejd_entry(entity_id)
            if reg is None or reg.domain not in _TRACKED_DOMAINS:
                _LOGGER.warning("plejd_panel.trigger: %s is not a hass-plejd light or switch", entity_id)
                continue
            lamps.add(entity_id)
        if scene := data.get("scene"):
            reg = self._plejd_entry(scene)
            found = self._scene_lamps(reg.unique_id) if reg and reg.domain in ("scene", "event") else None
            if not found:
                raise ServiceValidationError(f"Could not find the lamps of the Plejd scene {scene}")
            lamps.update(found)
        if not lamps:
            raise ServiceValidationError("Give at least one hass-plejd light in 'lights', or a Plejd 'scene'")

        cause = {"kind": f"trigger_{data['kind']}", "name": data["name"]}
        for key in ("system", "value"):
            if data.get(key):
                cause[key] = data[key]
        # Motion only turns lamps on. Other sensors may do either, unless the call says which.
        want = data.get("state") or ("on" if data["kind"] == "motion" else None)
        window = SCENE_WINDOW if scene else CAUSE_WINDOW
        now = time.monotonic()
        self._causes = [c for c in self._causes if now - c["time"] <= c["window"]][-20:]
        self._causes.append(
            {"time": now, "cause": cause, "members": lamps, "want": want, "window": window, "used": self._add_late(cause, lamps, want, now)}
        )
        if want != "off":
            # Called on every detection, so this is the time the lamp's Plejd timer counts from.
            timer = "trigger_nomotion" if data["kind"] == "motion" else "trigger_timer"
            key = ("trigger", cause.get("system"), cause["name"], frozenset(lamps))
            self._motion[key] = (dt_util.utcnow(), {**cause, "kind": timer}, lamps, None)

    def _add_late(self, cause: dict[str, Any], lamps: set[str], want: str | None, now: float) -> set[str]:
        """Give the cause to rows written just before the call. Returns the lamps that got it."""
        done: set[str] = set()
        seen: set[str] = set()
        for when, entry in reversed(self._rows):
            if now - when > CAUSE_WINDOW:
                break
            entity_id = entry["entity_id"]
            # Only the newest change of each lamp: an older one had another cause.
            if entity_id not in lamps or entity_id in seen or str(entry["state"]).startswith("check:"):
                continue
            seen.add(entity_id)
            if want and entry["state"] != want:
                continue
            source = _joined(entry["source"], cause)
            if source is not None:
                entry["source"] = source
                done.add(entity_id)
        if done:
            self._save()
        return done

    def _with_cause(self, source: dict[str, Any], state) -> dict[str, Any]:
        """Add a recent trigger to the cause of this change."""
        now = time.monotonic()
        entity_id = state.entity_id
        for c in reversed(self._causes):
            if now - c["time"] > c["window"] or entity_id not in c["members"] or entity_id in c["used"]:
                continue
            if c["want"] and state.state != c["want"]:
                continue
            joined = _joined(source, c["cause"])
            if joined is None:
                break  # a button, a Plejd sensor or a person explains it
            c["used"].add(entity_id)
            return joined
        return source

    # ---- state changes -------------------------------------------------------------------------

    def _plejd_entry(self, entity_id: str) -> er.RegistryEntry | None:
        reg = er.async_get(self.hass).async_get(entity_id)
        return reg if reg is not None and reg.platform == HASS_PLEJD_DOMAIN else None

    @callback
    def _on_state_changed(self, event) -> None:
        old, new = event.data.get("old_state"), event.data.get("new_state")
        if new is None:
            return
        entity_id = new.entity_id
        if new.state not in _IGNORED_STATES and (old is None or old.state in _IGNORED_STATES):
            self._online[entity_id] = time.monotonic()
        if old is None:
            return
        self._note_checked(old, new)
        domain = entity_id.split(".")[0]
        if domain in ("event", "binary_sensor"):
            self._on_report(domain, old, new)
            return
        if old.state in _IGNORED_STATES or new.state in _IGNORED_STATES:
            return  # connection drops and restarts, not someone switching anything
        reg = None
        if domain in _TRACKED_DOMAINS:
            reg = self._plejd_entry(entity_id)
            if reg is None or reg.entity_category is not None:
                return  # not a hass-plejd light/switch, or one of its diagnostic switches
        elif domain != "alarm_control_panel":
            return
        if reg is not None and (fade := self._fades.get(entity_id)):
            if not self._fade_interrupted(fade, old, new):
                self._fade_step(fade, reg, old, new)
                return
            # Something else took over this lamp: log it as usual and leave it out of the schedule's check.
            del self._fades[entity_id]
            fade["check"]["expected"].pop(entity_id, None)
        if old.state == new.state:
            if new.state == "on" and reg is not None:
                self._dim_step(new, old, reg)
            return
        self._dims.pop(entity_id, None)
        entry: dict[str, Any] = {
            "t": new.last_changed.isoformat(),
            "type": "alarm" if reg is None else "state",
            "entity_id": entity_id,
            "name": new.attributes.get("friendly_name", entity_id),
            "state": new.state,
            "source": self._source(new, reg is not None),
        }
        if reg is not None:
            entry["source"] = self._no_motion(self._with_cause(entry["source"], new), new, reg)
        if self._still_connecting(entity_id, entry["source"]):
            return
        if at := entry["source"].pop("_at", None):
            # Show when the cause happened; keep when the lamp reported it.
            entry["t"], entry["t_seen"] = at, entry["t"]
        if reg is not None and (room := self._room_name(reg)):
            entry["room"] = room
        if reg is not None and (pct := _pct(new)) is not None:
            entry["brightness"] = pct
        self._add(entry)
        self._maybe_alert(entry)

    def _still_connecting(self, entity_id: str, source: dict[str, Any]) -> bool:
        """An unexplained change just after start-up or reconnect is the real state arriving, not a switching."""
        if source["kind"] != "external" or entity_id.startswith("alarm_control_panel."):
            return False
        since = max(self._started, self._online.get(entity_id, 0.0))
        return time.monotonic() - since < CONNECT_SETTLE

    def _on_report(self, domain: str, old, new) -> None:
        """A Plejd button press, scene activation or motion: remembered to explain light changes just after."""
        # An event entity goes from "unknown" to a timestamp on its first press, so only the new state is checked.
        if old.state == new.state or new.state in _IGNORED_STATES:
            return
        if (reg := self._plejd_entry(new.entity_id)) is None:
            return
        name = new.attributes.get("friendly_name", new.entity_id)
        if domain == "event":
            fired = dt_util.parse_datetime(new.state)
            if fired is None or dt_util.utcnow() - fired > MAX_EVENT_AGE:
                return
            event_type = new.attributes.get("event_type")
            if event_type == "press":
                self._note_trigger({"kind": "plejd_input", "name": name})
            elif event_type == "activated":
                self._note_scene(self._scene_source((reg.original_name or name).removesuffix(" activated"), reg), reg)
            elif event_type == "deactivated":
                scene = (reg.original_name or name).removesuffix(" deactivated")
                self._nights.pop(scene, None)
                self._note_scene({"kind": "plejd_schedule", "name": f"{scene} (off)"}, reg, want="off")
        elif new.attributes.get("device_class") != "motion":
            return
        elif old.state == "on" and new.state == "off":
            lamps, room = self._sensor_lamps(reg.unique_id), self._room_of(new.entity_id)
            off = {"kind": "plejd_nomotion", "name": name}
            self._motion[new.entity_id] = (new.last_changed - MOTION_COOLDOWN, off, lamps, room)
        elif new.state == "on":
            lamps, room = self._sensor_lamps(reg.unique_id), self._room_of(new.entity_id)
            self._motion[new.entity_id] = (None, {"kind": "plejd_nomotion", "name": name}, lamps, room)
            source = {"kind": "plejd_motion", "name": name}
            if lamps is not None:
                self._note_trigger(source, window=MOTION_WINDOW, want="on", members=lamps)
            elif room:
                self._note_trigger(source, window=MOTION_WINDOW, want="on", room=room)
            else:
                self._note_trigger(source)

    def _scene_source(self, scene: str, reg: er.RegistryEntry) -> dict[str, Any]:
        """Tell night mode, a schedule turning on and an ordinary scene apart."""
        now = dt_util.utcnow()
        if scene.endswith(NIGHT_SUFFIX):
            base = scene.removesuffix(NIGHT_SUFFIX)
            self._nights[base] = now
            return {"kind": "plejd_schedule", "name": f"{base} (night mode start)"}
        if (start := self._nights.pop(scene, None)) and now - start < NIGHT_MAX:
            return {"kind": "plejd_schedule", "name": f"{scene} (night mode end)"}
        if self._schedule_info(reg.unique_id)[0]:
            return {"kind": "plejd_schedule", "name": f"{scene} (on)"}
        # Without that in the site data: only schedules turn off, so a scene that has ever done so is one.
        twin = reg.unique_id.removesuffix(":activated") + ":deactivated"
        twin_id = er.async_get(self.hass).async_get_entity_id("event", HASS_PLEJD_DOMAIN, twin)
        state = self.hass.states.get(twin_id) if twin_id else None
        if state is not None and state.state not in _IGNORED_STATES:
            return {"kind": "plejd_schedule", "name": f"{scene} (on)"}
        return {"kind": "plejd_scene", "name": scene}

    def _dim_step(self, new, old, reg) -> None:
        """A brightness change while on: merged into one dim entry until the level settles."""
        before, after = _pct(old), _pct(new)
        if before is None or after is None or before == after:
            return
        now = time.monotonic()
        open_dim = self._dims.get(new.entity_id)
        if open_dim is not None and now - open_dim[0] <= DIM_SETTLE:
            open_dim[1]["to"] = after
            open_dim[1]["t_end"] = new.last_updated.isoformat()
            self._dims[new.entity_id] = (now, open_dim[1])
            self._save()
            return
        entry: dict[str, Any] = {
            "t": new.last_updated.isoformat(),
            "type": "dim",
            "entity_id": new.entity_id,
            "name": new.attributes.get("friendly_name", new.entity_id),
            "state": "on",
            "from": before,
            "to": after,
            "source": self._no_motion(self._with_cause(self._source(new, True), new), new, reg),
        }
        entry["source"].pop("_at", None)
        if self._still_connecting(new.entity_id, entry["source"]):
            return
        if room := self._room_name(reg):
            entry["room"] = room
        self._dims[new.entity_id] = (now, entry)
        self._add(entry)

    def _room_of(self, entity_id: str) -> str | None:
        reg = self._plejd_entry(entity_id)
        return self._room_name(reg) if reg else None

    def _room_name(self, reg: er.RegistryEntry) -> str | None:
        """The room: the Home Assistant area of the entity or its device (hass-plejd sets it from the Plejd room)."""
        area_id = reg.area_id
        if not area_id and reg.device_id and (device := dr.async_get(self.hass).async_get(reg.device_id)):
            area_id = device.area_id
        area = ar.async_get(self.hass).async_get_area(area_id) if area_id else None
        return area.name if area else None

    # ---- storage -------------------------------------------------------------------------------

    def _add(self, entry: dict[str, Any]) -> None:
        self.entries.append(entry)
        self._rows.append((time.monotonic(), entry))
        self.prune()
        self._save()

    def prune(self) -> None:
        """Drop entries past the retention window or over the size cap."""
        cutoff = _utc((dt_util.now() - RETENTION).isoformat())
        drop = 0
        while drop < len(self.entries) and _utc(self.entries[drop]["t"]) < cutoff:
            drop += 1
        if drop := max(drop, len(self.entries) - MAX_ENTRIES):
            del self.entries[:drop]
            self._save()

    def _save(self) -> None:
        if self._can_save:
            self._store.async_delay_save(lambda: {"entries": self.entries}, 10)

    # ---- night watch ---------------------------------------------------------------------------

    def _maybe_alert(self, entry: dict[str, Any]) -> None:
        """Notify about a light going on (or an alarm change) inside the configured window."""
        cfg = self.alerts
        if not cfg.get("enabled"):
            return
        if entry["type"] == "alarm" and not cfg.get("alarm"):
            return
        if entry["type"] == "state" and (entry["state"] != "on" or not entry["entity_id"].startswith("light.")):
            return
        if entry["source"]["kind"] in (cfg.get("ignore") or []):
            return
        local = dt_util.as_local(datetime.fromisoformat(entry["t"]))
        if not _in_window(local.strftime("%H:%M"), cfg.get("start", "23:00"), cfg.get("end", "06:00")):
            return
        self.hass.async_create_task(self._async_send_alert(entry, local, cfg))

    async def _async_send_alert(self, entry: dict[str, Any], local: datetime, cfg: dict[str, Any]) -> None:
        source = entry["source"]
        if user_id := source.get("user_id"):
            user = await self.hass.auth.async_get_user(user_id)
            source = {**source, "name": user.name if user else "someone"}
        room = f" ({entry['room']})" if entry.get("room") else ""
        what = "turned on" if entry["type"] == "state" else f"alarm: {entry['state'].replace('_', ' ')}"
        message = f"{entry['name']}{room} {what} at {local:%H:%M} — {describe_source(source)}"
        calls = [("notify", target) for target in cfg.get("targets") or []]
        if cfg.get("persistent"):
            calls.append(("persistent_notification", "create"))
        for domain, service in calls:
            try:  # one removed phone mustn't stop the alert reaching the others
                await self.hass.services.async_call(domain, service, {"title": "Plejd night watch", "message": message})
            except Exception as err:  # noqa: BLE001 - report and carry on with the next target
                _LOGGER.warning("Plejd night watch: could not deliver to one target (%s)", type(err).__name__)


def _pct(state) -> int | None:
    brightness = state.attributes.get("brightness")
    return round(brightness / 255 * 100) if isinstance(brightness, int | float) else None


def _clock(iso: str) -> str:
    return dt_util.as_local(datetime.fromisoformat(iso)).strftime("%H:%M:%S")


def _utc(iso: str) -> datetime:
    return datetime.fromisoformat(iso).astimezone(UTC)


def _in_window(hhmm: str, start: str, end: str) -> bool:
    """Whether a time of day falls in [start, end); a window like 23:00-06:00 crosses midnight."""
    return start <= hhmm < end if start <= end else (hhmm >= start or hhmm < end)


_SOURCE_TEXT = {
    "user": "{name} via Home Assistant",
    "automation": "Automation: {name}",
    "script": "Script: {name}",
    "plejd_input": "Switch or remote: {name} (likely)",
    "plejd_scene": "Plejd scene: {name}",
    "plejd_schedule": "Plejd schedule: {name}",
    "plejd_motion": "Motion: {system} {name} (likely)",
    "plejd_nomotion": "No motion: {system} {name} (likely)",
    "trigger_motion": "Motion: {system} {name} (likely)",
    "trigger_light_level": "Light level: {system} {name} (likely)",
    "trigger_wind": "Wind: {system} {name} (likely)",
    "trigger_other": "Trigger: {system} {name} (likely)",
    "trigger_nomotion": "No motion: {system} {name} (likely)",
    "trigger_timer": "Plejd timer after {system} {name} (likely)",
    "alarm": "Changed by {name}",
}


def _joined(source: dict[str, Any], cause: dict[str, Any]) -> dict[str, Any] | None:
    """The source of a row once a trigger is known; None if the trigger does not explain it."""
    if source.get("kind") == "external":
        return dict(cause)
    if source.get("kind") in _CAUSE_JOINS and "cause" not in source:
        return {**source, "cause": dict(cause)}
    return None


def describe_source(source: dict[str, Any]) -> str:
    """A source as plain English (notifications; the dashboard has its own translations)."""
    kind = source.get("kind", "")
    system = source.get("system", "" if kind.startswith("trigger_") else "Plejd")
    name = source.get("name", "")
    if kind.startswith("trigger_"):
        name, system = " ".join(part for part in (system, name) if part), ""
        if source.get("value"):
            name = f"{name}, {source['value']}"
    text = _SOURCE_TEXT.get(kind, "Outside Home Assistant").format(name=name, system=system).replace("  ", " ")
    return f"{text} · {describe_source(source['cause'])}" if source.get("cause") else text


# ---- action -------------------------------------------------------------------------------------


def _on_off(value: Any) -> Any:
    """YAML reads a bare on/off as true/false."""
    return ("on" if value else "off") if isinstance(value, bool) else value


TRIGGER_SCHEMA = vol.Schema(
    {
        vol.Required("name"): vol.All(cv.string, vol.Length(min=1, max=100)),
        vol.Optional("system"): vol.All(cv.string, vol.Length(max=50)),
        vol.Optional("kind", default="other"): vol.In(TRIGGER_KINDS),
        vol.Optional("value"): vol.All(cv.string, vol.Length(max=50)),
        vol.Optional("lights"): cv.entity_ids,
        vol.Optional("scene"): cv.entity_id,
        vol.Optional("state"): vol.All(_on_off, vol.In(("on", "off"))),
    }
)


# ---- websocket API --------------------------------------------------------------------------------


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "plejd_panel/activity/list",
        vol.Optional("start"): str,
        vol.Optional("end"): str,
        vol.Optional("limit", default=5000): vol.All(int, vol.Range(min=1, max=MAX_ENTRIES)),
    }
)
@websocket_api.async_response
async def ws_list(hass: HomeAssistant, connection, msg) -> None:
    log: PlejdActivityLog | None = hass.data.get(DATA_ACTIVITY)
    if log is None:
        connection.send_error(msg["id"], "not_loaded", "Plejd dashboard is not loaded")
        return
    try:
        start = _utc(msg["start"]) if msg.get("start") else None
        end = _utc(msg["end"]) if msg.get("end") else None
    except ValueError:
        connection.send_error(msg["id"], "invalid_time", "start/end must be ISO times")
        return
    log.prune()
    picked = sorted(
        (
            e
            for e in reversed(log.entries)
            if (start is None or _utc(e["t"]) >= start) and (end is None or _utc(e["t"]) < end)
        ),
        key=lambda e: _utc(e["t"]),
        reverse=True,
    )
    entries = picked[: msg["limit"]]  # newest first
    names: dict[str, str] = {}
    for entry in entries:
        user_id = entry["source"].get("user_id")
        if user_id and user_id not in names:
            user = await hass.auth.async_get_user(user_id)
            names[user_id] = user.name if user else user_id
    connection.send_result(
        msg["id"],
        {
            "entries": [
                {**e, "source": {**e["source"], "name": names[e["source"]["user_id"]]}}
                if e["source"].get("user_id")
                else e
                for e in entries
            ],
            "more": len(picked) > len(entries),
            "oldest": log.entries[0]["t"] if log.entries else None,
        },
    )


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "plejd_panel/activity/alerts/get"})
@websocket_api.async_response
async def ws_alerts_get(hass: HomeAssistant, connection, msg) -> None:
    log: PlejdActivityLog | None = hass.data.get(DATA_ACTIVITY)
    if log is None:
        connection.send_error(msg["id"], "not_loaded", "Plejd dashboard is not loaded")
        return
    unusable = {"persistent_notification", "send_message"}
    services = sorted(svc for svc in hass.services.async_services().get("notify", {}) if svc not in unusable)
    connection.send_result(msg["id"], {"alerts": log.alerts, "notify_services": services})


_HHMM = vol.Match(r"^([01]\d|2[0-3]):[0-5]\d$")


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "plejd_panel/activity/alerts/set",
        vol.Required("alerts"): {
            vol.Required("enabled"): bool,
            vol.Required("start"): _HHMM,
            vol.Required("end"): _HHMM,
            vol.Required("targets"): [str],
            vol.Required("persistent"): bool,
            vol.Required("ignore"): [str],
            vol.Required("alarm"): bool,
        },
    }
)
@websocket_api.async_response
async def ws_alerts_set(hass: HomeAssistant, connection, msg) -> None:
    log: PlejdActivityLog | None = hass.data.get(DATA_ACTIVITY)
    if log is None:
        connection.send_error(msg["id"], "not_loaded", "Plejd dashboard is not loaded")
        return
    known = set(hass.services.async_services().get("notify", {})) | set(log.alerts["targets"])
    if unknown := [t for t in msg["alerts"]["targets"] if t not in known]:
        connection.send_error(msg["id"], "unknown_target", f"Unknown notify service: {', '.join(unknown)}")
        return
    await log.async_set_alerts(msg["alerts"])
    connection.send_result(msg["id"], {"alerts": log.alerts})


def async_register(hass: HomeAssistant) -> None:
    @callback
    def trigger(call: ServiceCall) -> None:
        log: PlejdActivityLog | None = hass.data.get(DATA_ACTIVITY)
        if log is None:
            raise ServiceValidationError("Plejd dashboard is not loaded")
        log.async_trigger(dict(call.data))

    hass.services.async_register(DOMAIN, "trigger", trigger, schema=TRIGGER_SCHEMA)
    websocket_api.async_register_command(hass, ws_list)
    websocket_api.async_register_command(hass, ws_alerts_get)
    websocket_api.async_register_command(hass, ws_alerts_set)


async def async_remove_store(hass: HomeAssistant, entry_id: str) -> None:
    """Delete a removed entry's log and alert settings."""
    await Store(hass, 1, f"{_STORE_KEY}.{entry_id}").async_remove()
    await Store(hass, 1, f"{_ALERT_STORE_KEY}.{entry_id}").async_remove()
