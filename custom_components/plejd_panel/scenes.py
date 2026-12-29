"""Plejd scenes and schedules: what they are called, what they should do, fading, and checking the result."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.core import HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from . import site
from .causes import Causes
from .const import (
    CHECK_DELAY,
    CONF_FADE_END_ONLY,
    HASS_PLEJD_DOMAIN,
    IGNORED_STATES,
    LEVEL_TOLERANCE,
    NIGHT_MAX,
    NIGHT_SUFFIX,
    SCENE_WINDOW,
    UNKNOWN_SCENE_WINDOW,
)
from .journal import Journal, dim_row, state_row
from .lamps import dimmable, percent, plejd_entry, plejd_lamps, room_name, room_of
from .nightwatch import NightWatch

_LOGGER = logging.getLogger(__name__)

# What a lamp should be after a scene: "on"/"off" and a level 0-255 (None if not compared).
Expected = dict[str, tuple[str, int | None]]


@dataclass(eq=False)
class Check:
    """A scene or schedule run waiting to be compared with what its lamps really are."""

    expected: Expected
    at: str
    source: dict[str, Any]
    entity_id: str  # the scene's event entity
    last: str | None = None  # last change among the lamps
    cancel: Any = None


@dataclass(eq=False)
class Fade:
    """A lamp dimming slowly under a schedule."""

    check: Check
    since: float  # monotonic
    want: str
    target: int | None  # percent
    row: dict[str, Any] | None = None  # the dim row being updated
    last: str | None = None  # last change made by the fade


def scene_lamps(hass: HomeAssistant, unique_id: str) -> dict[str, tuple[str, int | None]] | None:
    """The lamp entities in a Plejd scene and what each should be. None if unknown."""
    targets = site.scene_targets(hass, unique_id.split(":")[0])
    if targets is None:
        return None
    exact, loose = targets
    lamps: dict[str, tuple[str, int | None]] = {}
    for e in plejd_lamps(hass):
        target = exact.get(e.unique_id)
        if target is None:
            target = next((v for k, v in loose.items() if e.unique_id.startswith(k)), None)
        if target is not None:
            level = target.value if isinstance(target.value, int) and 0 < target.value <= 255 else None
            lamps[e.entity_id] = (target.state, level)
    return lamps or None


class Scenes:
    def __init__(self, hass: HomeAssistant, entry, causes: Causes, journal: Journal, watch: NightWatch) -> None:
        self.hass = hass
        self._entry = entry
        self._causes = causes
        self._journal = journal
        self._watch = watch
        self._nights: dict[str, datetime] = {}  # schedules now in night mode: name -> start
        self._checks: list[Check] = []
        self._fades: dict[str, Fade] = {}  # entity_id -> fade

    @property
    def _end_only(self) -> bool:
        return self._entry.options.get(CONF_FADE_END_ONLY, False)

    @callback
    def stop(self) -> None:
        for check in self._checks:
            check.cancel()
            self._end_fades(check)
        self._checks = []

    # ---- a scene or schedule starts -----------------------------------------------------------

    def activated(self, scene: str, reg: er.RegistryEntry) -> None:
        self._run(self._activation_source(scene, reg), reg)

    def deactivated(self, scene: str, reg: er.RegistryEntry) -> None:
        """A schedule turning off (needs the plejd_schedule_off add-on)."""
        self._nights.pop(scene, None)
        self._run({"kind": "plejd_schedule", "name": f"{scene} (off)"}, reg, want="off")

    def _activation_source(self, scene: str, reg: er.RegistryEntry) -> dict[str, Any]:
        """Tell night mode, a schedule turning on and an ordinary scene apart."""
        now = dt_util.utcnow()
        if scene.endswith(NIGHT_SUFFIX):
            base = scene.removesuffix(NIGHT_SUFFIX)
            self._nights[base] = now
            return {"kind": "plejd_schedule", "name": f"{base} (night mode start)"}
        if (start := self._nights.pop(scene, None)) and now - start < NIGHT_MAX:
            return {"kind": "plejd_schedule", "name": f"{scene} (night mode end)"}
        if site.schedule_of(self.hass, reg.unique_id.split(":")[0])[0] or self._has_turned_off(reg):
            return {"kind": "plejd_schedule", "name": f"{scene} (on)"}
        return {"kind": "plejd_scene", "name": scene}

    def _has_turned_off(self, reg: er.RegistryEntry) -> bool:
        """Backup for missing site data: only schedules turn off, so a scene that has ever done so is one."""
        twin = reg.unique_id.removesuffix(":activated") + ":deactivated"
        twin_id = er.async_get(self.hass).async_get_entity_id("event", HASS_PLEJD_DOMAIN, twin)
        state = self.hass.states.get(twin_id) if twin_id else None
        return state is not None and state.state not in IGNORED_STATES

    def _run(self, source: dict[str, Any], reg: er.RegistryEntry, want: str | None = None) -> None:
        lamps = scene_lamps(self.hass, reg.unique_id)
        members = set(lamps) if lamps else None
        _LOGGER.debug("%s: %s", source["name"], f"{len(members)} lamps" if members else "lamps unknown")
        if press := self._causes.take_press():
            source = {**source, "name": f"{source['name']}, {press['name']}"}
        for entity_id in members or ():  # a newer command ends an older fade
            self._end_fade(entity_id, self.hass.states.get(entity_id), cut_short=True)
        window = SCENE_WINDOW if members else UNKNOWN_SCENE_WINDOW
        self._causes.note_report(source, window=window, members=members, want=want)
        if not lamps:
            return
        # A schedule turning off switches its lamps off, whatever the scene stores.
        expected = {e: (want or state, None if want else level) for e, (state, level) in lamps.items() if want or state}
        if not expected:
            return
        fade = 0
        if source["kind"] == "plejd_schedule":
            fade = site.schedule_of(self.hass, reg.unique_id.split(":")[0])[1]
        self._start_check(source, reg, expected, fade)

    def _start_check(self, source: dict[str, Any], reg: er.RegistryEntry, expected: Expected, fade: int) -> None:
        for older in self._checks:  # a newer command decides what these lamps should be
            for entity_id in expected:
                older.expected.pop(entity_id, None)
        check = Check(dict(expected), dt_util.utcnow().isoformat(), source, reg.entity_id)
        if fade:
            since = time.monotonic()
            for entity_id, (want, level) in expected.items():
                if dimmable(self.hass, entity_id):  # other lamps switch at once and are logged as usual
                    target = 0 if want == "off" else round(level / 255 * 100) if level else None
                    self._fades[entity_id] = Fade(check, since, want, target)

        @callback
        def done(_now) -> None:
            self._finish(check)

        check.cancel = async_call_later(self.hass, fade + CHECK_DELAY, done)
        self._checks.append(check)

    # ---- while it runs ------------------------------------------------------------------------

    def note_change(self, old: State, new: State) -> None:
        """Remember when a lamp that is waiting to be checked last changed on/off or level."""
        if new.state in IGNORED_STATES or old.state in IGNORED_STATES:
            return
        if old.state == new.state and old.attributes.get("brightness") == new.attributes.get("brightness"):
            return
        for check in self._checks:
            if new.entity_id in check.expected:
                check.last = new.last_updated.isoformat()

    def take_fade_change(self, reg: er.RegistryEntry, old: State, new: State) -> bool:
        """Handle a change of a fading lamp. False if it is not the fade's, so it is logged as usual."""
        entity_id = new.entity_id
        if not (fade := self._fades.get(entity_id)):
            return False
        if self._causes.interrupts_fade(fade.since, fade.want, fade.target, old, new):
            # Something else took over this lamp: leave it out of the schedule's check.
            self._end_fade(entity_id, old, cut_short=True)  # as the fade left it
            fade.check.expected.pop(entity_id, None)
            return False
        self._fade_step(fade, reg, old, new)
        return True

    def _fade_row(self, reg: er.RegistryEntry, state: State, t: str, source: dict[str, Any]) -> dict[str, Any]:
        row = state_row(state, t, dict(source))
        if room := room_name(self.hass, reg):
            row["room"] = room
        if (pct := percent(state)) is not None:
            row["brightness"] = pct
        return row

    def _fade_step(self, fade: Fade, reg: er.RegistryEntry, old: State, new: State) -> None:
        """A change made by a fading schedule: one row for switching and one dim row, or only the end result."""
        before, after = percent(old), percent(new)
        if old.state == new.state and (new.state != "on" or before == after):
            return
        fade.last = new.last_updated.isoformat()
        source = fade.check.source
        self._journal.close_dim(new.entity_id)
        if old.state != new.state:
            row = self._fade_row(reg, new, fade.last, source)
            if not self._end_only:
                self._journal.add(row)
            self._watch.check(row)  # night watch must not wait for the end of the fade
        elif not self._end_only and before is not None and after is not None:
            if fade.row is None:
                fade.row = dim_row(new, before, after, dict(source))
                if room := room_name(self.hass, reg):
                    fade.row["room"] = room
                self._journal.add(fade.row)
            else:
                fade.row["to"], fade.row["t_end"] = after, fade.last
                self._journal.save()

    # ---- the end ------------------------------------------------------------------------------

    def _end_fades(self, check: Check) -> None:
        for entity_id in [e for e, f in self._fades.items() if f.check is check]:
            self._end_fade(entity_id, self.hass.states.get(entity_id))

    def _end_fade(self, entity_id: str, state: State | None, *, cut_short: bool = False) -> None:
        """The lamp's fade is over, however it ended. `state` is the lamp as the fade left it.

        When only end results are wanted, this is where the fade's row is written."""
        fade = self._fades.pop(entity_id, None)
        if fade is None or fade.last is None:
            return
        if not self._end_only:
            self._tidy(fade.row)
            return
        reg = plejd_entry(self.hass, entity_id)
        if state is None or reg is None or state.state in IGNORED_STATES:
            return
        self._journal.add(self._fade_row(reg, state, fade.last, fade.check.source), history=cut_short)

    def _tidy(self, row: dict[str, Any] | None) -> None:
        """"dimmed 90% -> 90%" says nothing: a fade that ends where its dim row began shows the level instead."""
        if row is None or row["from"] != row["to"]:
            return
        del row["from"]
        row["type"], row["brightness"] = "state", row.pop("to")
        row["t"] = row.pop("t_end", row["t"])
        self._journal.save()

    @callback
    def _finish(self, check: Check) -> None:
        self._checks.remove(check)
        self._end_fades(check)
        if not check.expected:
            return
        wrong = [text for e, want in check.expected.items() if (text := self._difference(e, *want))]
        result = f"check: {len(check.expected) - len(wrong)} of {len(check.expected)} as expected"
        if wrong:
            result += f" - {'; '.join(wrong[:10])}" + (f" and {len(wrong) - 10} more" if len(wrong) > 10 else "")
        started = dt_util.as_local(datetime.fromisoformat(check.at)).strftime("%H:%M:%S")
        self._journal.add(
            {
                # Placed at the last change among the checked lamps, or now if none of them changed.
                "t": check.last or dt_util.utcnow().isoformat(),
                "type": "state",
                "entity_id": check.entity_id,
                "name": f"{check.source['name']}, run {started}",
                "state": result,
                "source": check.source,
            }
        )

    def _difference(self, entity_id: str, want: str, level: int | None) -> str | None:
        """How a lamp differs from what was expected, or None."""
        state = self.hass.states.get(entity_id)
        # Lamps that can't be dimmed have no brightness, so only on/off is compared for them.
        brightness = state.attributes.get("brightness") if state and want == "on" and level else None
        off_level = brightness is not None and abs(brightness - level) > LEVEL_TOLERANCE
        if state is not None and state.state == want and not off_level:
            return None
        name = state.attributes.get("friendly_name", entity_id) if state else entity_id
        room = room_of(self.hass, entity_id)
        got, should = state.state if state else "missing", want
        if off_level and state.state == want:
            got, should = f"{percent(state)}%", f"{round(level / 255 * 100)}%"
        return f"{name}{f' ({room})' if room else ''} is {got}, expected {should}"
