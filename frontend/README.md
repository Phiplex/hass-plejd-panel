# The dashboard's source

This is the sidebar dashboard of [8408323/ha-plejd](https://github.com/8408323/ha-plejd) v0.18.0 (MIT, see
`LICENSE.ha-plejd`), with the changes plejd_panel needs. It is built into `custom_components/plejd_panel/www/panel.js`,
which is what Home Assistant loads. HACS installs only `custom_components/`, so this folder is never installed.

## Build

Needs Node 22.

    cd frontend
    npm ci
    npm run build

`package-lock.json` pins every tool, so the same source gives the same `panel.js`. (Checked: ha-plejd's own v0.18.0
source builds byte for byte into the `panel.js` it publishes.)

## What is changed from ha-plejd

The commit "frontend: the dashboard source of 8408323/ha-plejd v0.18.0, unchanged" holds the original; the commits
after it show every change (`git diff <that commit> -- frontend`):

- The element is called `plejd-panel-lite`, so it never clashes with ha-plejd's `plejd-panel`.
- The commands and actions are plejd_panel's (`plejd_panel/...`) instead of ha-plejd's (`plejd/...`).
- Only the Devices and Log tabs are shown. The other tabs need ha-plejd's own backend; their code is left in place,
  unused, so that a newer ha-plejd version is easier to take in.
- Log: the sources plejd_panel adds (no motion, triggers from `plejd_panel.trigger`, a cause added to a scene or
  automation), a source filter for triggers, reloading every minute, filters remembered in the browser with a Reset filters button, and "Outside Home Assistant" rows that open to
  show their mesh messages in words and byte by byte, with a link to pyplejd-ble-log at that time when it is installed.
- Texts for these in all six languages, and their styles.
- `index.html` (the `npm run dev` preview with a made-up Home Assistant) uses the same names.

## Taking in a newer ha-plejd version

Replace the folder with the new version's `frontend/`, keep this README, apply the same changes again, build, and
check the Devices and Log tabs.
