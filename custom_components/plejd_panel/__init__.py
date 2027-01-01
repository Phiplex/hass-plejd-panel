"""Plejd sidebar dashboard (from 8408323/ha-plejd) running on top of thomasloven/hass-plejd."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from . import api, journal, nightwatch, room_ws
from .activity import PlejdActivityLog, motion_store
from .const import DATA_ACTIVITY, DOMAIN
from .panel import async_register_panel, async_unregister_panel

_WS = f"{DOMAIN}_ws"


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if not hass.data.get(_WS):
        room_ws.async_register(hass)
        api.async_register(hass)
        hass.data[_WS] = True
    log = PlejdActivityLog(hass, entry)
    await log.async_load()
    log.async_start()
    hass.data[DATA_ACTIVITY] = log
    await async_register_panel(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if log := hass.data.pop(DATA_ACTIVITY, None):
        await log.async_stop()
    async_unregister_panel(hass)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete a removed entry's log and alert settings."""
    await journal.async_remove_store(hass, entry.entry_id)
    await nightwatch.async_remove_store(hass, entry.entry_id)
    await motion_store(hass, entry.entry_id).async_remove()
