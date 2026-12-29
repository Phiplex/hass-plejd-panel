"""The log rows: building, merging dim steps, keeping 30 days and saving them."""

from __future__ import annotations

import time
from collections import deque
from datetime import UTC, datetime
from typing import Any

from homeassistant.core import HomeAssistant, State
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DIM_SETTLE, DOMAIN, MAX_ENTRIES, RETENTION
from .lamps import friendly_name

_STORE_KEY = f"{DOMAIN}.activity"


def utc(iso: str) -> datetime:
    return datetime.fromisoformat(iso).astimezone(UTC)


def state_row(state: State, t: str, source: dict[str, Any], *, kind: str = "state") -> dict[str, Any]:
    """The fields every row about an entity has."""
    return {
        "t": t,
        "type": kind,
        "entity_id": state.entity_id,
        "name": friendly_name(state),
        "state": state.state,
        "source": source,
    }


def dim_row(state: State, before: int, after: int, source: dict[str, Any]) -> dict[str, Any]:
    return {
        "t": state.last_updated.isoformat(),
        "type": "dim",
        "entity_id": state.entity_id,
        "name": friendly_name(state),
        "state": "on",
        "from": before,
        "to": after,
        "source": source,
    }


class Journal:
    """The newest MAX_ENTRIES rows, oldest first."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self.entries: list[dict[str, Any]] = []
        self.recent: deque[tuple[float, dict[str, Any]]] = deque(maxlen=500)  # newest rows, with when added
        self._store: Store = Store(hass, 1, f"{_STORE_KEY}.{entry_id}")
        self._can_save = False  # off until the stored log has been read: saving after a failed read would replace it
        self._dims: dict[str, tuple[float, dict[str, Any]]] = {}  # dim rows still growing

    async def async_load(self) -> None:
        self.entries = list((await self._store.async_load() or {}).get("entries", []))[-MAX_ENTRIES:]
        self._can_save = True
        self.prune()

    async def async_flush(self) -> None:
        if self._can_save:
            await self._store.async_save({"entries": self.entries})

    def add(self, entry: dict[str, Any], *, history: bool = False) -> None:
        """`history` marks a row about something already over, which a late trigger must not claim."""
        self.entries.append(entry)
        if not history:
            self.recent.append((time.monotonic(), entry))
        self.prune()
        self.save()

    def save(self) -> None:
        """Write to disk shortly; also used after a row has been changed in place."""
        if self._can_save:
            self._store.async_delay_save(lambda: {"entries": self.entries}, 10)

    def prune(self) -> None:
        """Drop entries past the retention window or over the size cap."""
        cutoff = utc((dt_util.now() - RETENTION).isoformat())
        drop = 0
        while drop < len(self.entries) and utc(self.entries[drop]["t"]) < cutoff:
            drop += 1
        if drop := max(drop, len(self.entries) - MAX_ENTRIES):
            del self.entries[:drop]
            self.save()

    # ---- dim steps ----------------------------------------------------------------------------

    def extend_dim(self, entity_id: str, after: int, t_end: str) -> bool:
        """Add a step to the lamp's open dim row. False if there is none (or it has settled)."""
        now = time.monotonic()
        open_dim = self._dims.get(entity_id)
        if open_dim is None or now - open_dim[0] > DIM_SETTLE:
            return False
        row = open_dim[1]
        row["to"], row["t_end"] = after, t_end
        self._dims[entity_id] = (now, row)
        self.save()
        return True

    def open_dim(self, row: dict[str, Any]) -> None:
        self._dims[row["entity_id"]] = (time.monotonic(), row)
        self.add(row)

    def close_dim(self, entity_id: str) -> None:
        self._dims.pop(entity_id, None)


async def async_remove_store(hass: HomeAssistant, entry_id: str) -> None:
    await Store(hass, 1, f"{_STORE_KEY}.{entry_id}").async_remove()
