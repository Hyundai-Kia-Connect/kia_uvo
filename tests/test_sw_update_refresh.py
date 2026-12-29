"""Tests for the 7-day sw-update portal refresh in the coordinator."""

import asyncio
import datetime as dt
from typing import Any
from unittest.mock import MagicMock

from hyundai_kia_connect_api import Vehicle

from custom_components.kia_uvo.const import SW_UPDATE_REFRESH_SECONDS
from custom_components.kia_uvo.coordinator import HyundaiKiaConnectDataUpdateCoordinator


class _FakeHass:
    """Runs executor jobs inline, like the isolation-test fake."""

    async def async_add_executor_job(self, func: Any, *args: Any) -> Any:
        return func(*args)


def _coordinator_with(vehicle: Vehicle) -> tuple:
    coordinator = HyundaiKiaConnectDataUpdateCoordinator.__new__(
        HyundaiKiaConnectDataUpdateCoordinator
    )
    coordinator.vehicle_manager = MagicMock()
    coordinator.vehicle_manager.vehicles = {"v1": vehicle}
    coordinator.hass = _FakeHass()
    coordinator._sw_update_backoff = {}
    return coordinator, coordinator.vehicle_manager


def _vehicle(flag: bool | None, stamp: dt.datetime | None) -> Vehicle:
    vehicle = Vehicle(id="v1", name="t", model="t")
    vehicle.supports.sw_update_info = flag  # dynamic — survives lib 5.8.0
    vehicle.sw_update_last_updated_at = stamp
    return vehicle


def test_refresh_called_when_stamp_is_none() -> None:
    coordinator, manager = _coordinator_with(_vehicle(True, None))

    asyncio.run(coordinator._async_refresh_sw_update("v1"))

    manager.update_sw_update_info.assert_called_once_with("v1")


def test_refresh_skipped_when_stamp_fresh() -> None:
    coordinator, manager = _coordinator_with(
        _vehicle(True, dt.datetime.now(dt.UTC) - dt.timedelta(days=1))
    )

    asyncio.run(coordinator._async_refresh_sw_update("v1"))

    manager.update_sw_update_info.assert_not_called()


def test_refresh_called_when_stamp_older_than_week() -> None:
    coordinator, manager = _coordinator_with(
        _vehicle(
            True,
            dt.datetime.now(dt.UTC)
            - dt.timedelta(seconds=SW_UPDATE_REFRESH_SECONDS + 1),
        )
    )

    asyncio.run(coordinator._async_refresh_sw_update("v1"))

    manager.update_sw_update_info.assert_called_once_with("v1")


def test_refresh_noop_when_flag_not_true() -> None:
    for flag in (False, None):
        coordinator, manager = _coordinator_with(_vehicle(flag, None))
        asyncio.run(coordinator._async_refresh_sw_update("v1"))

    manager.update_sw_update_info.assert_not_called()


def test_refresh_swallows_portal_failure() -> None:
    coordinator, manager = _coordinator_with(_vehicle(True, None))
    manager.update_sw_update_info.side_effect = RuntimeError("portal down")

    asyncio.run(coordinator._async_refresh_sw_update("v1"))  # must not raise

    manager.update_sw_update_info.assert_called_once_with("v1")


def test_refresh_backs_off_after_portal_failure() -> None:
    coordinator, manager = _coordinator_with(_vehicle(True, None))
    manager.update_sw_update_info.side_effect = RuntimeError("portal down")
    asyncio.run(coordinator._async_refresh_sw_update("v1"))

    asyncio.run(coordinator._async_refresh_sw_update("v1"))

    assert manager.update_sw_update_info.call_count == 1

    coordinator._sw_update_backoff["v1"] = dt.datetime.now(dt.UTC) - dt.timedelta(
        seconds=1
    )
    asyncio.run(coordinator._async_refresh_sw_update("v1"))

    assert manager.update_sw_update_info.call_count == 2


def test_refresh_clears_backoff_on_success() -> None:
    coordinator, _manager = _coordinator_with(_vehicle(True, None))
    coordinator._sw_update_backoff["v1"] = dt.datetime.now(dt.UTC) - dt.timedelta(
        seconds=1
    )

    asyncio.run(coordinator._async_refresh_sw_update("v1"))

    assert coordinator._sw_update_backoff == {}
