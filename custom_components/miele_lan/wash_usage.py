"""Water and energy of a dishwasher programme, worked out from DOP2 2/196.

Some dishwashers (seen on a G7365, EK037 firmware 04.05) never answer 2/1585,
the leaf with the appliance's own consumption counters. They do serve 2/196,
GLOBAL_CS_DeviceContext, whose field 3 (ServiceAttributesDW) is live machine
data (#15). Two of its rows are enough for an estimate:

* `FlowMeterCounter` counts the pulses of the current fill. It keeps the last
  fill's count until the next one starts from zero again.
* `Heater` is on while the water is heated, which is nearly all of the energy.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import struct

from .const import (
    SERVICE_CONTEXT_LEAF,
    STATUS_IN_USE,
    STATUS_OFF,
    STATUS_PROGRAM_ENDED,
    STATUS_PROGRAMMED,
    STATUS_WAITING_TO_START,
)
from .dop2 import _walk_fields

# Both compared with the Miele cloud's whole litres and tenths of a kWh on a
# G7365, over two whole Automatic washes (10.6 L / 1.02 kWh at 250 pulses and
# 1.85 kW, against 9 L / 1.1 kWh and 9 L / 1.2 kWh). The cloud rounds down,
# so these are the middle of what fits. The flow meter is a property of the
# part, the heater of the model.
FLOW_PULSES_PER_LITRE = 280
HEATER_POWER_KW = 2.0

# Named after refill contacts, but on a G7365 RinseAid stayed 0 from a nearly
# empty tank to a full one, so neither is shown.
ROW_SALT_CONTACT = 3
ROW_RINSE_AID = 4
ROW_DOOR_CLOSED = 5
ROW_DRAIN_PUMP = 12
ROW_BLOWER = 13
ROW_HEATER = 14
ROW_WATER_TEMPERATURE = 15  # 0.1 °C
ROW_FLOW_METER = 17
ROW_PUMP_SPEED = 22  # rpm
# Door opener (AutoOpen) position on a G7365: 1 shut, 0 while it moves,
# 3 once it has pushed the door ajar for drying.
ROW_DOOR_OPENER = 24
DOOR_OPENER_OPEN = 3
ROW_POWERDISK = 29
ROW_POWERDISK_DOSING = 41

# Longer than this between two samples and the heater may have been switched
# in between, so the time is not counted as heating.
MAX_SAMPLE_GAP = 90

_NOT_RUNNING = (
    STATUS_OFF,
    STATUS_PROGRAMMED,
    STATUS_WAITING_TO_START,
    STATUS_PROGRAM_ENDED,
)


def parse_service_attributes(payload: bytes) -> dict[int, int] | None:
    """The current value of each ServiceAttributesDW row of a 2/196 read.

    Every row is the wrapper {RequestMask, CurrentValue, IntType}. Returns
    None for anything that is not a 2/196 read of a dishwasher.
    """
    if len(payload) < 12:
        return None
    if struct.unpack_from(">HH", payload, 2) != (2, SERVICE_CONTEXT_LEAF):
        return None
    root, _ = _walk_fields(payload, 12, struct.unpack_from(">H", payload, 10)[0])
    table = root.get(3, (None, None))[1]
    if not isinstance(table, dict):
        return None
    rows: dict[int, int] = {}
    for row, (_, wrapper) in table.items():
        value = wrapper.get(2, (None, None))[1] if isinstance(wrapper, dict) else None
        if isinstance(value, int):
            rows[row] = int(value)
    if ROW_FLOW_METER not in rows or ROW_HEATER not in rows:
        return None
    return rows


def refill_wanted(rows: dict[int, int], row: int) -> bool | None:
    return None if row not in rows else not rows[row]


def powerdisk_inserted(rows: dict[int, int]) -> bool | None:
    """The cartridge contact also opens while the disk turns to dose (#15)."""
    if ROW_POWERDISK not in rows:
        return None
    return bool(rows[ROW_POWERDISK] or rows.get(ROW_POWERDISK_DOSING))


@dataclass
class WashUsage:
    """Running totals of the current or last programme.

    `pulses` and `heater_seconds` are None until something was measured or
    restored, so a restart does not publish a zero over the last wash.
    """

    pulses: int | None = None
    heater_seconds: float | None = None
    # The last read while the dishwasher is on, empty once it is off.
    rows: dict[int, int] = field(default_factory=dict)
    _running: bool | None = None
    _counter: int | None = None
    _heater_on: bool = False
    _sampled_at: float | None = None

    @property
    def litres(self) -> float | None:
        return None if self.pulses is None else round(self.pulses / FLOW_PULSES_PER_LITRE, 1)

    @property
    def energy_kwh(self) -> float | None:
        if self.heater_seconds is None:
            return None
        return round(self.heater_seconds / 3600 * HEATER_POWER_KW, 2)

    def restore(self, *, litres: float | None = None, energy_kwh: float | None = None) -> None:
        """Take over the totals from before a restart, unless a new wash began."""
        if litres is not None:
            self.pulses = (self.pulses or 0) + round(litres * FLOW_PULSES_PER_LITRE)
        if energy_kwh is not None:
            self.heater_seconds = (self.heater_seconds or 0) + energy_kwh / HEATER_POWER_KW * 3600

    def set_status(self, status: int | None) -> None:
        """Start from zero when a programme starts.

        A paused G7000 reports Status 2 or 6, so only the statuses that end a
        programme count as an end. The first status after a restart says
        nothing about when the programme started, so it resets nothing.
        """
        if status == STATUS_IN_USE:
            if self._running is False:
                self.pulses = 0
                self.heater_seconds = 0.0
            self._running = True
        elif status in _NOT_RUNNING:
            self._running = False
            self._heater_on = False
            self._sampled_at = None
            if status == STATUS_OFF:
                self.rows = {}

    def add_sample(self, rows: dict[int, int], now: float) -> None:
        """Add what happened since the previous sample."""
        self.rows = rows
        counter = rows[ROW_FLOW_METER]
        previous, self._counter = self._counter, counter
        if self._running is False:
            # Switched on without a programme: only the counter's starting
            # point matters.
            return
        if previous is not None:
            # A lower count is a new fill that started from zero.
            new = counter - previous if counter >= previous else counter
            self.pulses = (self.pulses or 0) + new
        if self._sampled_at is not None and self._heater_on:
            gap = now - self._sampled_at
            if gap <= MAX_SAMPLE_GAP:
                self.heater_seconds = (self.heater_seconds or 0.0) + gap
        self._heater_on = bool(rows[ROW_HEATER])
        self._sampled_at = now


def auto_door_open(rows: dict[int, int]) -> bool:
    """Whether the door opener has pushed the door ajar for drying; False
    without machine data (switched off, or not read yet)."""
    return rows.get(ROW_DOOR_OPENER) == DOOR_OPENER_OPEN
