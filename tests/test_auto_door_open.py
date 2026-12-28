"""The dishwasher's door opener (AutoOpen) from 2/196 row 24.

Seen on a G7365 in two washes: 1 through the programme, 0 for one read while
the opener moves 17-19 minutes into drying, then 3 with the door ajar, while
the door contact (row 5) stays closed.
"""
import pytest

from custom_components.miele_lan.binary_sensor import MACHINE_BINARY_SENSORS
from custom_components.miele_lan.wash_usage import auto_door_open


@pytest.mark.parametrize(
    ("rows", "expected"),
    [({24: 1, 5: 1}, False), ({24: 0, 5: 1}, False), ({24: 3, 5: 1}, True), ({}, False)],
)
def test_auto_door_open(rows, expected) -> None:
    assert auto_door_open(rows) is expected


def test_sensor_is_defined_and_not_kept_while_off() -> None:
    desc = next(d for d in MACHINE_BINARY_SENSORS if d.key == "auto_door_open")
    assert desc.translation_key == "auto_door_open"
    assert not desc.keeps_value
    assert desc.is_on_fn({24: 3}) is True
    assert desc.is_on_fn({}) is False
