"""Tests for the sw-update entities and their gating."""

import asyncio
from typing import Any
from unittest.mock import MagicMock

from hyundai_kia_connect_api import Vehicle

from custom_components.kia_uvo.binary_sensor import (
    SENSOR_DESCRIPTIONS as BS_DESCRIPTIONS,
    async_setup_entry as bs_setup,
)
from custom_components.kia_uvo.const import DOMAIN
from custom_components.kia_uvo.coordinator import HyundaiKiaConnectDataUpdateCoordinator
from custom_components.kia_uvo.sensor import (
    SENSOR_DESCRIPTIONS as S_DESCRIPTIONS,
    async_setup_entry as s_setup,
)


def _vehicle(flag: bool | None, available: bool | None, target: str | None) -> Vehicle:
    vehicle = Vehicle(id="v1", name="t", model="t")
    vehicle.supports.sw_update_info = flag
    vehicle.sw_update_available = available
    vehicle.sw_update_target = target
    return vehicle


def _descriptions():
    bs = next(d for d in BS_DESCRIPTIONS if d.key == "sw_update_available")
    target = next(d for d in S_DESCRIPTIONS if d.key == "sw_update_target")
    stamp = next(d for d in S_DESCRIPTIONS if d.key == "sw_update_last_updated_at")
    return bs, target, stamp


def test_binary_sensor_gate_is_flag_only() -> None:
    description = _descriptions()[0]
    assert description.exists(_vehicle(True, True, "x")) is True
    assert description.exists(_vehicle(False, True, "x")) is False
    assert description.exists(_vehicle(None, True, "x")) is False


def test_binary_sensor_is_on_passthrough_keeps_none_unknown() -> None:
    (bs, _target, _stamp) = _descriptions()
    assert bs.is_on(_vehicle(True, True, "x")) is True
    assert bs.is_on(_vehicle(True, False, "x")) is False
    assert bs.is_on(_vehicle(True, None, None)) is None


def test_setup_creates_both_sensor_types_only_for_flagged_vehicle() -> None:
    coordinator = HyundaiKiaConnectDataUpdateCoordinator.__new__(
        HyundaiKiaConnectDataUpdateCoordinator
    )
    coordinator.vehicle_manager = MagicMock()
    coordinator.vehicle_manager.vehicles = {
        "v1": _vehicle(True, True, "x"),
        "v2": _vehicle(None, None, None),
    }
    coordinator._push_enabled = False
    added: list[Any] = []

    hass = MagicMock()
    hass.data = {DOMAIN: {"entry-1": coordinator}}
    entry = MagicMock()
    entry.unique_id = "entry-1"

    asyncio.run(bs_setup(hass, entry, lambda e: added.extend(e)))
    asyncio.run(s_setup(hass, entry, lambda e: added.extend(e)))

    keys = sorted(
        e.entity_description.key
        for e in added
        if getattr(e, "entity_description", None) is not None
        and e.entity_description.key.startswith("sw_update")
    )
    assert keys == [
        "sw_update_available",
        "sw_update_last_updated_at",
        "sw_update_target",
    ]
