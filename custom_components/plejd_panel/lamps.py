"""Small helpers about hass-plejd's entities: registry entry, room and level."""

from __future__ import annotations

from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import HASS_PLEJD_DOMAIN, LAMP_DOMAINS


def plejd_entry(hass: HomeAssistant, entity_id: str) -> er.RegistryEntry | None:
    """The registry entry, if the entity belongs to hass-plejd."""
    reg = er.async_get(hass).async_get(entity_id)
    return reg if reg is not None and reg.platform == HASS_PLEJD_DOMAIN else None


def plejd_lamps(hass: HomeAssistant) -> list[er.RegistryEntry]:
    """All hass-plejd lights and switches."""
    return [
        e
        for e in er.async_get(hass).entities.values()
        if e.platform == HASS_PLEJD_DOMAIN and e.domain in LAMP_DOMAINS
    ]


def room_name(hass: HomeAssistant, reg: er.RegistryEntry) -> str | None:
    """The room: the Home Assistant area of the entity or its device (hass-plejd sets it from the Plejd room)."""
    area_id = reg.area_id
    if not area_id and reg.device_id and (device := dr.async_get(hass).async_get(reg.device_id)):
        area_id = device.area_id
    area = ar.async_get(hass).async_get_area(area_id) if area_id else None
    return area.name if area else None


def room_of(hass: HomeAssistant, entity_id: str) -> str | None:
    reg = plejd_entry(hass, entity_id)
    return room_name(hass, reg) if reg else None


def percent(state: State) -> int | None:
    brightness = state.attributes.get("brightness")
    return round(brightness / 255 * 100) if isinstance(brightness, int | float) else None


def friendly_name(state: State) -> str:
    return state.attributes.get("friendly_name", state.entity_id)


def dimmable(hass: HomeAssistant, entity_id: str) -> bool:
    state = hass.states.get(entity_id)
    modes = state.attributes.get("supported_color_modes") if state else None
    return entity_id.startswith("light.") and bool(set(modes or ()) - {"onoff"})
