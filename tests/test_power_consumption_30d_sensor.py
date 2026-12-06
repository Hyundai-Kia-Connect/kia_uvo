"""Tests for the 30-day average energy consumption sensor (kia_uvo #2122)."""

from homeassistant.const import UnitOfEnergyDistance
from hyundai_kia_connect_api import Vehicle


async def test_30_day_energy_consumption_can_be_shown_in_another_unit(
    setup_sensors,
) -> None:
    """The Wh/km reading converts when the user picks another unit, e.g. mi/kWh."""
    vehicle = Vehicle(id="v1", name="test", model="test")
    vehicle.power_consumption_30d = 175
    entity = (await setup_sensors(vehicle))["power_consumption_30d"]

    assert entity.native_unit_of_measurement == UnitOfEnergyDistance.WATT_HOUR_PER_KM
    entity._sensor_option_unit_of_measurement = (
        UnitOfEnergyDistance.MILES_PER_KILO_WATT_HOUR
    )
    assert round(float(entity.state), 2) == 3.55
