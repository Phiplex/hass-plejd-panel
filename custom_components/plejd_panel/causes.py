"""Why a lamp changed.

Everything that can explain a change is kept here:

* Home Assistant's context: a person, automation or script (a fact).
* Cues: a Plejd button press, scene, schedule or motion report, and plejd_panel.trigger calls. A cue is valid
  for a few seconds, for some lamps, and is used at most once per lamp (guesses by timing).
* Motion timers: the last motion seen, to recognise a lamp's Plejd no-motion dim or off.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from homeassistant.core import Context, HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import plejd_words as words
from . import site
from .const import (
    CAUSE_WINDOW,
    DOMAIN,
    LATE_BUTTON_WINDOW,
    LEVEL_TOLERANCE,
    LINKED_BUTTON_WINDOW,
    MOTION_KEEP,
    NO_MOTION_TOLERANCE,
    SCENE_WINDOW,
    SHORT_TIMER,
    SHORT_TIMER_LATE,
    TRIGGER_WINDOW,
)
from .lamps import room_name, room_of

# Causes that a trigger is added to rather than replacing: what did the switching, when something else set it off.
_CAUSE_JOINS = ("automation", "script", "plejd_scene", "plejd_schedule")
_RUN_TTL = 24 * 3600
_MAX_CONTEXTS = 5000
_MAX_CALLS = 500
_DATA_RUNS = f"{DOMAIN}_activity_runs"
_DATA_CALLS = f"{DOMAIN}_activity_calls"


@dataclass
class Cue:
    """Something that happened just now and may explain the next changes of some lamps."""

    time: float  # monotonic
    source: dict[str, Any]
    window: float  # seconds it stays valid
    members: set[str] | None = None  # only these lamps, if known
    want: str | None = None  # only changes to "on" or "off"
    room: str | None = None  # only lamps in this room
    at: str = field(default_factory=lambda: dt_util.utcnow().isoformat())
    used: set[str] = field(default_factory=set)  # lamps already credited: a later change has another cause
    address: int | None = None  # a button's group address: its order on the mesh says on or off
    repeat: bool = False  # motion that goes on: it can have switched a lamp on, but not dimmed it

    def fresh(self, now: float) -> bool:
        return now - self.time <= self.window

    def fits(self, hass: HomeAssistant, state: State) -> bool:
        """Whether it can explain this lamp's new state (timing is checked separately)."""
        entity_id = state.entity_id
        if self.want and state.state != self.want:
            return False
        if self.members is not None and entity_id not in self.members:
            return False
        if entity_id in self.used:
            return False
        return self.room is None or room_of(hass, entity_id) == self.room


@dataclass
class Motion:
    """The last motion (or trigger) a timer counts from."""

    when: datetime | None  # None while a sensor still sees motion
    cause: dict[str, Any]  # the label for a timer's dim or off
    lamps: set[str] | None  # linked lamps, None if unknown
    room: str | None


def joined(source: dict[str, Any], cause: dict[str, Any]) -> dict[str, Any] | None:
    """The source of a row once a trigger is known; None if the trigger does not explain it."""
    if source.get("kind") == "external":
        return dict(cause)
    if source.get("kind") in _CAUSE_JOINS and "cause" not in source:
        return {**source, "cause": dict(cause)}
    return None


