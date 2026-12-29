# Installing and updating

1. Install hass-plejd and set it up. Check that your Plejd rooms appear as Areas and that the lights are in them.
2. Do not install ha-plejd: it uses the same domain `plejd` and would clash.
3. In HACS, add this repository as a custom repository (integration) and download it. Or copy
   `custom_components/plejd_panel` into `<config>/custom_components/`.
4. Restart Home Assistant.
5. Settings > Devices & services > Add integration > "Plejd Dashboard (for hass-plejd)".
6. Reload the browser page. "Plejd" appears in the sidebar (admin users only).
7. Update: download the new version in HACS, restart Home Assistant, then reload the browser page.
