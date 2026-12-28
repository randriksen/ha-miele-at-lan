"""Water and energy worked out from a dishwasher's live machine data (2/196).

g7365_wash_196.json is the second half of a wash on a G7365 (EK037, FW 04.05),
read every 15 s next to the Miele cloud's whole litres and tenths of a kWh.
The appliance never answers 2/1585.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.miele_lan import binary_sensor as binary_mod
from custom_components.miele_lan import coordinator as coordinator_mod
from custom_components.miele_lan import sensor as sensor_mod
from custom_components.miele_lan.const import MieleAppliance
from custom_components.miele_lan.wash_usage import (
    FLOW_PULSES_PER_LITRE,
    WashUsage,
    parse_service_attributes,
)
from tests.support import fake_entry, fixture_bytes, fixture_json

FAB = "000000000001"
CONTEXT = fixture_bytes("g7310_dop2_196.hex")


def _rows(heater: int, flow: int) -> dict[int, int]:
    return {14: heater, 17: flow}


def _started() -> WashUsage:
    usage = WashUsage()
    usage.set_status(3)
    usage.set_status(5)
    return usage


def test_rows_of_a_real_answer() -> None:
    rows = parse_service_attributes(CONTEXT)
    assert rows is not None
    assert (rows[14], rows[15], rows[17]) == (0, 220, 769)


@pytest.mark.parametrize("payload", [b"", b"\x00" * 12, fixture_bytes("g7655_dop2_1584.hex")])
def test_other_answers_are_not_machine_data(payload: bytes) -> None:
    assert parse_service_attributes(payload) is None


def test_recorded_wash_matches_the_cloud() -> None:
    samples = fixture_json("g7365_wash_196.json")
    usage = _started()
    for s in samples:
        usage.add_sample(_rows(s["heater"], s["flow"]), s["t"])
    litres = samples[-1]["cloud_litres"] - samples[0]["cloud_litres"]
    kwh = samples[-1]["cloud_kwh"] - samples[0]["cloud_kwh"]
    # Both cloud readings are rounded, so their difference is off by up to one step.
    assert usage.litres == pytest.approx(litres, abs=1)
    assert usage.energy_kwh == pytest.approx(kwh, abs=0.1)


def test_last_fill_of_the_previous_wash_is_not_counted() -> None:
    usage = _started()
    for t, flow in enumerate((769, 769, 0, 100, FLOW_PULSES_PER_LITRE)):
        usage.add_sample(_rows(0, flow), t * 15)
    assert usage.litres == 1.0


def test_a_new_programme_starts_from_zero_but_a_pause_does_not() -> None:
    usage = _started()
    usage.add_sample(_rows(1, 0), 0)
    usage.add_sample(_rows(1, 2 * FLOW_PULSES_PER_LITRE), 15)
    for status in (2, 5, 6, 5):
        usage.set_status(status)
    assert usage.litres == 2.0
    usage.set_status(7)
    assert usage.litres == 2.0
    usage.set_status(5)
    assert (usage.litres, usage.energy_kwh) == (0.0, 0.0)


def test_a_long_gap_is_not_counted_as_heating() -> None:
    usage = _started()
    usage.add_sample(_rows(1, 0), 0)
    usage.add_sample(_rows(1, 0), 600)
    assert usage.energy_kwh == 0.0


def test_restart_in_the_middle_of_a_wash_continues() -> None:
    usage = WashUsage()
    assert usage.litres is None
    usage.restore(litres=5.0, energy_kwh=0.4)
    usage.set_status(5)
    usage.add_sample(_rows(0, 100), 0)
    usage.add_sample(_rows(0, 100 + FLOW_PULSES_PER_LITRE), 15)
    assert (usage.litres, usage.energy_kwh) == (6.0, 0.4)


@pytest.fixture
def make(new_coordinator, monkeypatch):
    timers: list = []

    def later(hass, delay, action):
        timers.append((delay, action))
        return lambda: None

    monkeypatch.setattr(coordinator_mod, "async_call_later", later)

    def _make(answer, *, device_type=MieleAppliance.DISHWASHER, protocol=4, status=5):
        client = SimpleNamespace(
            route=FAB, host="192.0.2.1", request=AsyncMock(side_effect=answer)
        )
        coord = new_coordinator(
            client, FAB, entry=fake_entry(),
            ident={"device_type": device_type, "protocol_version": protocol},
            state={"Status": status}, publish=True, register="dish",
        )
        return coord, timers

    return _make


@pytest.mark.asyncio
async def test_reads_only_while_switched_on(make) -> None:
    coord, timers = make([(200, CONTEXT), (200, CONTEXT)])
    coord._follow_wash()
    coord._follow_wash()
    assert [d for d, _ in timers] == [15]  # one timer, however often it is polled
    await timers.pop()[1](None)
    assert len(timers) == 1
    coord._data.state["Status"] = 1
    await timers.pop()[1](None)
    assert timers == []
    assert coord.client.request.await_count == 1


@pytest.mark.parametrize(
    "kwargs",
    [
        {"status": 1},
        {"protocol": 2},
        {"device_type": MieleAppliance.WASHING_MACHINE},
    ],
)
@pytest.mark.asyncio
async def test_not_read_otherwise(make, kwargs) -> None:
    coord, timers = make([], **kwargs)
    coord._follow_wash()
    assert timers == []


@pytest.mark.asyncio
async def test_not_read_when_the_dishwasher_reports_its_own_consumption(make) -> None:
    coord, timers = make([])
    coord._device_context_answered = True
    coord._follow_wash()
    assert timers == []


@pytest.mark.asyncio
async def test_gives_up_when_it_never_answers(make) -> None:
    coord, timers = make([TimeoutError()] * 3)
    coord._follow_wash()
    delays = []
    while timers:
        delay, action = timers.pop()
        delays.append(delay)
        await action(None)
    assert delays == [15, 60, 60]
    assert not coord.wash_usage_supported


@pytest.mark.asyncio
async def test_a_failed_read_after_an_answer_is_retried(make) -> None:
    coord, timers = make([(200, CONTEXT), TimeoutError(), (404, b""), (500, b"{}"), (200, CONTEXT)])
    coord._follow_wash()
    for _ in range(5):
        await timers.pop()[1](None)
    assert len(timers) == 1
    assert coord.wash_usage_supported


@pytest.mark.asyncio
async def test_sensors_appear_with_the_first_measurement(make) -> None:
    coord, timers = make([(200, CONTEXT), (200, CONTEXT)])
    created: set[str] = set()
    assert not sensor_mod._new_late_entities(coord, created)
    coord._follow_wash()
    await timers.pop()[1](None)
    await timers.pop()[1](None)
    new = {e.entity_description.key: e for e in sensor_mod._new_late_entities(coord, created)}
    assert set(new) == {
        "estimated_water_consumption", "estimated_energy_consumption",
        "water_temperature", "pump_speed",
    }
    assert new["water_temperature"].native_value == 22.0
    assert new["pump_speed"].native_value == 0
    assert new["estimated_water_consumption"].native_value == 0.0
    assert not sensor_mod._new_late_entities(coord, created)


@pytest.mark.asyncio
async def test_unload_during_a_read_plans_no_other_read(make) -> None:
    coord, timers = make([])

    async def answer(*args, **kwargs):
        await coord.async_shutdown()
        return 200, CONTEXT

    coord.client.request = answer
    coord._follow_wash()
    await timers.pop()[1](None)
    assert timers == []


@pytest.mark.asyncio
async def test_machine_binary_sensors(make) -> None:
    coord, timers = make([(200, CONTEXT)])
    created: set[str] = set()
    assert not binary_mod._new_machine_entities(coord, created)
    coord._follow_wash()
    await timers.pop()[1](None)
    new = {e.entity_description.key: e for e in binary_mod._new_machine_entities(coord, created)}
    assert not binary_mod._new_machine_entities(coord, created)
    # The capture: switched on, door open, PowerDisk in, nothing to refill.
    assert {k: e.is_on for k, e in new.items()} == {
        "powerdisk_inserted": True,
        "door_contact": True,
        "auto_door_open": False,
        "heating": False,
        "draining": False,
        "drying_fan": False,
        "powerdisk_dosing": False,
    }
    usage = coord.data.wash_usage
    # A G7365 dosing.
    usage.rows = {3: 1, 4: 0, 5: 1, 12: 1, 13: 1, 14: 1, 29: 0, 41: 1}
    on = {k for k, e in new.items() if e.is_on}
    assert on == {
        "powerdisk_inserted", "heating", "draining", "drying_fan",
        "powerdisk_dosing",
    }
    usage.rows = {**usage.rows, 24: 3}
    assert new["auto_door_open"].is_on is True
    usage.set_status(1)
    assert {k for k, e in new.items() if e.is_on} == {"powerdisk_inserted"}
    usage.rows = {29: 0, 41: 0}
    assert new["powerdisk_inserted"].is_on is False


@pytest.mark.asyncio
async def test_kept_values_survive_a_restart(make, monkeypatch) -> None:
    coord, _ = make([], status=1)

    async def last():
        return SimpleNamespace(state="on")

    async def added(self):
        return None

    monkeypatch.setattr(binary_mod.MieleLanEntity, "async_added_to_hass", added, raising=False)
    seen = {}
    for d in binary_mod.MACHINE_BINARY_SENSORS:
        entity = binary_mod.MieleLanMachineBinarySensor(coord, d)
        monkeypatch.setattr(entity, "async_get_last_state", last)
        await entity.async_added_to_hass()
        seen[d.key] = entity.is_on
    assert seen["powerdisk_inserted"] is True
    assert seen["heating"] is False


def test_switched_on_without_a_programme_adds_nothing() -> None:
    usage = WashUsage()
    usage.set_status(2)
    usage.set_status(7)
    usage.add_sample(_rows(1, 769), 0)
    usage.add_sample(_rows(1, 900), 15)
    assert (usage.litres, usage.energy_kwh) == (None, None)
    usage.set_status(5)
    usage.add_sample(_rows(0, FLOW_PULSES_PER_LITRE), 30)
    assert usage.litres == 1.0


def test_live_values_go_away_when_switched_off() -> None:
    usage = _started()
    usage.add_sample({**_rows(0, 0), 15: 551}, 0)
    usage.set_status(7)
    assert usage.rows[15] == 551
    usage.set_status(1)
    assert usage.rows == {}


@pytest.mark.asyncio
async def test_a_sleeping_module_is_no_miss(make) -> None:
    coord, timers = make([(500, b"")] * 4)
    coord._follow_wash()
    for _ in range(4):
        await timers.pop()[1](None)
    assert coord.wash_usage_supported


@pytest.mark.asyncio
async def test_unload_during_a_read_plans_no_other_read(make) -> None:
    coord, timers = make([])

    async def answer(*args, **kwargs):
        await coord.async_shutdown()
        return 200, CONTEXT

    coord.client.request = answer
    coord._follow_wash()
    await timers.pop()[1](None)
    assert timers == []