class Causes:
    def __init__(self, hass: HomeAssistant, mesh=None) -> None:
        self.hass = hass
        self.mesh = mesh
        # Kept in hass.data so that a reload of this integration does not forget who did what.
        self._runs: OrderedDict[str, tuple[float, dict[str, str]]] = hass.data.setdefault(_DATA_RUNS, OrderedDict())
        self._calls: OrderedDict[str, float] = hass.data.setdefault(_DATA_CALLS, OrderedDict())
        self._scene_call: tuple[float, dict[str, Any]] | None = None  # a scene run from HA: when, by whom
        self._reports: list[Cue] = []  # Plejd button, motion and scene reports
        self._triggers: list[Cue] = []  # plejd_panel.trigger calls
        self._motion: dict[Any, Motion] = {}  # sensor entity or trigger -> its last motion
        self.motion_changed: Callable[[], None] | None = None  # so that it can be saved

    # ---- Home Assistant -----------------------------------------------------------------------

    @callback
    def note_run(self, event) -> None:
        kind = "automation" if event.event_type == "automation_triggered" else "script"
        if event.context.id in self._runs:
            return  # a script called by an automation keeps the automation as its source
        now = time.monotonic()
        run = {
            "kind": kind,
            "name": event.data.get("name") or event.data.get("entity_id", ""),
            "entity_id": event.data.get("entity_id", ""),
        }
        if event.data.get("source"):
            run["trigger"] = event.data["source"]
        self._runs[event.context.id] = (now, run)
        while self._runs and (len(self._runs) > _MAX_CONTEXTS or now - next(iter(self._runs.values()))[0] > _RUN_TTL):
            self._runs.popitem(last=False)

    @callback
    def note_call(self, event) -> None:
        self._calls[event.context.id] = time.monotonic()
        self._calls.move_to_end(event.context.id)
        while len(self._calls) > _MAX_CALLS:
            self._calls.popitem(last=False)
        if event.data.get("domain") == "scene" and event.data.get("service") == "turn_on":
            # A scene run from HA changes its lights without the call's context.
            if (source := self._ha_source(event.context)) is not None:
                self._scene_call = (time.monotonic(), source)

    def _ha_source(self, ctx: Context) -> dict[str, Any] | None:
        run = self._runs.get(ctx.id) or (self._runs.get(ctx.parent_id) if ctx.parent_id else None)
        if run:
            return dict(run[1])
        if ctx.user_id:
            return {"kind": "user", "user_id": ctx.user_id}
        return None

    # ---- Plejd reports ------------------------------------------------------------------------

    def note_report(self, source: dict[str, Any], *, window: float = TRIGGER_WINDOW, **limits: Any) -> Cue:
        now = time.monotonic()
        keep = max(SCENE_WINDOW, LINKED_BUTTON_WINDOW)
        self._reports = [c for c in self._reports if now - c.time <= keep][-40:]
        if (address := limits.get("address")) is not None:
            # A new press on the same button replaces what the earlier one could explain.
            self._reports = [c for c in self._reports if c.address != address]
        cue = Cue(now, source, window, **limits)
        self._reports.append(cue)
        return cue

    def note_motion_report(self, source: dict[str, Any], **limits: Any) -> None:
        """A report of motion takes the place of the sensor's earlier one, so that repeats do not fill the list."""
        name = source.get("name")
        self._reports = [
            c for c in self._reports if c.source["kind"] != "plejd_motion" or c.source.get("name") != name
        ]
        self.note_report(source, **limits)

    def late_report(self, cue: Cue, recent) -> bool:
        """Give a button message to unexplained changes reported just before it. True if a row changed."""
        now = time.monotonic()
        seen: set[str] = set()
        changed = False
        for when, entry in reversed(recent):
            if now - when > LATE_BUTTON_WINDOW:
                break
            entity_id = entry["entity_id"]
            # Only the newest change of each lamp.
            if entity_id in seen or str(entry["state"]).startswith("check:"):
                continue
            seen.add(entity_id)
            if entry["type"] != "state" or entry["source"].get("kind") != "external":
                continue
            if cue.want and entry["state"] != cue.want:
                continue
            if cue.members is not None and entity_id not in cue.members:
                continue
            entry["source"] = dict(cue.source)
            cue.used.add(entity_id)  # this message is spent for the lamp: its next change has another cause
            changed = True
        return changed

    def take_press(self) -> dict[str, Any] | None:
        """A button pressed just before a scene is most likely what started it: use it up and return it."""
        now = time.monotonic()
        for cue in reversed(self._reports):
            if cue.source["kind"] == "plejd_input" and now - cue.time <= TRIGGER_WINDOW:
                self._reports.remove(cue)
                return cue.source
        return None

    def _claim_report(
        self, state: State, since: float | None = None, switched: bool = True
    ) -> dict[str, Any] | None:
        """The newest Plejd report that explains this change (and came after `since`, if given)."""
        now = time.monotonic()
        # Newest first, but motion goes last: while someone moves about, a button or scene says more.
        for cue in sorted(reversed(self._reports), key=lambda c: c.source["kind"] == "plejd_motion"):
            if not cue.fresh(now) or (since is not None and cue.time <= since):
                continue
            if cue.repeat and (since is not None or not switched):
                continue
            if cue.fits(self.hass, state) and self._order_allows(cue, state, now):
                cue.used.add(state.entity_id)
                return {**cue.source, "_at": cue.at}
        return None

    def _order_allows(self, cue: Cue, state: State, now: float) -> bool:
        """For a button with known lamps: the change must agree with the order the button sent, and a late one
        needs that order, with nothing after it that could have switched the lamp instead."""
        if cue.address is None:
            return True
        late = now - cue.time > TRIGGER_WINDOW
        order = self.mesh.order(cue.address, cue.time) if self.mesh else None
        if order is None:
            return not late
        when, want = order
        if state.state != want:
            return False
        if not late:
            return True
        reg = er.async_get(self.hass).async_get(state.entity_id)
        own = words.address_book(self.hass).listens(reg.unique_id) if reg else set()
        return not self.mesh.superseded(when, own)

    # ---- the cause of one change --------------------------------------------------------------

    def explain(self, state: State, reg: er.RegistryEntry | None, *, switched: bool = True) -> dict[str, Any]:
        """The source of a change. `reg` is None for an alarm panel.

        "_at" in the result is when the cause happened; the caller takes it out."""
        source = self._direct(state, reg is None, switched)
        if reg is None:
            return source
        source = self._add_trigger(source, state)
        return self._no_motion(source, state, reg)

    def _direct(self, state: State, is_alarm: bool, switched: bool) -> dict[str, Any]:
        ha = self._ha_source(state.context)
        if ha:
            # HA keeps a call's context on the entity for a few seconds, so a wall switch pressed just after
            # an HA command would wear that command's context: a Plejd report after the call explains it better.
            called = self._calls.get(state.context.id)
            if called is not None and (report := self._claim_report(state, since=called, switched=switched)):
                return report
            return ha
        if is_alarm:  # its own integration may know who changed it
            changed_by = state.attributes.get("changed_by")
            return {"kind": "alarm", "name": changed_by} if changed_by else {"kind": "external"}
        if self._scene_call and time.monotonic() - self._scene_call[0] <= TRIGGER_WINDOW * 2:
            return dict(self._scene_call[1])
        return self._claim_report(state, switched=switched) or {"kind": "external"}

    def _add_trigger(self, source: dict[str, Any], state: State) -> dict[str, Any]:
        """Add a recent plejd_panel.trigger to the cause of this change."""
        now = time.monotonic()
        for cue in reversed(self._triggers):
            if not cue.fresh(now) or not cue.fits(self.hass, state):
                continue
            result = joined(source, cue.source)
            if result is None:
                break  # a button, a Plejd sensor or a person explains it
            cue.used.add(state.entity_id)
            return result
        return source

    # ---- plejd_panel.trigger ------------------------------------------------------------------

    def note_trigger(
        self, cause: dict[str, Any], lamps: set[str], want: str | None, window: float, used: set[str]
    ) -> None:
        now = time.monotonic()
        self._triggers = [c for c in self._triggers if c.fresh(now)][-20:]
        self._triggers.append(Cue(now, cause, window, members=lamps, want=want, used=used))

    def late_trigger(self, cause: dict[str, Any], lamps: set[str], want: str | None, recent) -> set[str]:
        """Give the cause to rows written just before the call. Returns the lamps that got it."""
        now = time.monotonic()
        done: set[str] = set()
        seen: set[str] = set()
        for when, entry in reversed(recent):
            if now - when > CAUSE_WINDOW:
                break
            entity_id = entry["entity_id"]
            # Only the newest change of each lamp: an older one had another cause.
            if entity_id not in lamps or entity_id in seen or str(entry["state"]).startswith("check:"):
                continue
            seen.add(entity_id)
            if want and entry["state"] != want:
                continue
            if (source := joined(entry["source"], cause)) is not None:
                entry["source"] = source
                done.add(entity_id)
        return done

    # ---- motion timers ------------------------------------------------------------------------

    def note_motion(self, key: Any, motion: Motion) -> None:
        self._motion[key] = motion
        if self.motion_changed:
            self.motion_changed()

    def saved_motion(self) -> list[dict[str, Any]]:
        """The last motions, as they are stored so that a restart does not forget them."""
        cutoff = dt_util.utcnow() - MOTION_KEEP
        return [
            {
                "key": [*key[:3], sorted(key[3])] if isinstance(key, tuple) else key,
                "when": m.when.isoformat(),
                "cause": m.cause,
                "lamps": None if m.lamps is None else sorted(m.lamps),
                "room": m.room,
            }
            for key, m in self._motion.items()
            if m.when is not None and m.when > cutoff
        ]

    def restore_motion(self, items: list[dict[str, Any]]) -> None:
        for item in items:
            key, lamps = item["key"], item["lamps"]
            if isinstance(key, list):
                key = (*key[:3], frozenset(key[3]))
            if (when := dt_util.parse_datetime(item["when"])) is not None:
                self._motion[key] = Motion(when, item["cause"], None if lamps is None else set(lamps), item["room"])

    def _no_motion(self, source: dict[str, Any], state: State, reg: er.RegistryEntry) -> dict[str, Any]:
        """Credit an otherwise unexplained off or dim to a lamp's Plejd motion timer, if its timing fits."""
        if source["kind"] != "external":
            return source
        room = room_name(self.hass, reg)
        # Sensors and triggers linked to this lamp; a sensor with no known link counts for the lamps in its room.
        seen = [
            m
            for m in self._motion.values()
            if (reg.entity_id in m.lamps if m.lamps is not None else room is not None and m.room == room)
        ]
        if not seen or any(m.when is None for m in seen):
            return source
        last = max(seen, key=lambda m: m.when)
        elapsed = (state.last_updated - last.when).total_seconds()
        brightness = state.attributes.get("brightness")
        for timer in site.motion_timers(self.hass, reg.unique_id):
            if state.state == "off":
                due = timer.timeout + timer.warning
            elif timer.warning and brightness is not None and abs(brightness - timer.warning_level) <= LEVEL_TOLERANCE:
                due = timer.timeout
            else:
                continue
            late = NO_MOTION_TOLERANCE
            if timer.timeout == SHORT_TIMER and last.cause["kind"].startswith("trigger_"):
                late = SHORT_TIMER_LATE
            if -NO_MOTION_TOLERANCE <= elapsed - due <= late:
                return dict(last.cause)
        return source

    # ---- schedule fades -----------------------------------------------------------------------

    def interrupts_fade(self, since: float, want: str, target: int | None, old: State, new: State) -> bool:
        """Whether something other than a fade started at `since` made this change."""
        entity_id = new.entity_id
        switched = old.state != new.state
        # A fade towards on never turns a lamp off, and one towards off never turns it on.
        if switched and new.state != want and (want == "on" or new.state == "on"):
            return True
        called = self._calls.get(new.context.id)
        if called is not None and called >= since and self._ha_source(new.context):
            return True
        now = time.monotonic()
        if self._scene_call and self._scene_call[0] >= since and now - self._scene_call[0] <= TRIGGER_WINDOW * 2:
            return True
        if any(c.time >= since and c.fresh(now) and entity_id in c.members for c in self._triggers):
            return True
        before, after = old.attributes.get("brightness"), new.attributes.get("brightness")
        backwards = False
        if None not in (before, after, target):
            backwards = abs(round(after / 255 * 100) - target) > abs(round(before / 255 * 100) - target)
        for cue in self._reports:
            if cue.time < since or not cue.fresh(now):
                continue
            kind = cue.source["kind"]
            # A button press says nothing about which lamps it controls, so the change must also look like one.
            if (
                kind == "plejd_input"
                and (switched or backwards)
                and now - cue.time <= TRIGGER_WINDOW
                and (cue.members is None or entity_id in cue.members)
            ):
                return True
            # Motion only switches on or turns up, so a step the other way is the fade's.
            if (
                kind == "plejd_motion"
                and (switched or backwards)
                and (
                    entity_id in cue.members
                    if cue.members is not None
                    else cue.room in (None, room_of(self.hass, entity_id))
                )
            ):
                return True
        return False
