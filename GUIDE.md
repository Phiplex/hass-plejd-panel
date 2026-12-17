# Using only the ha-plejd sidebar dashboard together with hass-plejd

Result: a small add-on integration `plejd_panel` that serves ha-plejd's React dashboard (Devices and Log tabs) and feeds it from hass-plejd's lights via Home Assistant's registries. Tested: backend in a real HA test harness (4 tests, incl. the activity log), frontend type-check + build + render in headless Chrome against a fake `hass`. Not tested: your real HA, real Plejd hardware.

## Steps
1. Install hass-plejd (HACS or manual) and set it up as usual. Confirm your Plejd rooms appear as Areas (Settings > Areas) and the lights are assigned to them.
2. Do NOT install ha-plejd. It uses the same domain `plejd` and would clash.
3. Download plejd-panel.zip, unzip, copy `custom_components/plejd_panel` into `<HA config>/custom_components/`. (Or put the whole folder in your own GitHub repo and install via HACS custom repository.)
4. Restart Home Assistant.
5. Settings > Devices & services > Add integration > "Plejd Dashboard (for hass-plejd)". Submit; nothing to configure.
6. Hard-refresh the browser. A "Plejd" entry appears in the sidebar (admin users only).
7. Update later: `scripts/update.sh vX.Y.Z` in the repo (needs git + Node 22), copy the result to HA, restart.

## What works / does not
Works: hero summary, room cards from areas, per-light on/off/brightness (and colour temperature), lamp styles, card order/size, scenes, climate, covers, motion, device health lists (any entity of the hass-plejd platform), "Turn everything off", rename lights and rooms (in HA only).
Missing: Automations/Log/Settings tabs, Add device, holiday mode, room-group lights, connection chip (shows Unknown), Plejd-cloud renames.
