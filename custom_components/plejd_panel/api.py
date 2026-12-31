"""The plejd_panel.trigger action and the websocket commands of the Log tab."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .activity import PlejdActivityLog
from .const import DATA_ACTIVITY, DOMAIN, MAX_ENTRIES
from .journal import utc

TRIGGER_KINDS = ("motion", "light_level", "wind", "other")
_HHMM = vol.Match(r"^([01]\d|2[0-3]):[0-5]\d$")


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


def _log_or_error(hass: HomeAssistant, connection, msg) -> PlejdActivityLog | None:
    log = hass.data.get(DATA_ACTIVITY)
    if log is None:
        connection.send_error(msg["id"], "not_loaded", "Plejd dashboard is not loaded")
    return log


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
    if (log := _log_or_error(hass, connection, msg)) is None:
        return
    try:
        start = utc(msg["start"]) if msg.get("start") else None
        end = utc(msg["end"]) if msg.get("end") else None
    except ValueError:
        connection.send_error(msg["id"], "invalid_time", "start/end must be ISO times")
        return
    log.journal.prune()
    picked = sorted(
        (
            e
            for e in reversed(log.entries)
            if (start is None or utc(e["t"]) >= start) and (end is None or utc(e["t"]) < end)
        ),
        key=lambda e: utc(e["t"]),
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
                _listed(
                    {**e, "source": {**e["source"], "name": names[e["source"]["user_id"]]}}
                    if e["source"].get("user_id")
                    else e
                )
                for e in entries
            ],
            "more": len(picked) > len(entries),
            "oldest": log.entries[0]["t"] if log.entries else None,
        },
    )


def _listed(entry: dict[str, Any]) -> dict[str, Any]:
    """A row for the list: only how many mesh messages it has; they are fetched when the row is opened."""
    if "mesh" not in entry or entry["source"].get("kind") != "external":
        return {k: v for k, v in entry.items() if k not in ("mesh", "uid")}
    return {**{k: v for k, v in entry.items() if k != "uid"}, "mesh": len(entry["mesh"])}


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): "plejd_panel/activity/mesh", vol.Required("t"): str, vol.Required("entity_id"): str}
)
@callback
def ws_mesh(hass: HomeAssistant, connection, msg) -> None:
    if (log := _log_or_error(hass, connection, msg)) is None:
        return
    connection.send_result(msg["id"], {"messages": log.messages(msg["t"], msg["entity_id"])})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "plejd_panel/activity/alerts/get"})
@websocket_api.async_response
async def ws_alerts_get(hass: HomeAssistant, connection, msg) -> None:
    if (log := _log_or_error(hass, connection, msg)) is None:
        return
    unusable = {"persistent_notification", "send_message"}
    services = sorted(svc for svc in hass.services.async_services().get("notify", {}) if svc not in unusable)
    connection.send_result(msg["id"], {"alerts": log.watch.settings, "notify_services": services})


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
    if (log := _log_or_error(hass, connection, msg)) is None:
        return
    known = set(hass.services.async_services().get("notify", {})) | set(log.watch.settings["targets"])
    if unknown := [t for t in msg["alerts"]["targets"] if t not in known]:
        connection.send_error(msg["id"], "unknown_target", f"Unknown notify service: {', '.join(unknown)}")
        return
    await log.watch.async_set(msg["alerts"])
    connection.send_result(msg["id"], {"alerts": log.watch.settings})


def async_register(hass: HomeAssistant) -> None:
    @callback
    def trigger(call: ServiceCall) -> None:
        log: PlejdActivityLog | None = hass.data.get(DATA_ACTIVITY)
        if log is None:
            raise ServiceValidationError("Plejd dashboard is not loaded")
        log.async_trigger(dict(call.data))

    hass.services.async_register(DOMAIN, "trigger", trigger, schema=TRIGGER_SCHEMA)
    websocket_api.async_register_command(hass, ws_list)
    websocket_api.async_register_command(hass, ws_mesh)
    websocket_api.async_register_command(hass, ws_alerts_get)
    websocket_api.async_register_command(hass, ws_alerts_set)
