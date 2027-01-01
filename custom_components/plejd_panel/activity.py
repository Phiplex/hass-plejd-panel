"""The activity log behind the dashboard's Log tab.

Listens to Home Assistant and turns state changes of hass-plejd lights and switches (and alarm panels) into log
rows that say where each change came from. It reads no Bluetooth and switches nothing.

    events in  ->  this module  ->  causes.py  (why)
                                ->  scenes.py  (scenes, schedules, fade, check)
                                ->  journal.py (rows)  ->  nightwatch.py (alerts)
"""

from __future__ import annotations

import logging
import time
from typing import Any

from homeassistant.core import HomeAssistant, State, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import site
from .causes import Causes, Motion
from .const import (
    BUTTON_ON_OFF,
    BUTTON_TOGGLE,
    CAUSE_WINDOW,
    CONNECT_SETTLE,
    DIM_SETTLE,
    DOMAIN,
    HELD_MAX,
    IGNORED_STATES,
    LAMP_DOMAINS,
    LINKED_BUTTON_WINDOW,
    MAX_EVENT_AGE,
    MESH_AFTER,
    MOTION_COOLDOWN,
    MOTION_WINDOW,
    NO_MOTION_TOLERANCE,
    SCENE_WINDOW,
)
from .journal import Journal, dim_row, state_row
from .lamps import friendly_name, percent, plejd_entry, plejd_lamps, room_name, room_of
from .mesh import Mesh
from .nightwatch import NightWatch
from .scenes import Scenes, scene_lamps

_LOGGER = logging.getLogger(__name__)


def motion_store(hass: HomeAssistant, entry_id: str) -> Store:
    return Store(hass, 1, f"{DOMAIN}.motion.{entry_id}")


