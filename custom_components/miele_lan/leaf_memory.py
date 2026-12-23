"""What each dishwasher's optional DOP2 leaves did, kept across restarts.

A DOP2 read that times out stalls an EK037's whole HTTP server for up to a
minute. The coordinator gives an optional leaf up after a few such misses,
but only until Home Assistant restarts: a restart during a wash used to
probe 2/1585 and 2/131 again, and the stalls made the 2/196 reads that
follow the wash give up too, so water and energy stopped counting for the
rest of it (seen on a G7365, EK037).

This store remembers, per appliance, that a leaf was latched unsupported or
that 2/196 answered. A remembered "unsupported" is forgotten after
FORGET_AFTER, so a firmware update that adds the leaf is found again.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN

STORAGE_KEY = f"{DOMAIN}.leaf_memory"
STORAGE_VERSION = 1
SAVE_DELAY = 10  # seconds
FORGET_AFTER = 30 * 24 * 3600  # seconds

UNSUPPORTED = "unsupported"
ANSWERED = "answered"

_DATA_KEY = f"{DOMAIN}_leaf_memory"
_LOCK_KEY = f"{DOMAIN}_leaf_memory_lock"


class LeafMemory:
    """Leaf outcomes by appliance (fab) and leaf name, with the time seen."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._data: dict[str, dict[str, dict[str, Any]]] = {}

    async def async_load(self) -> None:
        loaded = await self._store.async_load()
        if isinstance(loaded, dict):
            self._data = {
                fab: leaves
                for fab, leaves in loaded.items()
                if isinstance(leaves, dict)
            }

    def get(self, fab: str, now: float | None = None) -> dict[str, str]:
        """Remembered outcomes for one appliance, leaving out expired ones."""
        now = time.time() if now is None else now
        result: dict[str, str] = {}
        for leaf, entry in self._data.get(fab, {}).items():
            if not isinstance(entry, dict):
                continue
            outcome = entry.get("outcome")
            seen = entry.get("at", 0)
            if outcome == UNSUPPORTED and now - seen > FORGET_AFTER:
                continue
            if outcome in (UNSUPPORTED, ANSWERED):
                result[leaf] = outcome
        return result

    def remember(self, fab: str, leaf: str, outcome: str | None) -> None:
        """Keep an outcome, or forget the leaf with None. Saved shortly after."""
        leaves = self._data.setdefault(fab, {})
        if outcome is None:
            if leaves.pop(leaf, None) is None:
                return
        else:
            if leaves.get(leaf, {}).get("outcome") == outcome:
                return
            leaves[leaf] = {"outcome": outcome, "at": time.time()}
        self._store.async_delay_save(lambda: self._data, SAVE_DELAY)


async def async_get_leaf_memory(hass: HomeAssistant) -> LeafMemory:
    """The one LeafMemory of this Home Assistant, loaded on first use."""
    if (memory := hass.data.get(_DATA_KEY)) is not None:
        return memory
    lock: asyncio.Lock = hass.data.setdefault(_LOCK_KEY, asyncio.Lock())
    async with lock:
        if (memory := hass.data.get(_DATA_KEY)) is None:
            memory = LeafMemory(hass)
            await memory.async_load()
            hass.data[_DATA_KEY] = memory
    return memory
