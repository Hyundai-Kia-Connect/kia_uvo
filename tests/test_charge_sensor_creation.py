"""An EV can recover from an unknown charge on the first poll."""

from collections.abc import Awaitable, Callable
from typing import Any

from hyundai_kia_connect_api import Vehicle
from hyundai_kia_connect_api.const import ENGINE_TYPES
import pytest

Setup = Callable[..., Awaitable[dict[str, Any]]]


async def test_ev_recovers_without_reloading(setup_sensors: Setup) -> None:
    vehicle = Vehicle(id="v", engine_type=ENGINE_TYPES.EV)
    sensor = (await setup_sensors(vehicle))["ev_battery_percentage"]
    assert sensor.native_value is None
    for charge in (80, None, 0, 1):
        vehicle.ev_battery_percentage = charge
        assert sensor.native_value == charge


@pytest.mark.parametrize(
    "engine", [ENGINE_TYPES.PHEV, ENGINE_TYPES.HEV, ENGINE_TYPES.ICE, None]
)
@pytest.mark.parametrize("charge", [None, 0, 80])
async def test_other_powertrains_keep_their_gate(
    setup_sensors: Setup, engine: ENGINE_TYPES | None, charge: int | None
) -> None:
    vehicle = Vehicle(id="v", engine_type=engine, ev_battery_percentage=charge)
    entities = await setup_sensors(vehicle)
    assert ("ev_battery_percentage" in entities) == (charge is not None)
