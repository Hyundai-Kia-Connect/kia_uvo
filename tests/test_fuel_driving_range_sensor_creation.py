"""Tests for fuel driving range sensor creation."""

from hyundai_kia_connect_api import Vehicle
from hyundai_kia_connect_api.const import ENGINE_TYPES
import pytest

_KEY = "_fuel_driving_range"


def _vehicle(engine_type: ENGINE_TYPES | None, value: float | None) -> Vehicle:
    vehicle = Vehicle(id="v1", name="test", model="test")
    vehicle.engine_type = engine_type
    vehicle.fuel_driving_range = (value, None if value is None else "km")
    return vehicle


async def test_phev_creates_sensor_when_range_absent_at_setup(setup_sensors) -> None:
    """A range that is None at setup must not drop the sensor. See #2162."""
    vehicle = _vehicle(ENGINE_TYPES.PHEV, None)
    entity = (await setup_sensors(vehicle))[_KEY]
    assert entity.native_value is None

    vehicle.fuel_driving_range = (530, "km")
    assert entity.native_value == 530
    assert entity.native_unit_of_measurement == "km"


@pytest.mark.parametrize(
    "engine_type", [ENGINE_TYPES.ICE, ENGINE_TYPES.HEV, ENGINE_TYPES.EV, None]
)
async def test_other_engines_need_a_reported_range(setup_sensors, engine_type) -> None:
    """Some backends never report a fuel range for these, so keep the value gate."""
    assert _KEY not in await setup_sensors(_vehicle(engine_type, None))


@pytest.mark.parametrize(
    "engine_type", [ENGINE_TYPES.ICE, ENGINE_TYPES.HEV, ENGINE_TYPES.PHEV, None]
)
async def test_reported_range_creates_sensor(setup_sensors, engine_type) -> None:
    """A reported range creates the sensor whatever the engine type."""
    entity = (await setup_sensors(_vehicle(engine_type, 530)))[_KEY]
    assert entity.native_value == 530
