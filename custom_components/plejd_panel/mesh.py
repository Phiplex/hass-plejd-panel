"""The mesh messages hass-plejd receives: kept briefly, attached to unexplained log rows, put into words.

hass-plejd's manager hands each message to one method, `lastdata_callback`. It is wrapped here to take a copy;
nothing is changed or sent. That method is private to pyplejd, so if it is ever missing the log simply works
without messages. pyplejd passes on every received message except read requests (type 02).

What the messages mean is in plejd_words.py, shared with pyplejd-ble-log.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from homeassistant.core import HomeAssistant

from . import plejd_words as words
from .const import HASS_PLEJD_DOMAIN, MESH_AFTER, MESH_BEFORE, MESH_KEEP, MESH_MAX, MESH_ORDER_EARLY
from .plejd_words import CMD_ASK_BUTTONS, CMD_BUTTON, CMD_CLOCK, CMD_ORDER, CMD_SCENE, CMD_SENSOR, LEVEL_COMMANDS, parts

_LOGGER = logging.getLogger(__name__)


class Mesh:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.messages: deque[tuple[float, bytes]] = deque(maxlen=2000)  # (monotonic, message), oldest first
        self._hooks: list[tuple[Any, Any, Any]] = []  # manager, its own method, ours
        self._active = True
        self.on_motion: Callable[[int], None] | None = None  # told the address of each motion message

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
        to, command, payload = parts(data)
        if command == CMD_SENSOR and self.on_motion and words.is_motion(payload):
            self.on_motion(to)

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
            if command in (CMD_ASK_BUTTONS, CMD_CLOCK) or (command in LEVEL_COMMANDS and to not in own):
                continue
            picked.append([round(t - when, 1), data.hex()])
        return picked[-MESH_MAX:]

    # ---- words --------------------------------------------------------------------------------

    def describe(self, row: dict[str, Any]) -> list[dict[str, Any]]:
        """A row's saved messages in words, with the names Home Assistant has."""
        book = words.address_book(self.hass, words.entity_names(self.hass))
        own = book.listens(row.get("uid", ""))
        base = row.get("t_seen", row["t"])
        out = []
        for offset, hexed in row.get("mesh", []):
            data = bytes.fromhex(hexed)
            fields, bits, _, _ = words.anatomy(book, "rx", data)
            out.append(
                {
                    "t": _shift(base, offset),
                    "offset": offset,
                    "hex": hexed,
                    "text": words.describe(book, "rx", data),
                    "mine": _mine(book, own, data),
                    "fields": fields,
                    "bits": bits,
                }
            )
        return out


def _shift(iso: str, seconds: float) -> str:
    return (datetime.fromisoformat(iso) + timedelta(seconds=seconds)).isoformat()


def _mine(book: words.AddressBook, own: set[int], data: bytes) -> bool:
    """Whether a message concerns the lamp that listens to `own`: sent to it, from its button, or its scene."""
    to, command, payload = parts(data)
    if command == CMD_BUTTON and len(payload) >= 2:
        return bool(own & book.button_addresses(payload[0], payload[1]))
    if command == CMD_SCENE and payload:
        return bool(own & book.scene(payload[0] & 0x7F)[1])
    return to in own
