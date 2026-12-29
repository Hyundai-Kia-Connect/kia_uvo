"""Tests for the sw-update platform and its gating."""

import asyncio
from typing import Any
from unittest.mock import MagicMock

from homeassistant.const import Platform
from hyundai_kia_connect_api import Vehicle

from custom_components.kia_uvo import PLATFORMS
from custom_components.kia_uvo.const import DOMAIN
from custom_components.kia_uvo.coordinator import HyundaiKiaConnectDataUpdateCoordinator
from custom_components.kia_uvo.update import (
    UPDATE_DESCRIPTIONS,
    HyundaiKiaConnectUpdateEntity,
    async_setup_entry,
)


def _vehicle(
    flag: bool | None, target: str | None, available: bool | None = None
) -> Vehicle:
    vehicle = Vehicle(id="v1", name="t", model="t")
    vehicle.supports.sw_update_info = flag
    vehicle.software_version = "260312"
    vehicle.sw_update_available = available
    vehicle.sw_update_target = target
    return vehicle


# Live Santa Fe HEV 2026 reads: GSPA headUnitVersion (installed) and the
# portal's preferred EUR target row.
_INSTALLED = "MX5.EUR.ccNC.001.002.260312"
_TARGET = "MX5.EUR.ccNC.001.002.260828"


def test_update_platform_is_registered() -> None:
    """The platform only loads when __init__ forwards it."""
    assert Platform.UPDATE in PLATFORMS


def test_update_entity_gate_is_flag_only() -> None:
    description = UPDATE_DESCRIPTIONS[0]
    assert description.exists(_vehicle(True, "x")) is True
    assert description.exists(_vehicle(False, "x")) is False
    assert description.exists(_vehicle(None, "x")) is False


def test_update_entity_versions() -> None:
    coordinator = HyundaiKiaConnectDataUpdateCoordinator.__new__(
        HyundaiKiaConnectDataUpdateCoordinator
    )
    coordinator.vehicle_manager = MagicMock()
    entity = HyundaiKiaConnectUpdateEntity(
        coordinator, UPDATE_DESCRIPTIONS[0], _vehicle(True, "260828", True)
    )

    assert entity.installed_version == "260312"
    assert entity.latest_version == "260828"
    assert entity.supported_features == 0  # no install — the car takes it, not HA


def test_update_entity_reports_installed_when_read_says_current() -> None:
    coordinator = HyundaiKiaConnectDataUpdateCoordinator.__new__(
        HyundaiKiaConnectDataUpdateCoordinator
    )
    coordinator.vehicle_manager = MagicMock()
    entity = HyundaiKiaConnectUpdateEntity(
        coordinator, UPDATE_DESCRIPTIONS[0], _vehicle(False, None, False)
    )

    assert entity.latest_version == "260312"  # build is in the published set


def test_update_entity_unknown_check_stays_unknown() -> None:
    coordinator = HyundaiKiaConnectDataUpdateCoordinator.__new__(
        HyundaiKiaConnectDataUpdateCoordinator
    )
    coordinator.vehicle_manager = MagicMock()
    entity = HyundaiKiaConnectUpdateEntity(
        coordinator, UPDATE_DESCRIPTIONS[0], _vehicle(None, None)
    )

    assert entity.latest_version is None


def test_update_entity_state_on_real_versions() -> None:
    """HA renders on/off/unknown from the real portal read shapes."""
    coordinator = HyundaiKiaConnectDataUpdateCoordinator.__new__(
        HyundaiKiaConnectDataUpdateCoordinator
    )
    coordinator.vehicle_manager = MagicMock()

    vehicle = _vehicle(True, _TARGET, True)
    vehicle.software_version = _INSTALLED
    entity = HyundaiKiaConnectUpdateEntity(coordinator, UPDATE_DESCRIPTIONS[0], vehicle)
    assert entity.state == "on"

    vehicle = _vehicle(False, None, False)
    vehicle.software_version = _INSTALLED
    entity = HyundaiKiaConnectUpdateEntity(coordinator, UPDATE_DESCRIPTIONS[0], vehicle)
    assert entity.state == "off"  # latest falls back to the installed build

    vehicle = _vehicle(None, None)
    vehicle.software_version = _INSTALLED
    entity = HyundaiKiaConnectUpdateEntity(coordinator, UPDATE_DESCRIPTIONS[0], vehicle)
    assert entity.state is None


def test_setup_creates_entity_only_for_flagged_vehicle() -> None:
    coordinator = HyundaiKiaConnectDataUpdateCoordinator.__new__(
        HyundaiKiaConnectDataUpdateCoordinator
    )
    coordinator.vehicle_manager = MagicMock()
    coordinator.vehicle_manager.vehicles = {
        "v1": _vehicle(True, "t"),
        "v2": _vehicle(None, None),
    }
    coordinator._push_enabled = False
    added: list[Any] = []

    hass = MagicMock()
    hass.data = {DOMAIN: {"entry-1": coordinator}}
    entry = MagicMock()
    entry.unique_id = "entry-1"

    asyncio.run(async_setup_entry(hass, entry, lambda e: added.extend(e)))

    assert [e.unique_id.split("sw_update")[0] for e in added] == [f"{DOMAIN}_v1_"]