class PlejdActivityLog:
    def __init__(self, hass: HomeAssistant, entry) -> None:
        self.hass = hass
        self.journal = Journal(hass, entry.entry_id)
        self.watch = NightWatch(hass, entry.entry_id)
        self.mesh = Mesh(hass)
        self.causes = Causes(hass, self.mesh)
        self._pending: set = set()  # timers waiting to save a row's mesh messages
        self.scenes = Scenes(hass, entry, self.causes, self.journal, self.watch)
        self._unsubs: list = []
        self._started = 0.0
        self._online: dict[str, float] = {}  # lamps that recently (re)connected: entity_id -> when
        self._switched_on: dict[str, tuple[float, dict[str, Any]]] = {}  # entity_id -> when, its "on" row
        self._pressed: dict[str, float] = {}  # input unique_id -> when, a press still waiting for its release
        self._heard: dict[str, float] = {}  # motion sensor entity_id -> when its last motion message came
        self._motion_store = motion_store(hass, entry.entry_id)
        self._motion_loaded = False  # saving after a failed read would replace what is stored

    @property
    def entries(self) -> list[dict[str, Any]]:
        return self.journal.entries

    async def async_load(self) -> None:
        await self.journal.async_load()
        await self.watch.async_load()
        self.causes.restore_motion((await self._motion_store.async_load() or {}).get("motion", []))
        self._motion_loaded = True

    @callback
    def async_start(self) -> None:
        bus = self.hass.bus
        self._started = time.monotonic()
        self.mesh.on_motion = self._on_motion_message
        self.causes.motion_changed = self._save_motion
        self.mesh.attach()
        self._unsubs = [
            bus.async_listen("state_changed", self._on_state_changed),
            bus.async_listen("automation_triggered", self.causes.note_run),
            bus.async_listen("script_started", self.causes.note_run),
            bus.async_listen("call_service", self.causes.note_call),
        ]

    async def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs = []
        for cancel in self._pending:
            cancel()
        self._pending.clear()
        self.mesh.detach()
        self.scenes.stop()
        await self.journal.async_flush()
        if self._motion_loaded:
            await self._motion_store.async_save({"motion": self.causes.saved_motion()})

    # ---- state changes ------------------------------------------------------------------------

    @callback
    def _on_state_changed(self, event) -> None:
        old, new = event.data.get("old_state"), event.data.get("new_state")
        if new is None:
            return
        self.mesh.attach()
        entity_id = new.entity_id
        if new.state not in IGNORED_STATES and (old is None or old.state in IGNORED_STATES):
            self._online[entity_id] = time.monotonic()
        if old is None:
            return
        self.scenes.note_change(old, new)
        domain = entity_id.split(".")[0]
        if domain == "event":
            self._on_event(old, new)
        elif domain == "binary_sensor":
            self._on_motion(old, new)
        elif domain in LAMP_DOMAINS or domain == "alarm_control_panel":
            self._on_change(domain, old, new)

    def _on_change(self, domain: str, old: State, new: State) -> None:
        """A light, switch or alarm panel changed."""
        if old.state in IGNORED_STATES or new.state in IGNORED_STATES:
            return  # connection drops and restarts, not someone switching anything
        reg = None
        if domain in LAMP_DOMAINS:
            reg = plejd_entry(self.hass, new.entity_id)
            if reg is None or reg.entity_category is not None:
                return  # not a hass-plejd light/switch, or one of its diagnostic switches
            if old.state != new.state:
                self._switched_on.pop(new.entity_id, None)
            if self.scenes.take_fade_change(reg, old, new):
                return
        if old.state != new.state:
            self._log_switch(new, reg)
        elif new.state == "on" and reg is not None:
            self._log_dim(old, new, reg)

    def _log_switch(self, new: State, reg: er.RegistryEntry | None) -> None:
        self.journal.close_dim(new.entity_id)
        source = self.causes.explain(new, reg)
        row = state_row(new, new.last_changed.isoformat(), source, kind="alarm" if reg is None else "state")
        if self._still_connecting(new.entity_id, source):
            return
        if at := source.pop("_at", None):
            # Show when the cause happened; keep when the lamp reported it.
            row["t"], row["t_seen"] = at, row["t"]
        if reg is not None and (room := room_name(self.hass, reg)):
            row["room"] = room
        if reg is not None and (pct := percent(new)) is not None:
            row["brightness"] = pct
        self.journal.add(row)
        self._keep_messages(row, reg)
        if new.state == "on":
            self._switched_on[new.entity_id] = (time.monotonic(), row)
        self.watch.check(row)

    def _log_dim(self, old: State, new: State, reg: er.RegistryEntry) -> None:
        """A brightness change while on: merged into one dim row until the level settles."""
        before, after = percent(old), percent(new)
        if before is None or after is None or before == after:
            return
        if self.journal.extend_dim(new.entity_id, after, new.last_updated.isoformat()):
            return
        source = self.causes.explain(new, reg, switched=False)
        source.pop("_at", None)
        if source["kind"] == "external":
            source = self._cause_of_switch_on(new.entity_id) or source
        if self._still_connecting(new.entity_id, source):
            return
        row = dim_row(new, before, after, source)
        if room := room_name(self.hass, reg):
            row["room"] = room
        self.journal.open_dim(row)
        self._keep_messages(row, reg)

    def _keep_messages(self, row: dict[str, Any], reg: er.RegistryEntry | None) -> None:
        """Save the mesh messages around an unexplained change with its row, once the later ones have come."""
        if reg is None or row["source"]["kind"] != "external":
            return
        when = time.monotonic()
        own = site.address_book(self.hass, {}).listens(reg.unique_id)

        @callback
        def collect(_now) -> None:
            self._pending.discard(cancel)
            if row["source"]["kind"] != "external":
                return  # explained in the meantime
            if messages := self.mesh.around(when, own):
                row["mesh"], row["uid"] = messages, reg.unique_id
                self.journal.save()

        cancel = async_call_later(self.hass, MESH_AFTER, collect)
        self._pending.add(cancel)

    def messages(self, t: str, entity_id: str) -> list[dict[str, Any]]:
        """The saved mesh messages of one row, in words."""
        for row in reversed(self.entries):
            if row["t"] == t and row["entity_id"] == entity_id and "mesh" in row:
                names = {}

                def named(entry: er.RegistryEntry, name: str) -> str:
                    """With the room, since two rooms can have lamps of the same name."""
                    room = room_name(self.hass, entry)
                    return f"{name} · {room}" if room else name

                for entry in er.async_get(self.hass).entities.values():
                    if entry.platform == "plejd" and (state := self.hass.states.get(entry.entity_id)):
                        if entry.domain in LAMP_DOMAINS:
                            names[entry.unique_id] = named(entry, friendly_name(state))
                        elif entry.unique_id.endswith(":press"):
                            names[entry.unique_id.removesuffix(":press")] = named(entry, friendly_name(state).removesuffix(" pressed"))
                return self.mesh.describe(row, names)
        return []

    def _cause_of_switch_on(self, entity_id: str) -> dict[str, Any] | None:
        """A level reported right after the lamp went on (soft start) belongs to what turned it on."""
        when, row = self._switched_on.get(entity_id, (0.0, None))
        if row and time.monotonic() - when <= DIM_SETTLE and row["source"]["kind"] != "external":
            return dict(row["source"])
        return None

    def _still_connecting(self, entity_id: str, source: dict[str, Any]) -> bool:
        """An unexplained change just after start-up or reconnect is the real state arriving, not a switching."""
        if source["kind"] != "external" or entity_id.startswith("alarm_control_panel."):
            return False
        since = max(self._started, self._online.get(entity_id, 0.0))
        return time.monotonic() - since < CONNECT_SETTLE

    # ---- Plejd reports ------------------------------------------------------------------------

    def _on_event(self, old: State, new: State) -> None:
        """A Plejd button press or scene activation."""
        # An event entity goes from "unknown" to a timestamp on its first press, so only the new state is checked.
        if old.state == new.state or new.state in IGNORED_STATES:
            return
        if (reg := plejd_entry(self.hass, new.entity_id)) is None:
            return
        fired = dt_util.parse_datetime(new.state)
        if fired is None or dt_util.utcnow() - fired > MAX_EVENT_AGE:
            return
        name = friendly_name(new)
        event_type = new.attributes.get("event_type")
        if event_type in ("press", "release"):
            self._on_button(reg, name, event_type)
        elif event_type == "activated":
            self.scenes.activated((reg.original_name or name).removesuffix(" activated"), reg)
        elif event_type == "deactivated":
            self.scenes.deactivated((reg.original_name or name).removesuffix(" deactivated"), reg)

    def _on_button(self, reg: er.RegistryEntry, name: str, event_type: str) -> None:
        """A Plejd input was pressed or released. What that switches depends on how the input is set up."""
        kind = site.button_type(self.hass, reg.unique_id)
        released = event_type == "release"
        missed = False
        if kind not in (BUTTON_TOGGLE, BUTTON_ON_OFF):
            # A spring push button switches on the press only. A release without a press means the press
            # happened but its message was lost, so the release stands in for it.
            if not released:
                self._pressed[reg.unique_id] = time.monotonic()
            else:
                pressed = self._pressed.pop(reg.unique_id, None)
                if pressed is not None and time.monotonic() - pressed <= HELD_MAX:
                    return
                released, missed = False, True
        want = None
        if kind == BUTTON_ON_OFF:
            want = "off" if released else "on"
        if released:
            name = f"{name.removesuffix(' pressed')} released"
        if missed:
            name = f"{name} (press message missed)"
        limits: dict[str, Any] = {"want": want}
        if link := site.button_link(self.hass, reg.unique_id):
            address, outputs = link
            if lamps := {e.entity_id for e in plejd_lamps(self.hass) if e.unique_id in outputs}:
                limits.update(members=lamps, address=address, window=LINKED_BUTTON_WINDOW)
        cue = self.causes.note_report({"kind": "plejd_input", "name": name}, **limits)
        if self.causes.late_report(cue, self.journal.recent):
            self.journal.save()

    def _on_motion(self, old: State, new: State) -> None:
        """A Plejd motion sensor went on or off. This counts only while its messages are not heard."""
        if old.state == new.state or new.state in IGNORED_STATES:
            return
        if (reg := plejd_entry(self.hass, new.entity_id)) is None:
            return
        if new.attributes.get("device_class") != "motion":
            return
        stopped = old.state == "on" and new.state == "off"
        if not stopped and new.state != "on":
            return
        # The messages are the better clock: they also come while the sensor is already "on".
        heard = self._heard.get(new.entity_id)
        if heard is not None and time.monotonic() - heard <= MOTION_COOLDOWN.total_seconds() + NO_MOTION_TOLERANCE:
            return
        self._note_motion(reg, new, new.last_changed - MOTION_COOLDOWN if stopped else None, report=not stopped)

    def _on_motion_message(self, address: int) -> None:
        """A motion message on the mesh."""
        for reg in er.async_get(self.hass).entities.values():
            if reg.platform != "plejd" or reg.domain != "binary_sensor":
                continue
            state = self.hass.states.get(reg.entity_id)
            if state is None or state.attributes.get("device_class") != "motion":
                continue
            if site.input_address(self.hass, reg.unique_id) != address:
                continue
            now, before = time.monotonic(), self._heard.get(reg.entity_id)
            self._heard[reg.entity_id] = now
            repeat = before is not None and now - before <= MOTION_COOLDOWN.total_seconds()
            self._note_motion(reg, state, dt_util.utcnow(), report=True, repeat=repeat)

    def _note_motion(self, reg, state: State, last, *, report: bool, repeat: bool = False) -> None:
        """`last`: when motion was last seen, None while only Home Assistant's "on" is known."""
        name = friendly_name(state)
        outputs = site.sensor_outputs(self.hass, reg.unique_id)
        lamps = {e.entity_id for e in plejd_lamps(self.hass) if e.unique_id in outputs} or None
        room = room_of(self.hass, state.entity_id)
        self.causes.note_motion(state.entity_id, Motion(last, {"kind": "plejd_nomotion", "name": name}, lamps, room))
        if not report:
            return
        source = {"kind": "plejd_motion", "name": name}
        if lamps is not None:
            self.causes.note_motion_report(source, window=MOTION_WINDOW, want="on", members=lamps, repeat=repeat)
        elif room:
            self.causes.note_motion_report(source, window=MOTION_WINDOW, want="on", room=room, repeat=repeat)
        else:
            self.causes.note_motion_report(source, repeat=repeat)

    def _save_motion(self) -> None:
        if self._motion_loaded:
            self._motion_store.async_delay_save(lambda: {"motion": self.causes.saved_motion()}, 10)

    # ---- plejd_panel.trigger ------------------------------------------------------------------

    @callback
    def async_trigger(self, data: dict[str, Any]) -> None:
        """Note that something outside Plejd set off a change of these lamps. Switches nothing."""
        lamps: set[str] = set()
        for entity_id in data.get("lights", []):
            reg = plejd_entry(self.hass, entity_id)
            if reg is None or reg.domain not in LAMP_DOMAINS:
                _LOGGER.warning("plejd_panel.trigger: %s is not a hass-plejd light or switch", entity_id)
                continue
            lamps.add(entity_id)
        if scene := data.get("scene"):
            reg = plejd_entry(self.hass, scene)
            found = scene_lamps(self.hass, reg.unique_id) if reg and reg.domain in ("scene", "event") else None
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
        used = self.causes.late_trigger(cause, lamps, want, self.journal.recent)
        if used:
            self.journal.save()
        self.causes.note_trigger(cause, lamps, want, SCENE_WINDOW if scene else CAUSE_WINDOW, used)
        if want != "off":
            # Called on every detection, so this is the time the lamp's Plejd timer counts from.
            timer = "trigger_nomotion" if data["kind"] == "motion" else "trigger_timer"
            key = ("trigger", cause.get("system"), cause["name"], frozenset(lamps))
            self.causes.note_motion(key, Motion(dt_util.utcnow(), {**cause, "kind": timer}, lamps, None))
