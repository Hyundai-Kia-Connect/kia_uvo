"""The active location button only calls the public VehicleManager method."""

import asyncio
import datetime as dt
from unittest.mock import AsyncMock, MagicMock

from homeassistant.exceptions import HomeAssistantError
from hyundai_kia_connect_api import Vehicle
import pytest

from custom_components.kia_uvo.button import BUTTON_DESCRIPTIONS
from custom_components.kia_uvo.coordinator import HyundaiKiaConnectDataUpdateCoordinator


def _coordinator(result):
    coordinator = HyundaiKiaConnectDataUpdateCoordinator.__new__(
        HyundaiKiaConnectDataUpdateCoordinator
    )
    coordinator._action_lock = asyncio.Lock()
    coordinator.vehicle_manager = MagicMock()
    coordinator.vehicle_manager.update_vehicle_location.return_value = result
    coordinator.async_check_and_refresh_token = AsyncMock()
    coordinator.async_update_listeners = MagicMock()
    coordinator.last_update_success = False
    coordinator._async_unsub_refresh = MagicMock()
    coordinator._debounced_refresh = MagicMock()
    coordinator._listeners = {}
    coordinator.logger = MagicMock()
    coordinator.name = "test"
    coordinator.async_refresh = AsyncMock()
    coordinator.data = {}
    coordinator.hass = MagicMock()

    async def executor(func, *args):
        return func(*args)

    coordinator.hass.async_add_executor_job = AsyncMock(side_effect=executor)
    return coordinator


async def test_location_refresh_uses_manager_without_another_poll():
    coordinator = _coordinator(True)
    await coordinator.async_update_vehicle_location("car")
    coordinator.async_check_and_refresh_token.assert_awaited_once()
    coordinator.vehicle_manager.update_vehicle_location.assert_called_once_with("car")
    assert coordinator.last_update_success is False
    coordinator._async_unsub_refresh.assert_not_called()
    coordinator.async_update_listeners.assert_called_once_with()
    coordinator.async_refresh.assert_not_awaited()
    coordinator.vehicle_manager.force_refresh_vehicle_state.assert_not_called()


async def test_no_fix_reports_failure_without_polling():
    coordinator = _coordinator(False)
    with pytest.raises(HomeAssistantError, match="No new GPS fix"):
        await coordinator.async_update_vehicle_location("car")
    coordinator.async_update_listeners.assert_not_called()
    coordinator.async_refresh.assert_not_awaited()


async def test_location_refresh_does_not_overlap_remote_action():
    coordinator = _coordinator(True)
    async with coordinator._action_lock:
        with pytest.raises(HomeAssistantError, match="Another vehicle action"):
            await coordinator.async_update_vehicle_location("car")
    coordinator.vehicle_manager.update_vehicle_location.assert_not_called()


def test_button_is_gated_on_explicit_capability():
    description = next(d for d in BUTTON_DESCRIPTIONS if d.key == "refresh_location")
    vehicle = Vehicle(id="car")
    assert description.exists_fn(vehicle) is False
    vehicle.supports.location_refresh = True
    assert description.exists_fn(vehicle) is True
    assert description.press_action == "async_update_vehicle_location"


async def test_receipt_sensor_exists_before_first_active_poll(setup_sensors):
    vehicle = Vehicle(id="car")
    vehicle.supports.location_refresh = True
    vehicle.location_last_received_at = None
    sensors = await setup_sensors(vehicle)
    assert sensors["location_last_received_at"].native_value is None
    assert sensors["location_last_updated_at"].native_value is None
    receipt = dt.datetime.now(dt.UTC)
    vehicle.location_last_received_at = receipt
    assert sensors["location_last_received_at"].native_value == receipt
    assert sensors["location_last_updated_at"].native_value is None


async def test_unsupported_vehicle_has_no_receipt_sensor(setup_sensors):
    vehicle = Vehicle(id="car")
    sensors = await setup_sensors(vehicle)
    assert "location_last_received_at" not in sensors
