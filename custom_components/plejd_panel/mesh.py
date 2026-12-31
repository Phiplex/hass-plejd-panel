"""The mesh messages hass-plejd receives: kept briefly, attached to unexplained log rows, put into words.

hass-plejd's manager hands each message to one method, `lastdata_callback`. It is wrapped here to take a copy;
nothing is changed or sent. That method is private to pyplejd, so if it is ever missing the log simply works
without messages.

A message is: address, version, type, command (2 bytes), payload.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from datetime import datetime, timedelta
from typing import Any

from homeassistant.core import HomeAssistant

from . import site
from .const import HASS_PLEJD_DOMAIN, MESH_AFTER, MESH_BEFORE, MESH_KEEP, MESH_MAX, MESH_ORDER_EARLY

_LOGGER = logging.getLogger(__name__)

CMD_REARM, CMD_BUTTON, CMD_CLOCK, CMD_SCENE = 0x0015, 0x0016, 0x001B, 0x0021
CMD_ORDER, CMD_LEVEL, CMD_LEVEL_2, CMD_SENSOR = 0x0097, 0x0098, 0x00C8, 0x0420


def parts(data: bytes) -> tuple[int, int, bytes]:
    """Address, command and payload of a message."""
    return data[0], int.from_bytes(data[3:5], "big"), data[5:]


class Mesh:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.messages: deque[tuple[float, bytes]] = deque(maxlen=2000)  # (monotonic, message), oldest first
        self._hooks: list[tuple[Any, Any, Any]] = []  # manager, its own method, ours
        self._active = True

    # ---- listening ----------------------------------------------------------------------------

    def attach(self) -> None:
        """Listen to every hass-plejd manager. Cheap, so it is called often: a reload of hass-plejd makes a new one."""
        try:
            for item in self.hass.data.get(HASS_PLEJD_DOMAIN, {}).values():
                manager = item.manager
                if any(hooked is manager for hooked, _, _ in self._hooks):
                    continue
                if (original := getattr(manager, "lastdata_callback", None)) is None:
                    continue
                ours = self._wrap(original)
                manager.lastdata_callback = ours
                self._hooks = [*self._hooks[-4:], (manager, original, ours)]
        except (AttributeError, TypeError):
            _LOGGER.debug("Could not listen to hass-plejd's mesh messages", exc_info=True)

    def _wrap(self, original):
        async def lastdata_callback(data):
            if self._active:
                try:
                    self.note(bytes.fromhex(data.hex))
                except Exception:  # noqa: BLE001 - never get in the way of hass-plejd
                    _LOGGER.debug("Unreadable mesh message", exc_info=True)
            return await original(data)

        return lastdata_callback

    def detach(self) -> None:
        self._active = False
        for manager, original, ours in self._hooks:
            if getattr(manager, "lastdata_callback", None) is ours:
                manager.lastdata_callback = original
        self._hooks = []

    def note(self, data: bytes) -> None:
        if len(data) < 5:
            return
        now = time.monotonic()
        while self.messages and now - self.messages[0][0] > MESH_KEEP:
            self.messages.popleft()
        self.messages.append((now, data))

    # ---- what the button crediting asks ------------------------------------------------------

    def order(self, address: int, since: float) -> tuple[float, str] | None:
        """The newest on/off order to a group address after a press: (when, "on" or "off")."""
        for when, data in reversed(self.messages):
            if when < since - MESH_ORDER_EARLY:
                break
            to, command, payload = parts(data)
            if to == address and command == CMD_ORDER and payload:
                return when, "on" if payload[0] else "off"
        return None

    def superseded(self, after: float, addresses: set[int]) -> bool:
        """Whether a scene, or another order to one of these addresses, came after that moment."""
        for when, data in reversed(self.messages):
            if when <= after:
                break
            to, command, _ = parts(data)
            if command == CMD_SCENE or (command == CMD_ORDER and to in addresses):
                return True
        return False

    # ---- what a log row keeps -----------------------------------------------------------------

    def around(self, when: float, own: set[int]) -> list[list[Any]]:
        """The messages around a change, as [seconds from it, hex]. `own`: the addresses the lamp listens to.

        Other lamps' level reports, the clock and the button re-arming are left out: they explain nothing."""
        picked = []
        for t, data in self.messages:
            if not -MESH_BEFORE <= t - when <= MESH_AFTER:
                continue
            to, command, _ = parts(data)
            if command in (CMD_REARM, CMD_CLOCK) or (command in (CMD_LEVEL, CMD_LEVEL_2) and to not in own):
                continue
            picked.append([round(t - when, 1), data.hex()])
        return picked[-MESH_MAX:]

    # ---- words --------------------------------------------------------------------------------

    def describe(self, row: dict[str, Any], names: dict[str, str]) -> list[dict[str, Any]]:
        """A row's saved messages in words. `names` maps hass-plejd unique_ids to entity names."""
        book = site.address_book(self.hass, names)
        own = book.listens(row.get("uid", ""))
        base = row.get("t_seen", row["t"])
        out = []
        for offset, hexed in row.get("mesh", []):
            data = bytes.fromhex(hexed)
            text, mine = _words(book, own, *parts(data))
            out.append({"t": _shift(base, offset), "offset": offset, "hex": hexed, "text": text, "mine": mine})
        return out


def _shift(iso: str, seconds: float) -> str:
    return (datetime.fromisoformat(iso) + timedelta(seconds=seconds)).isoformat()


def _words(book: site.AddressBook, own: set[int], to: int, command: int, payload: bytes) -> tuple[str, bool]:
    """One message as a sentence, and whether it concerns the lamp that listens to `own`."""
    mine = to in own
    state = ("on" if payload[0] else "off") if payload else "?"
    if command == CMD_ORDER:
        return f"Order to {book.target(to)}: {state}", mine
    if command in (CMD_LEVEL, CMD_LEVEL_2):
        level = f", {round(payload[2] * 100 / 255)}%" if state == "on" and len(payload) > 2 else ""
        return f"{book.target(to)} reports: {state}{level}", mine
    if command == CMD_BUTTON and len(payload) >= 2:
        device, button = payload[0], payload[1]
        action = "released" if len(payload) >= 3 and payload[-1] == 0 else "pressed"
        return f"{book.button(device, button)} {action}", bool(own & book.button_addresses(device, button))
    if command == CMD_SCENE and payload:
        index, off = payload[0] & 0x7F, bool(payload[0] & 0x80)
        by = ""
        if to == 2 and len(payload) >= 4:
            by = {1: " (started by an input)", 2: " (started by a schedule)"}.get(payload[3], "")
        elif to == 0:
            by = " (probably from the Plejd app)"
        name, lamps = book.scene(index)
        return f"Scene {name}{' off' if off else ''}{by}", bool(own & lamps)
    if command == CMD_SENSOR:
        return f"Report from {book.target(to)}", mine
    return f"Message of unknown type 0x{command:04x}, address {to} ({book.target(to)})", mine
