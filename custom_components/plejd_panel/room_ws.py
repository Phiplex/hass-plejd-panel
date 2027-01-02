"""Backend for the Devices tab, built only from Home Assistant's registries.

hass-plejd gives every device `suggested_area` = its Plejd room, so Home Assistant creates an area per room.
A "room" here is therefore an HA area that contains at least one light of the hass-plejd integration.
Nothing is read from Plejd's cloud or BLE: names and rooms are changed in Home Assistant only.
"""

from __future__ import annotations

import asyncio

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store

from .const import DOMAIN, HASS_PLEJD_DOMAIN

LIGHT_STYLES = (
    "bulb", "pendant", "spot", "ceiling", "strip", "table", "floor", "wall",
    "downlight", "chandelier", "lantern", "ground", "post",
)  # fmt: skip
ROOM_SIZES = (1, 2, 3)
_STYLES_KEY = f"{DOMAIN}.light_styles"
_LAYOUT_KEY = f"{DOMAIN}.room_layout"
_LOCK = f"{DOMAIN}_lock"


def plejd_lights(hass: HomeAssistant) -> list[er.RegistryEntry]:
    """Every enabled light entity registered by hass-plejd."""
    reg = er.async_get(hass)
    return [
        e
        for e in reg.entities.values()
        if e.platform == HASS_PLEJD_DOMAIN and e.domain == "light" and not e.disabled_by
    ]


def _area_of(hass: HomeAssistant, entry: er.RegistryEntry) -> str | None:
    if entry.area_id:
        return entry.area_id
    if entry.device_id and (dev := dr.async_get(hass).async_get(entry.device_id)):
        return dev.area_id
    return None


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "plejd_panel/rooms"})
@websocket_api.async_response
async def ws_rooms(hass: HomeAssistant, connection, msg) -> None:
    areas = ar.async_get(hass)
    rooms: dict[str, dict] = {}
    for e in plejd_lights(hass):
        area_id = _area_of(hass, e)
        if area_id is None or (area := areas.async_get_area(area_id)) is None:
            continue
        room = rooms.setdefault(
            area_id, {"room_id": area_id, "name": area.name, "entity_id": None, "lights": []}
        )
        room["lights"].append(e.entity_id)
    for room in rooms.values():
        room["lights"].sort()
    connection.send_result(msg["id"], {"rooms": sorted(rooms.values(), key=lambda r: r["name"].lower())})


def _by_entity_id(hass: HomeAssistant, stored: dict[str, str]) -> dict[str, str]:
    ids = {e.unique_id: e.entity_id for e in plejd_lights(hass)}
    return {ids[uid]: style for uid, style in stored.items() if uid in ids}


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "plejd_panel/light_styles/get"})
@websocket_api.async_response
async def ws_styles_get(hass: HomeAssistant, connection, msg) -> None:
    stored = await Store(hass, 1, _STYLES_KEY).async_load() or {}
    connection.send_result(msg["id"], {"styles": _by_entity_id(hass, stored), "available": list(LIGHT_STYLES)})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "plejd_panel/light_styles/set",
        vol.Required("entity_id"): str,
        vol.Required("style"): vol.Any(None, vol.In(LIGHT_STYLES)),
    }
)
@websocket_api.async_response
async def ws_styles_set(hass: HomeAssistant, connection, msg) -> None:
    reg_entry = er.async_get(hass).async_get(msg["entity_id"])
    if reg_entry is None:
        connection.send_error(msg["id"], "not_found", "Unknown light")
        return
    store = Store(hass, 1, _STYLES_KEY)
    async with hass.data.setdefault(_LOCK, asyncio.Lock()):
        stored = dict(await store.async_load() or {})
        if msg["style"] is None:
            stored.pop(reg_entry.unique_id, None)
        else:
            stored[reg_entry.unique_id] = msg["style"]
        await store.async_save(stored)
    connection.send_result(msg["id"], {"styles": _by_entity_id(hass, stored)})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "plejd_panel/room_layout/get"})
@websocket_api.async_response
async def ws_layout_get(hass: HomeAssistant, connection, msg) -> None:
    layout = await Store(hass, 1, _LAYOUT_KEY).async_load() or {}
    connection.send_result(msg["id"], {"order": layout.get("order", []), "sizes": layout.get("sizes", {})})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "plejd_panel/room_layout/set",
        vol.Required("order"): [str],
        vol.Required("sizes"): {str: vol.In(ROOM_SIZES)},
    }
)
@websocket_api.async_response
async def ws_layout_set(hass: HomeAssistant, connection, msg) -> None:
    layout = {"order": msg["order"], "sizes": msg["sizes"]}
    await Store(hass, 1, _LAYOUT_KEY).async_save(layout)
    connection.send_result(msg["id"], layout)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): "plejd_panel/lights/rename", vol.Required("entity_id"): str, vol.Required("name"): str}
)
@websocket_api.async_response
async def ws_rename_light(hass: HomeAssistant, connection, msg) -> None:
    """Rename in Home Assistant only (the name in the Plejd app is not touched)."""
    name = msg["name"].strip()
    reg = er.async_get(hass)
    entry = reg.async_get(msg["entity_id"])
    if not name:
        connection.send_error(msg["id"], "name_required", "Name is required")
        return
    if entry is None or entry not in plejd_lights(hass):
        connection.send_error(msg["id"], "not_found", "Not a hass-plejd light")
        return
    reg.async_update_entity(entry.entity_id, name=name)
    connection.send_result(msg["id"], {"name": name})


async def _all_off(call: ServiceCall) -> None:
    hass = call.hass
    ids = [e.entity_id for e in plejd_lights(hass)]
    if ids:
        await hass.services.async_call("light", "turn_off", {"entity_id": ids}, blocking=True, context=call.context)


async def _update_room(call: ServiceCall) -> None:
    areas = ar.async_get(call.hass)
    if areas.async_get_area(call.data["room_id"]) is None:
        raise ServiceValidationError(f"Unknown room: {call.data['room_id']}")
    areas.async_update(call.data["room_id"], name=call.data["title"])


def async_register(hass: HomeAssistant) -> None:
    for cmd in (ws_rooms, ws_styles_get, ws_styles_set, ws_layout_get, ws_layout_set, ws_rename_light):
        websocket_api.async_register_command(hass, cmd)
    hass.services.async_register(DOMAIN, "all_off", _all_off)
    hass.services.async_register(
        DOMAIN, "update_room", _update_room, vol.Schema({vol.Required("room_id"): str, vol.Required("title"): str})
    )
