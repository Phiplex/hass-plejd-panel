"""Night watch: notify about a light going on (or an alarm change) inside a time window."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

_STORE_KEY = f"{DOMAIN}.activity_alerts"
DEFAULT_ALERTS: dict[str, Any] = {
    "enabled": False,
    "start": "23:00",
    "end": "06:00",
    "targets": [],
    "persistent": True,
    "ignore": ["automation", "script", "plejd_schedule"],
    "alarm": False,
}
# A source as plain English (notifications; the dashboard has its own translations).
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


def describe_source(source: dict[str, Any]) -> str:
    kind = source.get("kind", "")
    system = source.get("system", "" if kind.startswith("trigger_") else "Plejd")
    name = source.get("name", "")
    if kind.startswith("trigger_"):
        name, system = " ".join(part for part in (system, name) if part), ""
        if source.get("value"):
            name = f"{name}, {source['value']}"
    text = _SOURCE_TEXT.get(kind, "Outside Home Assistant").format(name=name, system=system).replace("  ", " ")
    return f"{text} · {describe_source(source['cause'])}" if source.get("cause") else text


def _in_window(hhmm: str, start: str, end: str) -> bool:
    """Whether a time of day falls in [start, end); a window like 23:00-06:00 crosses midnight."""
    return start <= hhmm < end if start <= end else (hhmm >= start or hhmm < end)


class NightWatch:
    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self.hass = hass
        self.settings: dict[str, Any] = dict(DEFAULT_ALERTS)
        self._store: Store = Store(hass, 1, f"{_STORE_KEY}.{entry_id}")

    async def async_load(self) -> None:
        self.settings = {**DEFAULT_ALERTS, **(await self._store.async_load() or {})}

    async def async_set(self, settings: dict[str, Any]) -> None:
        self.settings = {**DEFAULT_ALERTS, **settings}
        await self._store.async_save(self.settings)

    def check(self, entry: dict[str, Any]) -> None:
        """Send an alert if this row calls for one."""
        cfg = self.settings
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
        self.hass.async_create_task(self._async_send(entry, local, cfg))

    async def _async_send(self, entry: dict[str, Any], local: datetime, cfg: dict[str, Any]) -> None:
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


async def async_remove_store(hass: HomeAssistant, entry_id: str) -> None:
    await Store(hass, 1, f"{_STORE_KEY}.{entry_id}").async_remove()
