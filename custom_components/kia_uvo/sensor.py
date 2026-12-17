"""Sensor for Hyundai / Kia Connect integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
import logging
from typing import Any, Final, cast

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfEnergyDistance,
    UnitOfPower,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import StateType
from hyundai_kia_connect_api import Vehicle
from hyundai_kia_connect_api.const import ENGINE_TYPES

from .const import (
    CHARGING_CURRENTS,
    DOMAIN,
    DYNAMIC_UNIT,
    REGION_AUSTRALIA,
    REGION_CHINA,
    REGION_EUROPE,
    REGION_INDIA,
    REGION_NZ,
    REGIONS,
)
from .coordinator import HyundaiKiaConnectDataUpdateCoordinator
from .entity import HyundaiKiaConnectEntity

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class HyundaiKiaSensorEntityDescription(SensorEntityDescription):
    """A class that describes custom sensor entities."""

    exists: Callable[[Vehicle], bool] | None = None
    value_fn: Callable[[Vehicle], StateType] | None = None


def _is_electrified(vehicle: Vehicle) -> bool:
    """Return True for BEV and PHEV vehicles."""
    return vehicle.engine_type in (ENGINE_TYPES.EV, ENGINE_TYPES.PHEV)


def _connector_lock_state_name(vehicle: Vehicle) -> str | None:
    """Return the lowercase enum name, or None while unknown."""
    state = vehicle.ev_connector_lock_state
    return None if state is None else state.name.lower()


TIRE_PRESSURE_KEYS: Final[frozenset[str]] = frozenset(
    {
        "tire_pressure_front_left",
        "tire_pressure_front_right",
        "tire_pressure_rear_left",
        "tire_pressure_rear_right",
    }
)

# Sensors fed by the POST /drvhistory endpoint. Which regions poll it, and
# for which engine types, mirrors the gates in the library's region
# implementations (VehicleManager.get_implementation_by_region_brand): the
# EU and India implementations poll for EV/PHEV, China for EV only, Australia
# (also used for NZ Kia) for EV/PHEV; CA/USA/BR never poll. The AU and CN
# implementations never parse regenPwr, so total_power_regenerated stays
# limited to EU/India. Non-matching vehicles never have values and must not
# get the entities (they would sit `unknown` forever).
_DRVHISTORY_KEYS: Final[tuple[str, ...]] = (
    "total_power_consumed",
    "total_power_regenerated",
    "power_consumption_30d",
)
_DRVHISTORY_ENGINE_TYPES: Final[dict[str, frozenset[ENGINE_TYPES]]] = {
    REGION_EUROPE: frozenset((ENGINE_TYPES.EV, ENGINE_TYPES.PHEV)),
    REGION_CHINA: frozenset((ENGINE_TYPES.EV,)),
    REGION_AUSTRALIA: frozenset((ENGINE_TYPES.EV, ENGINE_TYPES.PHEV)),
    REGION_NZ: frozenset((ENGINE_TYPES.EV, ENGINE_TYPES.PHEV)),
    REGION_INDIA: frozenset((ENGINE_TYPES.EV, ENGINE_TYPES.PHEV)),
}
_DRVHISTORY_REGEN_REGIONS: Final[frozenset[str]] = frozenset(
    (REGION_EUROPE, REGION_INDIA)
)


SENSOR_DESCRIPTIONS: Final[tuple[HyundaiKiaSensorEntityDescription, ...]] = (
    HyundaiKiaSensorEntityDescription(
        key="_total_driving_range",
        translation_key="total_driving_range",
        icon="mdi:road-variant",
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=DYNAMIC_UNIT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    HyundaiKiaSensorEntityDescription(
        key="_odometer",
        translation_key="odometer",
        icon="mdi:speedometer",
        native_unit_of_measurement=DYNAMIC_UNIT,
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.TOTAL_INCREASING,
        # Odometer is a stable vehicle capability, but its value can be absent
        # during setup. Keep the entity so a later refresh can populate it.
        exists=lambda _: True,
    ),
    HyundaiKiaSensorEntityDescription(
        key="_last_service_distance",
        translation_key="last_service_distance",
        icon="mdi:car-wrench",
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=DYNAMIC_UNIT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HyundaiKiaSensorEntityDescription(
        key="_next_service_distance",
        translation_key="next_service_distance",
        icon="mdi:car-wrench",
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=DYNAMIC_UNIT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HyundaiKiaSensorEntityDescription(
        key="car_battery_percentage",
        translation_key="car_battery_percentage",
        icon="mdi:car-battery",
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        # The 12V SoC is transient — None while the telematics unit
        # is asleep, after a 12V reset, or when the status payload
        # omits it. Don't gate creation on it: a None at setup (e.g.
        # a version-update reload) means the entity isn't yielded and
        # HA marks it "no longer provided", with no return until the
        # next reload. Always create; None -> HA `unknown`, the real
        # SoC arrives on the next poll. See #1803.
        exists=lambda _: True,
    ),
    HyundaiKiaSensorEntityDescription(
        key="last_updated_at",
        translation_key="last_updated_at",
        icon="mdi:update",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HyundaiKiaSensorEntityDescription(
        key="last_scanned_at",
        translation_key="last_scanned_at",
        icon="mdi:cloud-search",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_battery_percentage",
        translation_key="ev_battery_percentage",
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_battery_soh_percentage",
        translation_key="ev_battery_soh_percentage",
        native_unit_of_measurement=PERCENTAGE,
        icon="mdi:battery-heart",
        state_class=SensorStateClass.MEASUREMENT,
        # Not BATTERY (kia_uvo #2085): battery means charge left, not health.
        # The lib keeps the 255 sentinel (kia_uvo #1935) unknown.
        exists=_is_electrified,
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_battery_remain",
        translation_key="ev_battery_remain",
        native_unit_of_measurement=UnitOfEnergy.KILO_JOULE,
        device_class=SensorDeviceClass.ENERGY_STORAGE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_battery_capacity",
        translation_key="ev_battery_capacity",
        native_unit_of_measurement=UnitOfEnergy.KILO_JOULE,
        device_class=SensorDeviceClass.ENERGY_STORAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HyundaiKiaSensorEntityDescription(
        key="_ev_driving_range",
        translation_key="ev_driving_range",
        icon="mdi:road-variant",
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=DYNAMIC_UNIT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    HyundaiKiaSensorEntityDescription(
        key="_fuel_driving_range",
        translation_key="fuel_driving_range",
        icon="mdi:road-variant",
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=DYNAMIC_UNIT,
        # A PHEV's fuel range can be None at setup (kia_uvo #2162).
        exists=lambda vehicle: (
            vehicle.engine_type == ENGINE_TYPES.PHEV
            or vehicle._fuel_driving_range is not None
        ),
    ),
    HyundaiKiaSensorEntityDescription(
        key="fuel_level",
        translation_key="fuel_level",
        native_unit_of_measurement=PERCENTAGE,
        icon="mdi:fuel",
        state_class=SensorStateClass.MEASUREMENT,
    ),
    HyundaiKiaSensorEntityDescription(
        key="_air_temperature",
        translation_key="air_temperature",
        native_unit_of_measurement=DYNAMIC_UNIT,
        device_class=SensorDeviceClass.TEMPERATURE,
        # The setpoint is transient — it is None while climate is off
        # (USA returns airTemp.value "OFF"), so don't gate on it. Gate
        # on climate presence (air_control_is_on, the same signal the
        # climate entity uses) to avoid creating an unusable sensor on
        # vehicles that report no climate. A None setpoint -> HA
        # `unknown`; the real setpoint arrives on the next poll.
        exists=lambda vehicle: (
            vehicle.air_control_is_on is not None
            or vehicle._air_temperature is not None
        ),
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_estimated_current_charge_duration",
        translation_key="ev_estimated_current_charge_duration",
        icon="mdi:ev-station",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_estimated_fast_charge_duration",
        translation_key="ev_estimated_fast_charge_duration",
        icon="mdi:ev-station",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_estimated_portable_charge_duration",
        translation_key="ev_estimated_portable_charge_duration",
        icon="mdi:ev-station",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_estimated_station_charge_duration",
        translation_key="ev_estimated_station_charge_duration",
        icon="mdi:ev-station",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    # Target charge range is transient — None at setup when the car is
    # asleep, telematics omits dte.rangeByFuel.totalAvailableRange, or
    # targetSOClist has a single entry (one of the two indices is then
    # absent). Value-gating here drops the entity permanently ("no longer
    # provided") on a version-update reload, and it only returns on a
    # manual reload while the value happens to be present. Gate on the
    # stable EV/PHEV capability instead so a later coordinator poll can
    # publish the range. None -> HA `unknown` until the next poll. See
    # #1842. The same gate applies to both sensors below.
    HyundaiKiaSensorEntityDescription(
        key="_ev_target_range_charge_AC",
        translation_key="ev_target_range_charge_ac",
        icon="mdi:ev-station",
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=DYNAMIC_UNIT,
        exists=lambda vehicle: (
            _is_electrified(vehicle) or vehicle._ev_target_range_charge_AC is not None
        ),
    ),
    HyundaiKiaSensorEntityDescription(
        key="_ev_target_range_charge_DC",
        translation_key="ev_target_range_charge_dc",
        icon="mdi:ev-station",
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=DYNAMIC_UNIT,
        exists=lambda vehicle: (
            _is_electrified(vehicle) or vehicle._ev_target_range_charge_DC is not None
        ),
    ),
    HyundaiKiaSensorEntityDescription(
        key="total_power_consumed",
        translation_key="total_power_consumed",
        icon="mdi:car-electric",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
    ),
    HyundaiKiaSensorEntityDescription(
        key="total_power_regenerated",
        translation_key="total_power_regenerated",
        icon="mdi:car-electric",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
    ),
    # Need to remove km hard coding.  Underlying API needs this fixed first.  EU always does KM.
    HyundaiKiaSensorEntityDescription(
        key="power_consumption_30d",
        translation_key="power_consumption_30d",
        icon="mdi:car-electric",
        device_class=SensorDeviceClass.ENERGY_DISTANCE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfEnergyDistance.WATT_HOUR_PER_KM,
        suggested_display_precision=1,
    ),
    HyundaiKiaSensorEntityDescription(
        key="front_left_seat_status",
        translation_key="front_left_seat_status",
        icon="mdi:car-seat-heater",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HyundaiKiaSensorEntityDescription(
        key="front_right_seat_status",
        translation_key="front_right_seat_status",
        icon="mdi:car-seat-heater",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HyundaiKiaSensorEntityDescription(
        key="rear_left_seat_status",
        translation_key="rear_left_seat_status",
        icon="mdi:car-seat-heater",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HyundaiKiaSensorEntityDescription(
        key="rear_right_seat_status",
        translation_key="rear_right_seat_status",
        icon="mdi:car-seat-heater",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HyundaiKiaSensorEntityDescription(
        key="_geocode_name",
        translation_key="geocode_name",
        icon="mdi:map",
        # The geocoded address is transient — it lives in memory and is None
        # right after a restart/reload until a poll with coordinates
        # succeeds. Don't gate creation on it: a None at setup means the
        # entity isn't yielded and HA marks it "no longer provided", with no
        # return until the next reload, even after location recovers
        # (kia_uvo #1844). Always create; None -> HA `unknown`.
        exists=lambda _: True,
    ),
    HyundaiKiaSensorEntityDescription(
        key="dtc_count",
        translation_key="dtc_count",
        icon="mdi:alert-circle",
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_first_departure_time",
        translation_key="ev_first_departure_time",
        icon="mdi:clock-outline",
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_second_departure_time",
        translation_key="ev_second_departure_time",
        icon="mdi:clock-outline",
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_off_peak_start_time",
        translation_key="ev_off_peak_start_time",
        icon="mdi:clock-outline",
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_off_peak_end_time",
        translation_key="ev_off_peak_end_time",
        icon="mdi:clock-outline",
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_connector_lock_state",
        translation_key="ev_connector_lock_state",
        icon="mdi:lock",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_connector_lock_state_name,
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_charging_current",
        translation_key="ev_charging_current",
        icon="mdi:lightning-bolt-circle",
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.POWER_FACTOR,
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_charging_power",
        translation_key="ev_charging_power",
        icon="mdi:flash",
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        # Charging power is transient and usually None at setup while
        # the vehicle is unplugged. Create the sensor for electrified
        # vehicles so a later coordinator poll can publish the value
        # without requiring an integration reload.
        exists=lambda vehicle: (
            _is_electrified(vehicle) or vehicle.ev_charging_power is not None
        ),
    ),
    HyundaiKiaSensorEntityDescription(
        key="VIN",
        translation_key="vehicle_identification_number",
        icon="mdi:identifier",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HyundaiKiaSensorEntityDescription(
        key="_outside_temperature",
        translation_key="outside_temperature",
        icon="mdi:thermometer",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=DYNAMIC_UNIT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HyundaiKiaSensorEntityDescription(
        key="engine_type",
        translation_key="engine_type",
        icon="mdi:engine",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_battery_chiller_rpm",
        translation_key="ev_battery_chiller_rpm",
        icon="mdi:fan",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="rpm",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_first_departure_days",
        translation_key="ev_first_departure_days",
        icon="mdi:calendar-clock",
        entity_category=EntityCategory.DIAGNOSTIC,
        exists=lambda vehicle: (
            getattr(vehicle, "ev_first_departure_enabled", None) is not None
            or getattr(vehicle, "ev_first_departure_time", None) is not None
            or getattr(vehicle, "ev_first_departure_days", None) is not None
        ),
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_second_departure_days",
        translation_key="ev_second_departure_days",
        icon="mdi:calendar-clock",
        entity_category=EntityCategory.DIAGNOSTIC,
        exists=lambda vehicle: (
            getattr(vehicle, "ev_second_departure_enabled", None) is not None
            or getattr(vehicle, "ev_second_departure_time", None) is not None
            or getattr(vehicle, "ev_second_departure_days", None) is not None
        ),
    ),
    HyundaiKiaSensorEntityDescription(
        key="_ev_first_departure_climate_temperature",
        translation_key="ev_first_departure_climate_temperature",
        icon="mdi:thermometer",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=DYNAMIC_UNIT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HyundaiKiaSensorEntityDescription(
        key="_ev_second_departure_climate_temperature",
        translation_key="ev_second_departure_climate_temperature",
        icon="mdi:thermometer",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=DYNAMIC_UNIT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_battery_pack_voltage",
        translation_key="ev_battery_pack_voltage",
        icon="mdi:car-battery",
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_battery_temperature_min",
        translation_key="ev_battery_temperature_min",
        icon="mdi:thermometer-low",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=DYNAMIC_UNIT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_battery_temperature_max",
        translation_key="ev_battery_temperature_max",
        icon="mdi:thermometer-high",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=DYNAMIC_UNIT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_battery_water_temperature",
        translation_key="ev_battery_water_temperature",
        icon="mdi:thermometer-water",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=DYNAMIC_UNIT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_power_consumption_air_conditioning",
        translation_key="ev_power_consumption_air_conditioning",
        icon="mdi:air-conditioner",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_power_consumption_battery_cooling",
        translation_key="ev_power_consumption_battery_cooling",
        icon="mdi:snowflake",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_power_consumption_battery_heater",
        translation_key="ev_power_consumption_battery_heater",
        icon="mdi:radiator",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HyundaiKiaSensorEntityDescription(
        key="location_last_updated_at",
        translation_key="location_last_updated_at",
        icon="mdi:map-clock",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    # Transient like _air_temperature above: some backends (AU/NZ)
    # report the TPMS no-data sentinel whenever the car is parked
    # — nearly always the case at setup — so don't gate on the
    # value. The parsed unit is the capability signal: non-None
    # exactly for direct-TPMS vehicles (known PressureUnit), None
    # for indirect TPMS (PressureUnit 3, e.g. KONA — #1786) and
    # old-protocol vehicles, which never report a numeric
    # pressure. While parked the backend reports no-data sentinels,
    # so the sensor retains its last known reading and restores it
    # across restarts rather than dropping to `unknown`. The same
    # gate applies to all four tire_pressure_* sensors below.
    HyundaiKiaSensorEntityDescription(
        key="tire_pressure_front_left",
        translation_key="tire_pressure_front_left",
        device_class=SensorDeviceClass.PRESSURE,
        native_unit_of_measurement=DYNAMIC_UNIT,
        state_class=SensorStateClass.MEASUREMENT,
        exists=lambda vehicle: (
            vehicle.tire_pressure_front_left is not None
            or vehicle.tire_pressure_unit is not None
        ),
    ),
    HyundaiKiaSensorEntityDescription(
        key="tire_pressure_front_right",
        translation_key="tire_pressure_front_right",
        device_class=SensorDeviceClass.PRESSURE,
        native_unit_of_measurement=DYNAMIC_UNIT,
        state_class=SensorStateClass.MEASUREMENT,
        exists=lambda vehicle: (
            vehicle.tire_pressure_front_right is not None
            or vehicle.tire_pressure_unit is not None
        ),
    ),
    HyundaiKiaSensorEntityDescription(
        key="tire_pressure_rear_left",
        translation_key="tire_pressure_rear_left",
        device_class=SensorDeviceClass.PRESSURE,
        native_unit_of_measurement=DYNAMIC_UNIT,
        state_class=SensorStateClass.MEASUREMENT,
        exists=lambda vehicle: (
            vehicle.tire_pressure_rear_left is not None
            or vehicle.tire_pressure_unit is not None
        ),
    ),
    HyundaiKiaSensorEntityDescription(
        key="tire_pressure_rear_right",
        translation_key="tire_pressure_rear_right",
        device_class=SensorDeviceClass.PRESSURE,
        native_unit_of_measurement=DYNAMIC_UNIT,
        state_class=SensorStateClass.MEASUREMENT,
        exists=lambda vehicle: (
            vehicle.tire_pressure_rear_right is not None
            or vehicle.tire_pressure_unit is not None
        ),
    ),
    HyundaiKiaSensorEntityDescription(
        key="drive_mode",
        translation_key="drive_mode",
        icon="mdi:car-cog",
    ),
    HyundaiKiaSensorEntityDescription(
        key="gear_position",
        translation_key="gear_position",
        icon="mdi:car-shift-pattern",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HyundaiKiaSensorEntityDescription(
        key="steering_wheel_heat_step",
        translation_key="steering_wheel_heat_step",
        icon="mdi:steering",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_v2l_discharge_remain_time",
        translation_key="ev_v2l_discharge_remain_time",
        icon="mdi:battery-charging-low",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        exists=lambda vehicle: (
            vehicle.ev_v2l_discharge_limit is not None
            or vehicle.ev_v2l_mode is not None
            or vehicle.ev_v2l_discharge_dte is not None
        ),
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_v2l_discharge_dte",
        translation_key="ev_v2l_discharge_dte",
        icon="mdi:road-variant",
        entity_category=EntityCategory.DIAGNOSTIC,
        exists=lambda vehicle: (
            vehicle.ev_v2l_discharge_limit is not None
            or vehicle.ev_v2l_mode is not None
            or vehicle.ev_v2l_discharge_dte is not None
        ),
    ),
    HyundaiKiaSensorEntityDescription(
        key="ev_v2l_mode",
        translation_key="ev_v2l_mode",
        icon="mdi:speedometer",
        entity_category=EntityCategory.DIAGNOSTIC,
        exists=lambda vehicle: (
            vehicle.ev_v2l_discharge_limit is not None
            or vehicle.ev_v2l_mode is not None
            or vehicle.ev_v2l_discharge_dte is not None
        ),
    ),
    HyundaiKiaSensorEntityDescription(
        key="average_fuel_economy_accumulated",
        translation_key="average_fuel_economy_accumulated",
        icon="mdi:gas-station",
        native_unit_of_measurement=DYNAMIC_UNIT,
        state_class=SensorStateClass.MEASUREMENT,
        exists=lambda vehicle: vehicle.average_fuel_economy_unit is not None,
    ),
    HyundaiKiaSensorEntityDescription(
        key="average_fuel_economy_drive",
        translation_key="average_fuel_economy_drive",
        icon="mdi:gas-station",
        native_unit_of_measurement=DYNAMIC_UNIT,
        state_class=SensorStateClass.MEASUREMENT,
        exists=lambda vehicle: vehicle.average_fuel_economy_unit is not None,
    ),
    HyundaiKiaSensorEntityDescription(
        key="average_fuel_economy_after_refuel",
        translation_key="average_fuel_economy_after_refuel",
        icon="mdi:gas-station",
        native_unit_of_measurement=DYNAMIC_UNIT,
        state_class=SensorStateClass.MEASUREMENT,
        exists=lambda vehicle: vehicle.average_fuel_economy_unit is not None,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up sensor platform."""
    coordinator = hass.data[DOMAIN][config_entry.unique_id]
    entities: list[SensorEntity] = []
    for vehicle_id in coordinator.vehicle_manager.vehicles:
        vehicle: Vehicle = coordinator.vehicle_manager.vehicles[vehicle_id]
        # /drvhistory sensors: an electrified vehicle in a polling region can
        # legitimately have no data at setup (idle car, empty endpoint
        # response — every region implementation returns None then, so the
        # fields and daily_stats read back None). Data presence must not
        # gate creation for those: entities dropped here only come back
        # after the next reload (#1896). Same pattern as `_geocode_name`
        # (#1844).
        # `region` is the int index into REGIONS (config_flow stores ints);
        # entity.py already relies on that.
        region_name: str = REGIONS.get(coordinator.vehicle_manager.region, "")
        drvhistory_vehicle = vehicle.engine_type in _DRVHISTORY_ENGINE_TYPES.get(
            region_name, frozenset()
        )
        for description in SENSOR_DESCRIPTIONS:
            if (
                description.key == "_geocode_name"
                and not coordinator.vehicle_manager.geocode_api_enable
            ):
                # Created only when the geolocation option is on: without it
                # the library never runs the geocode lookup, so the sensor
                # would sit `unknown` forever. With the option on, a None at
                # setup must not gate creation — see the `_geocode_name`
                # description above. Gated here, not in `exists`, because the
                # option is coordinator state.
                continue
            if description.key in _DRVHISTORY_KEYS:
                create = drvhistory_vehicle and (
                    description.key != "total_power_regenerated"
                    or region_name in _DRVHISTORY_REGEN_REGIONS
                )
            else:
                create = (
                    description.exists(vehicle)
                    if description.exists is not None
                    else getattr(vehicle, description.key, None) is not None
                )
            if create:
                entities.append(
                    HyundaiKiaConnectSensor(coordinator, description, vehicle)
                )
        if drvhistory_vehicle:
            # Always created in /drvhistory-polling regions (#1896): the
            # entities report `unknown` when the endpoint returns no data.
            entities.append(
                DailyDrivingStatsEntity(
                    coordinator, coordinator.vehicle_manager.vehicles[vehicle_id]
                )
            )
            entities.append(
                TodaysDailyDrivingStatsEntity(
                    coordinator, coordinator.vehicle_manager.vehicles[vehicle_id]
                )
            )
        entities.append(
            VehicleEntity(coordinator, coordinator.vehicle_manager.vehicles[vehicle_id])
        )
    for vehicle_id in coordinator.vehicle_manager.vehicles:
        if await coordinator.async_supports_svm(vehicle_id):
            entities.append(
                SVMStatusSensor(
                    coordinator, coordinator.vehicle_manager.vehicles[vehicle_id]
                )
            )
    async_add_entities(entities)


