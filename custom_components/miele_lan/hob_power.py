"""Estimated electrical power of a hob, from its zone levels and extractor.

A hob reports no power reading over the LAN, and Miele's cloud does not
either. The power a zone draws follows its level, so the level can be turned
into an estimate.

The watts per level were fitted on a KMDA7676 (four zones, EK039W): 65 level
changes against the L1 current and voltage of the house's HAN meter, the hob
being alone on that phase apart from the base load. Levels 4, 6 and 7 came
straight from that data; the others follow a smooth curve through them, and
boost is set to the hob's nominal boost power. Over ten days the sum matched
the meter to about 6 %, single meals to within roughly 40 %. Induction zones
pulse at low levels, so these are averages.

Other hobs get the same table, but their power sensor is disabled by default
until a model is checked (see CALIBRATED_HOB_MODELS).
"""

from __future__ import annotations

from collections.abc import Iterable

# Average watts per whole level, from the KMDA7676 fit.
LEVEL_WATTS: dict[int, float] = {
    1: 123, 2: 170, 3: 302, 4: 419, 5: 574,
    6: 872, 7: 1132, 8: 1570, 9: 2078,
}
BOOST_WATTS = 3000.0
KEEP_WARM_WATTS = 100.0
# Extractor fan of the KMDA hobs by its ExtendedState speed. An estimate from
# the fan's size, too small to show up against the zones on the meter.
EXTRACTOR_WATTS: dict[str, float] = {"off": 0.0, "1": 40.0, "2": 70.0, "3": 120.0, "boost": 170.0}

# Models whose table was checked against a meter. The power and energy
# sensors are enabled by default only on these.
CALIBRATED_HOB_MODELS = ("KMDA7676",)

# A gap between two readings longer than this is not counted in full: the
# hob was unreachable, and what it did meanwhile is unknown.
MAX_INTEGRATION_GAP_S = 600.0


def zone_watts(label: str | None) -> float:
    """Watts for one zone's displayed level, such as "7", "6.5" or "boost_1".

    Off, residual heat and unknown labels count as 0. Half steps are
    interpolated; levels above 9 (12-level hobs) are held at level 9.
    """
    if not label or label == "off" or label.startswith("residual_heat"):
        return 0.0
    if label.startswith("boost"):
        return BOOST_WATTS
    if label == "keep_warm":
        return KEEP_WARM_WATTS
    try:
        level = float(label)
    except ValueError:
        return 0.0
    if level <= 0:
        return 0.0
    level = min(level, 9.0)
    low = int(level)
    if low < 1:
        return LEVEL_WATTS[1] * level
    if low == level or low >= 9:
        return LEVEL_WATTS[low]
    frac = level - low
    return LEVEL_WATTS[low] * (1 - frac) + LEVEL_WATTS[low + 1] * frac


def estimated_hob_watts(zone_labels: Iterable[str | None], extractor: str | None) -> float:
    """Sum of the zones plus the extractor fan, rounded to a whole watt."""
    total = sum(zone_watts(label) for label in zone_labels)
    total += EXTRACTOR_WATTS.get(extractor or "off", 0.0)
    return float(round(total))


class EnergyIntegrator:
    """Left Riemann sum of the power readings, in kWh.

    Each reading's power is counted until the next one, at most
    MAX_INTEGRATION_GAP_S of it.
    """

    def __init__(self, kwh: float = 0.0) -> None:
        self.kwh = kwh
        self._last: tuple[float, float] | None = None  # (time, watts)

    def add(self, now: float, watts: float | None) -> float:
        if self._last is not None:
            then, last_watts = self._last
            seconds = min(max(now - then, 0.0), MAX_INTEGRATION_GAP_S)
            self.kwh += last_watts * seconds / 3_600_000
        self._last = None if watts is None else (now, watts)
        return self.kwh

    def pause(self) -> None:
        """The appliance became unreachable: stop counting the last power."""
        self._last = None
