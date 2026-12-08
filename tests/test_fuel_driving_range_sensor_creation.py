"""Tests for fuel driving range sensor creation."""

from hyundai_kia_connect_api import Vehicle
from hyundai_kia_connect_api.const import ENGINE_TYPES
import pytest

_KEY = "_fuel_driving_range"


@pytest.fixture
def fuel_range_entity(setup_sensors):
    async def _entity(engine_type: ENGINE_TYPES | None, value: float | None):
        """Return the fuel driving range entity, or None if it wasn't created."""
        vehicle = Vehicle(id="v1", name="test", model="test")
        vehicle.engine_type = engine_type
        setattr(vehicle, _KEY, value)
        entities = await setup_sensors(vehicle)
        return entities.get(_KEY)

    return _entity


@pytest.mark.parametrize(
    "engine_type", [ENGINE_TYPES.PHEV, ENGINE_TYPES.HEV, ENGINE_TYPES.ICE]
)
async def test_fuel_vehicle_creates_sensor_when_range_absent_at_setup(
    fuel_range_entity, engine_type
) -> None:
    """A range that is None at setup must not drop the sensor. See #2162."""
    entity = await fuel_range_entity(engine_type, None)
    assert entity is not None
    assert entity.native_value is None


async def test_ev_does_not_create_fuel_range_sensor(fuel_range_entity) -> None:
    """A BEV has no fuel range, so no entity is created."""
    assert await fuel_range_entity(ENGINE_TYPES.EV, None) is None


async def test_reported_range_creates_sensor_when_engine_type_is_unknown(
    fuel_range_entity,
) -> None:
    """Backends that report a range without an engine type keep the sensor."""
    entity = await fuel_range_entity(None, 530)
    assert entity is not None
    assert entity.native_value == 530
