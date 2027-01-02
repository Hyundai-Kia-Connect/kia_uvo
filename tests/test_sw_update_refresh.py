"""Tests for the 7-day sw-update portal refresh in the coordinator."""

import asyncio
import datetime as dt
from typing import Any
from unittest.mock import MagicMock

from hyundai_kia_connect_api import Vehicle
import pytest

from custom_components.kia_uvo.const import SW_UPDATE_REFRESH_SECONDS
from custom_components.kia_uvo.coordinator import HyundaiKiaConnectDataUpdateCoordinator
from custom_components.kia_uvo.update import (
    UPDATE_DESCRIPTIONS,
    HyundaiKiaConnectUpdateEntity,
)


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
    coordinator._vehicle_failures = {}
    coordinator._sw_update_backoff = {}
    return coordinator, coordinator.vehicle_manager


def _vehicle(flag: bool | None, last_updated: dt.datetime | None) -> Vehicle:
    vehicle = Vehicle(id="v1", name="t", model="t")
    vehicle.supports.sw_update_info = flag
    vehicle.VIN = "test-vin"
    vehicle.software_version = "260312"
    vehicle.sw_update_last_updated_at = last_updated
    return vehicle


@pytest.mark.asyncio
async def test_single_vehicle_read_skips_catalog_until_account_poll() -> None:
    coordinator, manager = _coordinator_with(_vehicle(True, None))
    await coordinator._async_poll_vehicle("v1", mode="cached")
    manager.update_sw_update_info.assert_not_called()

    await coordinator._async_poll_vehicles(mode="cached")
    manager.update_sw_update_info.assert_called_once_with("v1")


def test_refresh_skipped_when_recently_checked() -> None:
    coordinator, manager = _coordinator_with(
        _vehicle(True, dt.datetime.now(dt.UTC) - dt.timedelta(days=1))
    )

    asyncio.run(coordinator._async_refresh_sw_update("v1"))

    manager.update_sw_update_info.assert_not_called()


def test_refresh_called_when_last_check_older_than_week() -> None:
    coordinator, manager = _coordinator_with(
        _vehicle(
            True,
            dt.datetime.now(dt.UTC)
            - dt.timedelta(seconds=SW_UPDATE_REFRESH_SECONDS + 1),
        )
    )

    asyncio.run(coordinator._async_refresh_sw_update("v1"))

    manager.update_sw_update_info.assert_called_once_with("v1")


@pytest.mark.parametrize("flag", [False, None])
def test_refresh_noop_when_flag_not_true(flag: bool | None) -> None:
    coordinator, manager = _coordinator_with(_vehicle(flag, None))
    asyncio.run(coordinator._async_refresh_sw_update("v1"))
    manager.update_sw_update_info.assert_not_called()


@pytest.mark.parametrize("field", ["enabled", "VIN", "software_version"])
@pytest.mark.asyncio
async def test_poll_waits_for_portal_inputs(field: str) -> None:
    vehicle = _vehicle(True, None)
    value = getattr(vehicle, field)
    setattr(vehicle, field, False if field == "enabled" else None)
    coordinator, manager = _coordinator_with(vehicle)
    await coordinator._async_poll_vehicles(mode="cached")
    manager.update_sw_update_info.assert_not_called()

    setattr(vehicle, field, value)
    await coordinator._async_poll_vehicles(mode="cached")
    manager.update_sw_update_info.assert_called_once_with("v1")


def test_refresh_backs_off_after_portal_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    coordinator, manager = _coordinator_with(_vehicle(True, None))
    manager.update_sw_update_info.side_effect = RuntimeError("test-vin")
    asyncio.run(coordinator._async_refresh_sw_update("v1"))

    asyncio.run(coordinator._async_refresh_sw_update("v1"))

    assert manager.update_sw_update_info.call_count == 1
    assert len(caplog.records) == 1
    assert caplog.records[0].levelname == "WARNING"
    assert "24 hours" in caplog.text
    assert "test-vin" not in caplog.text

    coordinator._sw_update_backoff["v1"] = dt.datetime.now(dt.UTC) - dt.timedelta(
        seconds=1
    )
    asyncio.run(coordinator._async_refresh_sw_update("v1"))

    assert manager.update_sw_update_info.call_count == 2


@pytest.mark.asyncio
async def test_portal_failure_only_disables_update_until_recovery() -> None:
    vehicle = _vehicle(True, dt.datetime.now(dt.UTC) - dt.timedelta(days=8))
    vehicle.sw_update_available = True
    vehicle.sw_update_target = "260828"
    coordinator, manager = _coordinator_with(vehicle)
    coordinator.last_update_success = True
    coordinator._failed_vehicles = set()
    entity = HyundaiKiaConnectUpdateEntity(coordinator, UPDATE_DESCRIPTIONS[0], vehicle)
    assert entity.available

    manager.update_sw_update_info.side_effect = RuntimeError("portal down")
    await coordinator._async_refresh_sw_update("v1")
    assert coordinator.vehicle_available("v1")
    assert not entity.available

    coordinator._sw_update_backoff["v1"] = dt.datetime.now(dt.UTC) - dt.timedelta(
        seconds=1
    )
    manager.update_sw_update_info.side_effect = None
    await coordinator._async_refresh_sw_update("v1")
    assert entity.available
    assert coordinator._sw_update_backoff == {}
