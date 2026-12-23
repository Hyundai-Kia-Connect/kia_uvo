"""An EV can recover from missing ranges on the first poll. See #2180."""

from collections.abc import Awaitable, Callable
from typing import Any

from hyundai_kia_connect_api import Vehicle
from hyundai_kia_connect_api.const import ENGINE_TYPES
import pytest

Setup = Callable[..., Awaitable[dict[str, Any]]]

pytestmark = pytest.mark.parametrize(
    "attr", ["ev_driving_range", "total_driving_range"]
)


async def test_ev_recovers_without_reloading(setup_sensors: Setup, attr: str) -> None:
    vehicle = Vehicle(id="v", engine_type=ENGINE_TYPES.EV)
    sensor = (await setup_sensors(vehicle))[f"_{attr}"]
    assert sensor.native_value is None

    setattr(vehicle, attr, (212, "mi"))
    assert sensor.native_value == 212
    assert sensor.native_unit_of_measurement == "mi"


@pytest.mark.parametrize(
    "engine", [ENGINE_TYPES.PHEV, ENGINE_TYPES.HEV, ENGINE_TYPES.ICE, None]
)
@pytest.mark.parametrize("value", [None, 0, 212])
async def test_other_powertrains_keep_their_gate(
    setup_sensors: Setup, attr: str, engine: ENGINE_TYPES | None, value: int | None
) -> None:
    vehicle = Vehicle(id="v", engine_type=engine)
    setattr(vehicle, attr, (value, None if value is None else "mi"))
    assert (f"_{attr}" in await setup_sensors(vehicle)) == (value is not None)
