"""Tests for resolving device-targeted services to an active vehicle."""

from unittest.mock import MagicMock

from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.exceptions import HomeAssistantError
import pytest

from custom_components.kia_uvo import services
from custom_components.kia_uvo.const import DOMAIN


def _resolve(
    monkeypatch: pytest.MonkeyPatch,
    identifiers: list[tuple[str, str]] | None,
    vehicle_ids: tuple[str, ...] = ("vehicle-1", "vehicle-2"),
    device_id: str | list[str] | None = "device-1",
) -> str:
    coordinator = MagicMock()
    coordinator.vehicle_manager.vehicles = {
        vehicle_id: MagicMock() for vehicle_id in vehicle_ids
    }
    hass = MagicMock()
    hass.data = {DOMAIN: {"config-entry": coordinator}}

    registry = MagicMock()
    entry = None if identifiers is None else MagicMock(identifiers=identifiers)
    # Look up through a dict so an unhashable ID fails as the real registry does.
    registry.async_get.side_effect = {"device-1": entry}.get
    monkeypatch.setattr(services.device_registry, "async_get", lambda _: registry)

    call = MagicMock()
    call.data = {} if device_id is None else {ATTR_DEVICE_ID: device_id}
    return services._get_vehicle_id_from_device(hass, call)


@pytest.mark.parametrize(
    ("identifiers", "error"),
    [
        (None, "Device device-1 not found"),
        ([("other_integration", "vehicle-1")], "No active vehicle found"),
        ([(DOMAIN, "stale-vehicle")], "No active vehicle found"),
    ],
)
def test_single_vehicle_rejects_invalid_explicit_target(
    monkeypatch: pytest.MonkeyPatch,
    identifiers: list[tuple[str, str]] | None,
    error: str,
) -> None:
    with pytest.raises(HomeAssistantError, match=error):
        _resolve(monkeypatch, identifiers, vehicle_ids=("vehicle-1",))


def test_single_vehicle_accepts_matching_explicit_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert (
        _resolve(monkeypatch, [(DOMAIN, "vehicle-1")], vehicle_ids=("vehicle-1",))
        == "vehicle-1"
    )


def test_single_vehicle_preserves_no_target_shortcut(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert (
        _resolve(monkeypatch, None, vehicle_ids=("vehicle-1",), device_id=None)
        == "vehicle-1"
    )


@pytest.mark.parametrize("vehicle_ids", [("vehicle-1",), ("vehicle-1", "vehicle-2")])
def test_target_block_device_list_is_accepted(
    monkeypatch: pytest.MonkeyPatch, vehicle_ids: tuple[str, ...]
) -> None:
    """`target:` blocks, as in docs/examples, pass device_id as a list."""
    assert (
        _resolve(
            monkeypatch,
            [(DOMAIN, "vehicle-1")],
            vehicle_ids=vehicle_ids,
            device_id=["device-1"],
        )
        == "vehicle-1"
    )


def test_target_block_with_several_devices_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(HomeAssistantError, match="only one vehicle device"):
        _resolve(
            monkeypatch,
            [(DOMAIN, "vehicle-1")],
            vehicle_ids=("vehicle-1",),
            device_id=["device-1", "device-2"],
        )


def test_multiple_vehicles_require_a_device(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(HomeAssistantError, match="Select a vehicle device"):
        _resolve(monkeypatch, None, device_id=None)


def test_vehicle_id_resolution_ignores_vin_identifier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A VIN identifier must never be sent to a vehicle-manager lookup."""
    assert (
        _resolve(
            monkeypatch,
            [(DOMAIN, "vehicle-1"), (DOMAIN, "vin:KMH12345678901234")],
        )
        == "vehicle-1"
    )


def test_vehicle_id_resolution_ignores_stale_backend_identifier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only an identifier present in the current vehicle manager is valid."""
    assert (
        _resolve(
            monkeypatch,
            [
                (DOMAIN, "old-vehicle-id"),
                (DOMAIN, "vin:KMH12345678901234"),
                (DOMAIN, "vehicle-2"),
            ],
        )
        == "vehicle-2"
    )


def test_vehicle_id_resolution_rejects_missing_active_vehicle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An alias without a current manager key must fail clearly."""
    with pytest.raises(HomeAssistantError, match="No active vehicle found"):
        _resolve(monkeypatch, [(DOMAIN, "vin:KMH12345678901234")])
