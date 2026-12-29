"""The integration as Home Assistant runs it: set up, websocket commands, the action, unload, remove."""

from unittest.mock import AsyncMock, patch

from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry


async def test_setup_commands_and_action(hass, hass_ws_client, hass_storage):
    lamp = er.async_get(hass).async_get_or_create("light", "plejd", "l:O:0", suggested_object_id="lamp").entity_id
    hass.states.async_set(lamp, "off", {})
    entry = MockConfigEntry(domain="plejd_panel", data={})
    entry.add_to_hass(hass)
    with patch("custom_components.plejd_panel.async_register_panel", AsyncMock()), patch(
        "custom_components.plejd_panel.async_unregister_panel"
    ), patch("homeassistant.loader.Integration.dependencies", new=[]), patch(
        "homeassistant.loader.Integration.after_dependencies", new=[]
    ):
        from homeassistant.setup import async_setup_component

        assert await async_setup_component(hass, "http", {})
        client = await hass_ws_client(hass)  # sets up http and websocket_api
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        await hass.services.async_call("plejd_panel", "trigger", {"name": "Hall", "lights": [lamp]}, blocking=True)
        hass.states.async_set(lamp, "on", {})
        await hass.async_block_till_done()

        async def ask(command, **data):
            await client.send_json_auto_id({"type": f"plejd_panel/{command}", **data})
            answer = await client.receive_json()
            assert answer["success"], answer
            return answer["result"]

        rows = (await ask("activity/list"))["entries"]
        assert [(r["state"], r["source"]["kind"]) for r in rows] == [("on", "trigger_other")]
        alerts = (await ask("activity/alerts/get"))["alerts"]
        assert alerts["enabled"] is False
        saved = await ask("activity/alerts/set", alerts={**alerts, "enabled": True})
        assert saved["alerts"]["enabled"] is True
        assert (await ask("rooms"))["rooms"] == []

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert f"plejd_panel.activity.{entry.entry_id}" in hass_storage
        await hass.config_entries.async_remove(entry.entry_id)
        await hass.async_block_till_done()
        assert f"plejd_panel.activity.{entry.entry_id}" not in hass_storage
        assert f"plejd_panel.activity_alerts.{entry.entry_id}" not in hass_storage
