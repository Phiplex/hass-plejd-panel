"""Serve www/panel.js and add the sidebar entry."""

from __future__ import annotations

from pathlib import Path

from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant

from .const import DOMAIN

PANEL_URL_PATH = "plejd-dashboard"
PANEL_STATIC_URL = "/plejd_panel_static"
WWW = Path(__file__).parent / "www"
_STATIC_KEY = f"{DOMAIN}_static"
_PANEL_KEY = f"{DOMAIN}_panel"


async def async_register_panel(hass: HomeAssistant) -> None:
    if not hass.data.get(_STATIC_KEY):
        await hass.http.async_register_static_paths([StaticPathConfig(PANEL_STATIC_URL, str(WWW), cache_headers=False)])
        hass.data[_STATIC_KEY] = True
    if hass.data.get(_PANEL_KEY):
        return
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=PANEL_URL_PATH,
        webcomponent_name="plejd-panel-lite",
        sidebar_title="Plejd",
        sidebar_icon="mdi:lightbulb-group",
        module_url=f"{PANEL_STATIC_URL}/panel.js?v={int((WWW / 'panel.js').stat().st_mtime)}",
        require_admin=True,
    )
    hass.data[_PANEL_KEY] = True


def async_unregister_panel(hass: HomeAssistant) -> None:
    if hass.data.get(_PANEL_KEY):
        frontend.async_remove_panel(hass, PANEL_URL_PATH, warn_if_unknown=False)
        hass.data[_PANEL_KEY] = False
