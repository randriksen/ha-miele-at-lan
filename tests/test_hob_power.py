"""Estimated hob power and energy from the zone levels (hob_power)."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.miele_lan.const import MieleAppliance
from custom_components.miele_lan.hob_power import (
    BOOST_WATTS,
    LEVEL_WATTS,
    MAX_INTEGRATION_GAP_S,
    EnergyIntegrator,
    estimated_hob_watts,
    zone_watts,
)
from custom_components.miele_lan import sensor as sensor_mod
from tests.support import fake_entry

FAB = "000000000001"
IDLE = bytearray.fromhex(
    "0D0000000100000800080000080000080000080000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000040000"
)


def _blob(fan: int = 0) -> str:
    b = bytearray(IDLE)
    b[62] = fan
    return b.hex().upper()


@pytest.mark.parametrize(
    ("label", "watts"),
    [
        (None, 0), ("off", 0), ("residual_heat_high", 0), ("nonsense", 0),
        ("7", LEVEL_WATTS[7]), ("9", LEVEL_WATTS[9]), ("12", LEVEL_WATTS[9]),
        ("boost", BOOST_WATTS), ("boost_2", BOOST_WATTS), ("boost_plus", BOOST_WATTS),
        ("6.5", (LEVEL_WATTS[6] + LEVEL_WATTS[7]) / 2),
    ],
)
def test_zone_watts(label, watts) -> None:
    assert zone_watts(label) == pytest.approx(watts)


def test_sum_with_extractor() -> None:
    assert estimated_hob_watts(["6", "off", None, "off"], "2") == round(LEVEL_WATTS[6] + 70)
    assert estimated_hob_watts(["off"] * 4, None) == 0


def test_integrator_counts_until_next_reading() -> None:
    integ = EnergyIntegrator(kwh=1.0)
    integ.add(0.0, 1000.0)
    integ.add(360.0, 0.0)          # 1 kW for 6 min = 0.1 kWh
    assert integ.kwh == pytest.approx(1.1)
    integ.add(720.0, 0.0)
    assert integ.kwh == pytest.approx(1.1)


def test_integrator_caps_gaps_and_pauses() -> None:
    integ = EnergyIntegrator()
    integ.add(0.0, 3600.0)
    integ.add(10_000.0, 3600.0)    # long gap: only MAX_INTEGRATION_GAP_S counted
    assert integ.kwh == pytest.approx(3600.0 * MAX_INTEGRATION_GAP_S / 3_600_000)
    before = integ.kwh
    integ.pause()
    integ.add(10_100.0, 3600.0)    # nothing counted across the pause
    assert integ.kwh == before


def _coord(new_coordinator, model="KMDA7676", plate=(7, 0, 0, 0), fan=2):
    client = SimpleNamespace(wake=AsyncMock(return_value={}), route=FAB)
    return new_coordinator(
        client, FAB, entry=fake_entry("e"), publish=True,
        ident={"device_type": int(MieleAppliance.HOB_INDUCT_EXTR), "tech_type": model},
        state={"Status": 5, "PlateStep": list(plate), "ExtendedState": _blob(fan)},
    )


@pytest.mark.asyncio
async def test_power_from_live_state(new_coordinator) -> None:
    coord = _coord(new_coordinator)
    assert sensor_mod.hob_estimated_watts(coord) == round(LEVEL_WATTS[7] + 70)


@pytest.mark.asyncio
async def test_energy_sensor_adds_up_and_pauses(new_coordinator, monkeypatch) -> None:
    coord = _coord(new_coordinator, fan=0)
    entity = sensor_mod.MieleLanHobEnergySensor(coord)
    monkeypatch.setattr(entity, "async_write_ha_state", lambda: None)
    clock = iter([0.0, 3600.0, 3700.0, 3800.0])
    monkeypatch.setattr(sensor_mod, "_monotonic", lambda: next(clock))
    watts = sensor_mod.hob_estimated_watts(coord)
    entity._handle_coordinator_update()          # t=0
    entity._handle_coordinator_update()          # t=3600 -> MAX gap counted
    assert entity.native_value == pytest.approx(round(watts * MAX_INTEGRATION_GAP_S / 3_600_000, 3))
    coord.last_update_success = False
    entity._handle_coordinator_update()          # unreachable: paused
    coord.last_update_success = True
    before = entity.native_value
    entity._handle_coordinator_update()          # first reading after outage
    assert entity.native_value == before


@pytest.mark.asyncio
async def test_enabled_by_default_only_on_calibrated_models(new_coordinator) -> None:
    calibrated = _coord(new_coordinator)
    other = _coord(new_coordinator, model="KM7575")
    for cls in (sensor_mod.MieleLanHobPowerSensor, sensor_mod.MieleLanHobEnergySensor):
        assert cls(calibrated).entity_description.entity_registry_enabled_default is True
        assert cls(other).entity_description.entity_registry_enabled_default is False
    # No extractor layout on other models: zones only.
    assert sensor_mod.hob_estimated_watts(other) == round(LEVEL_WATTS[7])
