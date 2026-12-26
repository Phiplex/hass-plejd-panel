"""Activity log for the dashboard's Log tab, built from Home Assistant's own state changes.

Logs on/off and dimming of hass-plejd lights and switches (and alarm panels), with where each change came
from. Home Assistant's context says when it came from a person, automation or script. For changes from outside
Home Assistant the source is guessed from what Plejd reported just before: a wall-panel button press, a motion
sensor or a scene activation (all "likely"); otherwise it is "outside Home Assistant". Kept in its own Store so
the log survives restarts and recorder purges.
"""

from __future__ import annotations

import logging
import time
from collections import OrderedDict
from datetime import UTC, datetime, timedelta
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN, HASS_PLEJD_DOMAIN

_LOGGER = logging.getLogger(__name__)

DATA_ACTIVITY = f"{DOMAIN}_activity"
RETENTION = timedelta(days=30)
MAX_ENTRIES = 50000
DIM_SETTLE = 3.0  # a dim is finished once the level has stayed put this long
# How long after a Plejd button press, motion or scene a light change is credited to it.
TRIGGER_WINDOW = 3.0
# An event entity restores its last event after a restart or reconnect; older timestamps are not news.
MAX_EVENT_AGE = timedelta(seconds=30)
# Plejd's hidden scene for a schedule's night mode is named "<schedule> Nattläge".
NIGHT_SUFFIX = " Nattläge"
NIGHT_MAX = timedelta(hours=24)
_TRACKED_DOMAINS = ("light", "switch")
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
        self._store: Store = Store(hass, 1, f"{_STORE_KEY}.{entry.entry_id}")
        self._alert_store: Store = Store(hass, 1, f"{_ALERT_STORE_KEY}.{entry.entry_id}")
        self.entries: list[dict[str, Any]] = []  # oldest first
        self._runs: OrderedDict[str, tuple[float, dict[str, str]]] = hass.data.setdefault(_DATA_RUNS, OrderedDict())
        self._calls: OrderedDict[str, float] = hass.data.setdefault(_DATA_CALLS, OrderedDict())
        self._can_save = False  # off until the stored log has been read: saving after a failed read would replace it
        self._dims: dict[str, tuple[float, dict[str, Any]]] = {}
        self._triggers: list[tuple[float, dict[str, Any]]] = []  # recent Plejd button/motion/scene reports
        self._scene_call: tuple[float, dict[str, Any]] | None = None  # a scene run from HA: when, by whom
        self._nights: dict[str, datetime] = {}  # schedules now in night mode: name -> start
        self.alerts: dict[str, Any] = dict(DEFAULT_ALERTS)
        self._unsubs: list = []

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

    def _note_trigger(self, source: dict[str, Any]) -> None:
        now = time.monotonic()
        self._triggers = [(t, s) for t, s in self._triggers if now - t <= TRIGGER_WINDOW][-20:]
        self._triggers.append((now, source))

    def _recent_trigger(self, since: float | None = None) -> dict[str, Any] | None:
        """The newest Plejd report within the window (and after `since`, if given)."""
        now = time.monotonic()
        for t, source in reversed(self._triggers):
            if now - t <= TRIGGER_WINDOW and (since is None or t > since):
                return dict(source)
        return None

    def _source(self, state, tracked_light: bool) -> dict[str, Any]:
        ha = self._ha_source(state.context)
        called = self._calls.get(state.context.id)
        if ha:
            # HA keeps a call's context on the entity for a few seconds, so a wall switch pressed just after
            # an HA command would wear that command's context: a Plejd report after the call explains it better.
            if called is not None and (trigger := self._recent_trigger(since=called)):
                return trigger
            return ha
        if not tracked_light:  # an alarm panel: its own integration may know who changed it
            changed_by = state.attributes.get("changed_by")
            return {"kind": "alarm", "name": changed_by} if changed_by else {"kind": "external"}
        if self._scene_call and time.monotonic() - self._scene_call[0] <= TRIGGER_WINDOW * 2:
            return dict(self._scene_call[1])
        return self._recent_trigger() or {"kind": "external"}

    # ---- state changes -------------------------------------------------------------------------

    def _plejd_entry(self, entity_id: str) -> er.RegistryEntry | None:
        reg = er.async_get(self.hass).async_get(entity_id)
        return reg if reg is not None and reg.platform == HASS_PLEJD_DOMAIN else None

    @callback
    def _on_state_changed(self, event) -> None:
        old, new = event.data.get("old_state"), event.data.get("new_state")
        if old is None or new is None:
            return
        entity_id = new.entity_id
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
        if reg is not None and (room := self._room_name(reg)):
            entry["room"] = room
        if reg is not None and (pct := _pct(new)) is not None:
            entry["brightness"] = pct
        self._add(entry)
        self._maybe_alert(entry)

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
                self._note_trigger(self._scene_source((reg.original_name or name).removesuffix(" activated"), reg))
            elif event_type == "deactivated":
                scene = (reg.original_name or name).removesuffix(" deactivated")
                self._nights.pop(scene, None)
                self._note_trigger({"kind": "plejd_schedule", "name": f"{scene} (off)"})
        elif new.attributes.get("device_class") == "motion" and new.state == "on":
            self._note_trigger({"kind": "plejd_motion", "name": name})

    def _scene_source(self, scene: str, reg: er.RegistryEntry) -> dict[str, Any]:
        """Tell night mode, a schedule turning on and an ordinary scene apart."""
        now = dt_util.utcnow()
        if scene.endswith(NIGHT_SUFFIX):
            base = scene.removesuffix(NIGHT_SUFFIX)
            self._nights[base] = now
            return {"kind": "plejd_schedule", "name": f"{base} (night mode start)"}
        if (start := self._nights.pop(scene, None)) and now - start < NIGHT_MAX:
            return {"kind": "plejd_schedule", "name": f"{scene} (night mode end)"}
        # Only schedules turn off, so a scene that has ever done so is a schedule.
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
            "source": self._source(new, True),
        }
        if room := self._room_name(reg):
            entry["room"] = room
        self._dims[new.entity_id] = (now, entry)
        self._add(entry)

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
    "plejd_motion": "Plejd motion sensor: {name} (likely)",
    "alarm": "Changed by {name}",
}


def describe_source(source: dict[str, Any]) -> str:
    """A source as plain English (notifications; the dashboard has its own translations)."""
    return _SOURCE_TEXT.get(source.get("kind", ""), "Outside Home Assistant").format(name=source.get("name", ""))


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
    picked = [
        e
        for e in reversed(log.entries)
        if (start is None or _utc(e["t"]) >= start) and (end is None or _utc(e["t"]) < end)
    ]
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
    websocket_api.async_register_command(hass, ws_list)
    websocket_api.async_register_command(hass, ws_alerts_get)
    websocket_api.async_register_command(hass, ws_alerts_set)


async def async_remove_store(hass: HomeAssistant, entry_id: str) -> None:
    """Delete a removed entry's log and alert settings."""
    await Store(hass, 1, f"{_STORE_KEY}.{entry_id}").async_remove()
    await Store(hass, 1, f"{_ALERT_STORE_KEY}.{entry_id}").async_remove()
