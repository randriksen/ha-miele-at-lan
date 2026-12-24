"""Test build: a hob is read once and then not polled again."""
import pytest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from custom_components.miele_lan.const import MieleAppliance
from tests.support import ScriptedTransport, fake_entry


def _coord(new_coordinator, device_type):
    transport = ScriptedTransport([])
    client = SimpleNamespace(request=transport.request, transport=transport,
                             wake=AsyncMock(return_value={}), route="000000000001")
    return new_coordinator(client, "000000000001", entry=fake_entry("e"),
                           ident={"device_type": int(device_type)}, state={"Status": 1})


@pytest.mark.asyncio
async def test_a_hob_stops_polling(new_coordinator) -> None:
    coord = _coord(new_coordinator, MieleAppliance.HOB_INDUCT_EXTR)
    coord._apply_adaptive_poll_interval()
    assert coord.update_interval is None
    coord._apply_adaptive_poll_interval()
    assert coord.update_interval is None


@pytest.mark.asyncio
async def test_a_dishwasher_keeps_polling(new_coordinator) -> None:
    coord = _coord(new_coordinator, MieleAppliance.DISHWASHER)
    coord._apply_adaptive_poll_interval()
    assert coord.update_interval is not None
