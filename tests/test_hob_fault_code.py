"""Hob fault code: the hob's own fault bytes from ExtendedState.

The cloud and the Miele app only say "fault". The ExtendedState blob carries
CommonError (byte 5) and one ErrorHint byte per zone (byte 10+3n); they are
shown as a sensor and the raw data is logged once per fault.
"""
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.miele_lan.const import MieleAppliance
from custom_components.miele_lan.extended_state import hob_fault_code
from custom_components.miele_lan.sensor import SENSOR_TYPES
from tests.support import fake_entry

FAB = "000000000001"
# KMDA idle blob (66 bytes, four zones) from tests/fixtures/kmda7876_extractor.json.
IDLE = (
    "0D0000000100000800080000080000080000080000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000040000"
)


def _with(blob: str, **bytes_: int) -> str:
    b = bytearray.fromhex(blob)
    for name, value in bytes_.items():
        b[int(name[1:])] = value
    return b.hex().upper()


def test_no_fault_is_none() -> None:
    assert hob_fault_code(IDLE) == "none"


def test_general_and_zone_codes() -> None:
    blob = _with(IDLE, b5=12, b13=5)  # zone 2 hint = byte 10 + 3
    assert hob_fault_code(blob) == "general 12, zone 2: 5"


def test_zone_only() -> None:
    assert hob_fault_code(_with(IDLE, b19=7)) == "zone 4: 7"


@pytest.mark.parametrize("blob", [None, "", "zz", "0D00"])
def test_unreadable_blob(blob) -> None:
    assert hob_fault_code(blob) is None


def test_sensor_defined_for_hobs() -> None:
    defs = [d for d in SENSOR_TYPES if d.description.key == "fault_code"]
    assert len(defs) == 1
    assert MieleAppliance.HOB_INDUCTION in defs[0].types
    assert defs[0].description.value_fn({"ExtendedState": _with(IDLE, b5=3)}) == "general 3"


def _coord(new_coordinator, device_type=MieleAppliance.HOB_INDUCTION):
    client = SimpleNamespace(wake=AsyncMock(return_value={}), route=FAB)
    return new_coordinator(
        client, FAB, entry=fake_entry("e"),
        ident={"device_type": int(device_type)},
    )


def _fault_lines(caplog):
    return [r.getMessage() for r in caplog.records if "hob" in r.getMessage()]


@pytest.mark.asyncio
async def test_fault_logged_once_then_cleared(new_coordinator, caplog) -> None:
    coord = _coord(new_coordinator)
    caplog.set_level(logging.WARNING, logger="custom_components.miele_lan.coordinator")

    coord._data.state = {"SignalFailure": False, "ExtendedState": IDLE}
    coord._log_hob_fault()
    assert _fault_lines(caplog) == []

    faulted = _with(IDLE, b5=12)
    coord._data.state = {"SignalFailure": True, "ExtendedState": faulted}
    coord._log_hob_fault()
    coord._log_hob_fault()  # same poll result again: no second line
    lines = _fault_lines(caplog)
    assert len(lines) == 1
    assert "fault code general 12" in lines[0]
    assert faulted in lines[0]

    coord._data.state = {"SignalFailure": False, "ExtendedState": IDLE}
    coord._log_hob_fault()
    coord._log_hob_fault()
    lines = _fault_lines(caplog)
    assert len(lines) == 2
    assert "cleared" in lines[1]


@pytest.mark.asyncio
async def test_signal_failure_without_code_is_logged(new_coordinator, caplog) -> None:
    coord = _coord(new_coordinator)
    caplog.set_level(logging.WARNING, logger="custom_components.miele_lan.coordinator")
    coord._data.state = {"SignalFailure": True, "ExtendedState": IDLE}
    coord._log_hob_fault()
    lines = _fault_lines(caplog)
    assert len(lines) == 1 and "fault code none" in lines[0]


@pytest.mark.asyncio
async def test_not_logged_for_other_appliances(new_coordinator, caplog) -> None:
    coord = _coord(new_coordinator, MieleAppliance.DISHWASHER)
    caplog.set_level(logging.WARNING, logger="custom_components.miele_lan.coordinator")
    coord._data.state = {"SignalFailure": True, "ExtendedState": _with(IDLE, b5=1)}
    coord._log_hob_fault()
    assert _fault_lines(caplog) == []
