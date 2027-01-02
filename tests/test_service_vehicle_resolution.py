"""Tests for resolving device-targeted services to an active vehicle."""

from unittest.mock import AsyncMock, MagicMock

from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.exceptions import ServiceValidationError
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
    with pytest.raises(ServiceValidationError, match=error):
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
    with pytest.raises(ServiceValidationError, match="only one vehicle device"):
        _resolve(
            monkeypatch,
            [(DOMAIN, "vehicle-1")],
            vehicle_ids=("vehicle-1",),
            device_id=["device-1", "device-2"],
        )


def test_multiple_vehicles_require_a_device(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ServiceValidationError, match="Select a vehicle device"):
        _resolve(monkeypatch, None, device_id=None)


def test_device_with_two_active_vehicles_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ServiceValidationError, match="Multiple active vehicles"):
        _resolve(monkeypatch, [(DOMAIN, "vehicle-1"), (DOMAIN, "vehicle-2")])


def _resolve_account(
    monkeypatch: pytest.MonkeyPatch,
    device_id: str | list[str] | None,
    entry_domain: str = DOMAIN,
) -> tuple[object, object]:
    """Resolve with two accounts, where the device has to pick one."""
    wanted = MagicMock()
    hass = MagicMock()
    hass.data = {DOMAIN: {"account-1": MagicMock(), "account-2": wanted}}
    hass.config_entries.async_get_entry.return_value = MagicMock(
        domain=entry_domain, unique_id="account-2"
    )
    registry = MagicMock()
    registry.async_get.side_effect = {
        "device-1": MagicMock(config_entries={"entry-2"})
    }.get
    monkeypatch.setattr(services.device_registry, "async_get", lambda _: registry)

    call = MagicMock()
    call.data = {} if device_id is None else {ATTR_DEVICE_ID: device_id}
    return services._get_coordinator_from_device(hass, call), wanted


@pytest.mark.parametrize("device_id", ["device-1", ["device-1"]])
def test_multiple_accounts_use_the_device_account(
    monkeypatch: pytest.MonkeyPatch, device_id: str | list[str]
) -> None:
    coordinator, wanted = _resolve_account(monkeypatch, device_id)
    assert coordinator is wanted


@pytest.mark.parametrize(
    ("device_id", "entry_domain", "error"),
    [
        (None, DOMAIN, "Select a vehicle device"),
        ("missing", DOMAIN, "Device missing not found"),
        ("device-1", "other_integration", "config entry found for device"),
    ],
)
def test_multiple_accounts_reject_invalid_target(
    monkeypatch: pytest.MonkeyPatch,
    device_id: str | None,
    entry_domain: str,
    error: str,
) -> None:
    with pytest.raises(ServiceValidationError, match=error):
        _resolve_account(monkeypatch, device_id, entry_domain)


async def test_svm_capture_rejects_unsupported_vehicle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    coordinator = MagicMock()
    coordinator.async_supports_svm = AsyncMock(return_value=False)
    monkeypatch.setattr(
        services, "_get_coordinator_from_device", lambda *_: coordinator
    )
    monkeypatch.setattr(services, "_get_vehicle_id_from_device", lambda *_: "v1")
    hass = MagicMock()
    services.async_setup_services(hass)
    handlers = {
        c.args[1]: c.args[2] for c in hass.services.async_register.call_args_list
    }

    with pytest.raises(ServiceValidationError, match="SVM is not available"):
        await handlers[services.SERVICE_CAPTURE_SVM_IMAGE](MagicMock())
    coordinator.async_request_svm_capture.assert_not_called()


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
    with pytest.raises(ServiceValidationError, match="No active vehicle found"):
        _resolve(monkeypatch, [(DOMAIN, "vin:KMH12345678901234")])
