"""One-click config flow, with one optional setting under Configure."""

from __future__ import annotations

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, OptionsFlow
from homeassistant.core import callback

from .const import CONF_FADE_END_ONLY, DOMAIN


class PlejdPanelConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return PlejdPanelOptionsFlow()

    async def async_step_user(self, user_input=None):
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        if user_input is not None:
            return self.async_create_entry(title="Plejd Dashboard", data={})
        return self.async_show_form(step_id="user")


class PlejdPanelOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        current = self.config_entry.options.get(CONF_FADE_END_ONLY, False)
        return self.async_show_form(
            step_id="init", data_schema=vol.Schema({vol.Required(CONF_FADE_END_ONLY, default=current): bool})
        )
