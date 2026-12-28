"""Optional DOP2 leaves remembered across restarts (leaf_memory).

On a G7365 (EK037) a Home Assistant restart during a wash probed 2/1585
and 2/131 again. Both time out there, each timeout stalled the appliance's
HTTP server, and the 2/196 reads that follow the wash gave up, so water and
energy stopped counting for the rest of the wash.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.miele_lan import coordinator as coordinator_mod
from custom_components.miele_lan import leaf_memory as leaf_memory_mod
from custom_components.miele_lan.const import MieleAppliance
from custom_components.miele_lan.coordinator import (
    DEVICE_CONTEXT_MAX_MISS_CYCLES,
    LEAF_MAX_MISSES,
)
from custom_components.miele_lan.leaf_memory import (
    ANSWERED,
    FORGET_AFTER,
    UNSUPPORTED,
    LeafMemory,
)
from custom_components.miele_lan.transport import NetworkTimeoutError
from tests.support import ScriptedTransport, fake_entry

FAB = "000000000001"


class _FakeStore:
    def __init__(self, loaded=None) -> None:
        self.loaded = loaded
        self.saves: list = []

    async def async_load(self):
        return self.loaded

    def async_delay_save(self, data_func, delay) -> None:
        self.saves.append(data_func())


def _memory(loaded=None) -> LeafMemory:
    memory = LeafMemory.__new__(LeafMemory)
    memory._store = _FakeStore(loaded)
    memory._data = {}
    return memory


# --- the store ---------------------------------------------------------------

@pytest.mark.asyncio
async def test_loads_what_was_saved() -> None:
    memory = _memory({FAB: {"1585": {"outcome": UNSUPPORTED, "at": 100.0}}, "x": 3})
    await memory.async_load()
    assert memory.get(FAB, now=200.0) == {"1585": UNSUPPORTED}
    assert memory.get("x") == {}


def test_an_old_unsupported_is_forgotten_but_an_answer_is_kept() -> None:
    memory = _memory()
    memory._data = {FAB: {
        "1585": {"outcome": UNSUPPORTED, "at": 0.0},
        "196": {"outcome": ANSWERED, "at": 0.0},
    }}
    assert memory.get(FAB, now=FORGET_AFTER + 1) == {"196": ANSWERED}
    assert memory.get(FAB, now=FORGET_AFTER - 1) == {"1585": UNSUPPORTED, "196": ANSWERED}


def test_remember_saves_only_changes() -> None:
    memory = _memory()
    memory.remember(FAB, "1585", UNSUPPORTED)
    memory.remember(FAB, "1585", UNSUPPORTED)
    assert len(memory._store.saves) == 1
    memory.remember(FAB, "1585", None)
    memory.remember(FAB, "1585", None)
    assert len(memory._store.saves) == 2
    assert memory.get(FAB) == {}


# --- the coordinator ---------------------------------------------------------

@pytest.fixture
def memory(monkeypatch):
    memory = _memory()

    async def get(_hass):
        return memory

    monkeypatch.setattr(coordinator_mod, "async_get_leaf_memory", get)
    return memory


@pytest.fixture
def make_coordinator(new_coordinator):
    def make(answers: list, device_type: MieleAppliance = MieleAppliance.DISHWASHER):
        transport = ScriptedTransport(answers)
        client = SimpleNamespace(
            request=transport.request, transport=transport,
            wake=AsyncMock(return_value={}), route=FAB,
        )
        return new_coordinator(
            client, FAB,
            entry=fake_entry("e"),
            ident={"device_type": int(device_type)},
            state={"Status": 5},
            publish=True,
        )

    return make


@pytest.mark.asyncio
async def test_remembered_leaves_are_not_probed_after_a_restart(make_coordinator, memory) -> None:
    memory._data = {FAB: {
        "1585": {"outcome": UNSUPPORTED, "at": 9e12},
        "131": {"outcome": UNSUPPORTED, "at": 9e12},
        "196": {"outcome": ANSWERED, "at": 9e12},
    }}
    coord = make_coordinator([])
    await coord._load_leaf_memory()
    await coord._maybe_refresh_device_context()
    await coord._maybe_refresh_notifications()
    assert coord.client.transport.resources == []
    assert coord._device_context_unsupported
    assert coord._notifications_leaf.stopped
    # 2/196 answered before, so failed reads during a wash never stop it.
    for _ in range(LEAF_MAX_MISSES + 1):
        coord._wash_usage_leaf.miss()
    assert coord.wash_usage_supported


@pytest.mark.asyncio
async def test_a_latch_is_remembered(make_coordinator, memory, monkeypatch) -> None:
    coord = make_coordinator([NetworkTimeoutError("timeout")] * DEVICE_CONTEXT_MAX_MISS_CYCLES)
    await coord._load_leaf_memory()
    now = {"t": 1000.0}
    monkeypatch.setattr(coordinator_mod.time, "monotonic", lambda: now["t"])
    for _ in range(DEVICE_CONTEXT_MAX_MISS_CYCLES):
        now["t"] += 3600
        await coord._maybe_refresh_device_context()
    assert coord._device_context_unsupported
    assert memory.get(FAB) == {"1585": UNSUPPORTED}


@pytest.mark.asyncio
async def test_a_stopped_notifications_leaf_is_remembered(make_coordinator, memory, monkeypatch) -> None:
    coord = make_coordinator([NetworkTimeoutError("timeout")] * LEAF_MAX_MISSES)
    await coord._load_leaf_memory()
    now = {"t": 1000.0}
    monkeypatch.setattr(coordinator_mod.time, "monotonic", lambda: now["t"])
    for _ in range(LEAF_MAX_MISSES):
        now["t"] += 3600
        await coord._maybe_refresh_notifications()
    assert coord._notifications_leaf.stopped
    assert memory.get(FAB) == {"131": UNSUPPORTED}


@pytest.mark.asyncio
async def test_only_dishwashers_use_it(make_coordinator, memory) -> None:
    memory._data = {FAB: {"1585": {"outcome": UNSUPPORTED, "at": 9e12}}}
    coord = make_coordinator([], device_type=MieleAppliance.WASHING_MACHINE)
    await coord._load_leaf_memory()
    assert coord._leaf_memory is None
    assert not coord._device_context_unsupported


def test_the_store_key_is_the_integrations() -> None:
    assert leaf_memory_mod.STORAGE_KEY == "miele_lan.leaf_memory"


@pytest.mark.asyncio
async def test_a_water_temperature_sensor_from_an_earlier_run_counts_as_answered(
    make_coordinator, memory
) -> None:
    from homeassistant.helpers import entity_registry as er

    coord = make_coordinator([])
    er.async_get(coord.hass).async_get_or_create(
        "sensor", "miele_lan", f"{FAB}_water_temperature"
    )
    await coord._load_leaf_memory()
    assert coord._wash_usage_leaf.answered
    assert memory.get(FAB) == {"196": ANSWERED}


@pytest.mark.asyncio
async def test_without_that_sensor_2_196_still_has_to_answer(make_coordinator, memory) -> None:
    coord = make_coordinator([])
    await coord._load_leaf_memory()
    assert not coord._wash_usage_leaf.answered
    assert memory.get(FAB) == {}


# --- 2/131 that answered once is not given up later --------------------------
# On the G7365 2/131 answered for days (rinse aid, close door), then timed out
# during a restart mid-wash, was latched unsupported and remembered, and the
# notifications never came back.

@pytest.mark.asyncio
async def test_a_notifications_answer_is_remembered(make_coordinator, memory, monkeypatch) -> None:
    from tests.test_dishwasher_notifications import G7655_EMPTY

    coord = make_coordinator([(200, G7655_EMPTY)])
    await coord._load_leaf_memory()
    monkeypatch.setattr(coordinator_mod.time, "monotonic", lambda: 1e6)
    await coord._maybe_refresh_notifications()
    assert coord.data.notifications is not None
    assert coord._notifications_leaf.answered
    assert memory.get(FAB) == {"131": ANSWERED}


@pytest.mark.asyncio
async def test_a_remembered_answer_survives_later_misses(make_coordinator, memory, monkeypatch) -> None:
    memory._data = {FAB: {"131": {"outcome": ANSWERED, "at": 9e12}}}
    coord = make_coordinator([NetworkTimeoutError("timeout")] * (LEAF_MAX_MISSES + 1))
    await coord._load_leaf_memory()
    now = {"t": 1000.0}
    monkeypatch.setattr(coordinator_mod.time, "monotonic", lambda: now["t"])
    for _ in range(LEAF_MAX_MISSES + 1):
        now["t"] += 3600
        await coord._maybe_refresh_notifications()
    assert not coord._notifications_leaf.stopped
    assert memory.get(FAB) == {"131": ANSWERED}


@pytest.mark.asyncio
async def test_a_notification_event_from_an_earlier_run_lifts_a_remembered_latch(
    make_coordinator, memory
) -> None:
    from homeassistant.helpers import entity_registry as er

    memory._data = {FAB: {"131": {"outcome": UNSUPPORTED, "at": 9e12}}}
    coord = make_coordinator([])
    er.async_get(coord.hass).async_get_or_create("event", "miele_lan", f"{FAB}_notification")
    await coord._load_leaf_memory()
    assert not coord._notifications_leaf.stopped
    assert memory.get(FAB) == {"131": ANSWERED}