PARALLEL_UPDATES = 0


class HyundaiKiaConnectSensor(RestoreSensor, SensorEntity, HyundaiKiaConnectEntity):
    """Hyundai / Kia Connect sensor class."""

    entity_description: HyundaiKiaSensorEntityDescription

    def __init__(
        self,
        coordinator: HyundaiKiaConnectDataUpdateCoordinator,
        description: HyundaiKiaSensorEntityDescription,
        vehicle: Vehicle,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, vehicle)
        self.entity_description = description
        self._key = description.key
        self._last_dynamic_unit: str | None = None
        self._last_known_value: StateType | None = None
        if self._key in TIRE_PRESSURE_KEYS:
            initial_value = getattr(vehicle, self._key, None)
            if initial_value is not None:
                self._last_known_value = cast(StateType, initial_value)
        self._attr_unique_id = f"{DOMAIN}_{vehicle.id}_{self._key}"
        self._attr_icon = description.icon
        self._attr_state_class = description.state_class
        self._attr_device_class = description.device_class
        if description.entity_category:
            self._attr_entity_category = description.entity_category
        # For electrified vehicles (BEV/PHEV) the traction battery is the
        # device's primary battery. Drop the battery device_class from the
        # 12 V auxiliary sensor so Home Assistant's device-page battery picker
        # (which selects the first sensor with device_class=battery, ignoring
        # entity_category) shows the EV battery instead of the 12 V level.
        # HEV/ICE keep the 12 V as their battery. See issue #1749.
        if description.key == "car_battery_percentage":
            engine_type = getattr(vehicle, "engine_type", None)
            if engine_type in (ENGINE_TYPES.EV, ENGINE_TYPES.PHEV):
                self._attr_device_class = None

    @property
    def native_value(self) -> StateType | datetime:
        """Return the value reported by the sensor."""
        if self.entity_description.value_fn is not None:
            return self.entity_description.value_fn(self.vehicle)
        value = getattr(self.vehicle, self._key)
        if self._key == "ev_charging_current":
            return CHARGING_CURRENTS.get(value, None)
        if self._key in ("ev_first_departure_days", "ev_second_departure_days"):
            if isinstance(value, list) and value:
                return ", ".join(str(d) for d in value)
            if value in (None, [], ""):
                return "None"
            return cast(StateType | datetime, value)
        if self._key in TIRE_PRESSURE_KEYS:
            value = getattr(self.vehicle, self._key, None)
            if value is not None:
                return cast(StateType, value)
            return self._last_known_value
        return cast(StateType | datetime, value)

    async def async_added_to_hass(self) -> None:
        """Restore the last known dynamic unit and value after a restart."""
        await super().async_added_to_hass()
        last_sensor_data = await self.async_get_last_sensor_data()
        if last_sensor_data is not None:
            if last_sensor_data.native_unit_of_measurement:
                self._last_dynamic_unit = last_sensor_data.native_unit_of_measurement
            if (
                self._key in TIRE_PRESSURE_KEYS
                and self._last_known_value is None
                and last_sensor_data.native_value is not None
            ):
                self._last_known_value = cast(StateType, last_sensor_data.native_value)

        if (
            self._key in TIRE_PRESSURE_KEYS
            and self._last_known_value is None
            and (last_state := await self.async_get_last_state()) is not None
            and last_state.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE)
        ):
            try:
                self._last_known_value = (
                    float(last_state.state)
                    if "." in last_state.state
                    else int(last_state.state)
                )
            except ValueError:
                pass

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        if self._key in TIRE_PRESSURE_KEYS:
            value = getattr(self.vehicle, self._key, None)
            if value is not None:
                self._last_known_value = cast(StateType, value)
        super()._handle_coordinator_update()

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Return the reported unit, falling back to the last known unit.

        A poll whose payload omits the unit block would otherwise publish a
        unitless state for DYNAMIC_UNIT sensors while the device_class stays,
        which trips the recorder units_changed repair on every dropout
        (issue #1894).
        """
        if self.entity_description.native_unit_of_measurement == DYNAMIC_UNIT:
            unit = cast(str | None, getattr(self.vehicle, self._key + "_unit", None))
            if unit is not None:
                self._last_dynamic_unit = unit
                return unit
            return self._last_dynamic_unit
        return self.entity_description.native_unit_of_measurement

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the geocoded address or DTC descriptions, if applicable."""
        if self.entity_description.key == "_geocode_name":
            return {"address": self.vehicle._geocode_address}
        elif self.entity_description.key == "dtc_count":
            return {"DTC Text": self.vehicle.dtc_descriptions}
        return {}


class VehicleEntity(SensorEntity, HyundaiKiaConnectEntity):
    """Sensor exposing the raw vehicle data as attributes."""

    _attr_translation_key = "data"

    def __init__(
        self,
        coordinator: HyundaiKiaConnectDataUpdateCoordinator,
        vehicle: Vehicle,
    ) -> None:
        """Initialize the vehicle data sensor."""
        super().__init__(coordinator, vehicle)

    @property
    def native_value(self) -> StateType:
        """Return a constant state; the data lives in the attributes."""
        return "on"

    @property
    def is_on(self) -> bool:
        """Return True; this sensor is always on."""
        return True

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the raw vehicle data and name."""
        return {
            "vehicle_data": self.vehicle.data,
            "vehicle_name": self.vehicle.name,
        }

    @property
    def unique_id(self) -> str:
        """Return the unique ID."""
        return f"{DOMAIN}-all-data-{self.vehicle.id}"


class DailyDrivingStatsEntity(SensorEntity, HyundaiKiaConnectEntity):
    """Number of days of driving stats, with each day as an attribute."""

    _attr_translation_key = "daily_driving_stats"

    def __init__(
        self,
        coordinator: HyundaiKiaConnectDataUpdateCoordinator,
        vehicle: Vehicle,
    ) -> None:
        """Initialize the daily driving stats sensor."""
        super().__init__(coordinator, vehicle)

    @property
    def native_value(self) -> StateType:
        """Return the number of days, or None when no data arrived."""
        if not self.vehicle.daily_stats:
            return None
        return len(self.vehicle.daily_stats)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the driving stats for each day, keyed by date."""
        m: dict[str, Any] = {}
        for day in self.vehicle.daily_stats or []:
            if day.date is None:
                continue
            key = day.date.strftime("%Y-%m-%d")
            value = {
                "total_consumed": day.total_consumed,
                "engine_consumption": day.engine_consumption,
                "climate_consumption": day.climate_consumption,
                "onboard_electronics_consumption": day.onboard_electronics_consumption,
                "battery_care_consumption": day.battery_care_consumption,
                "regenerated_energy": day.regenerated_energy,
                "distance": day.distance,
            }
            m[key] = value
        return m

    @property
    def unique_id(self) -> str:
        """Return the unique ID."""
        return f"{DOMAIN}-daily-driving-stats-{self.vehicle.id}"

    @property
    def native_unit_of_measurement(self) -> str:
        """Return days as the unit."""
        return UnitOfTime.DAYS


class TodaysDailyDrivingStatsEntity(SensorEntity, HyundaiKiaConnectEntity):
    """Today's driving stats, zeroed until the API reports today."""

    _attr_translation_key = "todays_daily_driving_stats"

    def __init__(
        self,
        coordinator: HyundaiKiaConnectDataUpdateCoordinator,
        vehicle: Vehicle,
    ) -> None:
        """Initialize today's driving stats sensor."""
        super().__init__(coordinator, vehicle)

    @property
    def native_value(self) -> StateType:
        """Return today's date."""
        today = date.today()
        todayskey = today.strftime("%Y-%m-%d")
        return todayskey

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return today's driving stats."""
        today = date.today()
        todayskey = today.strftime("%Y-%m-%d")
        m: dict[str, Any] = {
            "today_date": todayskey,
            "total_consumed": 0,
            "engine_consumption": 0,
            "climate_consumption": 0,
            "onboard_electronics_consumption": 0,
            "battery_care_consumption": 0,
            "regenerated_energy": 0,
            "distance": 0,
        }
        for day in self.vehicle.daily_stats or []:
            if day.date is None:
                continue
            key = day.date.strftime("%Y-%m-%d")
            if key == todayskey:
                todayvalue = {
                    "today_date": key,
                    "total_consumed": day.total_consumed,
                    "engine_consumption": day.engine_consumption,
                    "climate_consumption": day.climate_consumption,
                    "onboard_electronics_consumption": day.onboard_electronics_consumption,
                    "battery_care_consumption": day.battery_care_consumption,
                    "regenerated_energy": day.regenerated_energy,
                    "distance": day.distance,
                }
                m = todayvalue
                break
        return m

    @property
    def unique_id(self) -> str:
        """Return the unique ID."""
        return f"{DOMAIN}-todays-daily-driving-stats-{self.vehicle.id}"


class SVMStatusSensor(SensorEntity, HyundaiKiaConnectEntity):
    """SVM capture metadata sensor (companion to the SVM image entity).

    The image entity cannot expose extra state attributes (ImageEntity
    finalizes state_attributes), so metadata is exposed here.
    """

    _attr_translation_key = "svm_status"
    _attr_icon = "mdi:camera-iris"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(
        self,
        coordinator: HyundaiKiaConnectDataUpdateCoordinator,
        vehicle: Vehicle,
    ) -> None:
        """Initialize the SVM status sensor."""
        super().__init__(coordinator, vehicle)
        self._attr_unique_id = f"{DOMAIN}_{vehicle.id}_svm_status"

    @property
    def available(self) -> bool:
        """Return True if cached SVM details are available."""
        return self.coordinator.get_cached_svm_details(self.vehicle.id) is not None

    @property
    def native_value(self) -> datetime | None:
        """Return the capture timestamp of the latest SVM image."""
        details = self.coordinator.get_cached_svm_details(self.vehicle.id)
        if details is None:
            return None
        captured_at: datetime | None = details.captured_at
        return captured_at

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return SVM metadata attributes."""
        details = self.coordinator.get_cached_svm_details(self.vehicle.id)
        if details is None:
            return {}
        return {
            "heading": details.heading,
            "speed": (
                {"value": details.speed[0], "unit": details.speed[1]}
                if details.speed and details.speed[0] is not None
                else None
            ),
            "door_open": details.door_open,
            "trunk_open": details.trunk_open,
        }
