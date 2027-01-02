"""Boolean validation through the registered scheduling service."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock

from homeassistant.core import HomeAssistant
import pytest
import voluptuous as vol

from custom_components.kia_uvo import services
from custom_components.kia_uvo.const import DOMAIN

BOOLEAN_FIELDS = (
    "first_departure_enabled",
    "second_departure_enabled",
    "charging_enabled",
    "off_peak_charge_only_enabled",
    "climate_enabled",
    "defrost",
)


@pytest.mark.parametrize("field", BOOLEAN_FIELDS)
@pytest.mark.parametrize(
    ("value", "expected"),
    [("false", False), ("true", True), (False, False), (True, True), (None, None)],
)
async def test_schedule_normalizes_booleans(
    monkeypatch: pytest.MonkeyPatch, field: str, value: Any, expected: bool | None
) -> None:
    coordinator = MagicMock()
    coordinator.async_schedule_charging_and_climate = AsyncMock()
    monkeypatch.setattr(
        services, "_get_coordinator_from_device", lambda *_: coordinator
    )
    monkeypatch.setattr(services, "_get_vehicle_id_from_device", lambda *_: "vehicle-1")
    hass = HomeAssistant(".")
    services.async_setup_services(hass)

    await hass.services.async_call(
        DOMAIN,
        services.SERVICE_SCHEDULE_CHARGING_AND_CLIMATE,
        {field: value},
        blocking=True,
    )

    options = coordinator.async_schedule_charging_and_climate.await_args.args[1]
    if field in ("first_departure_enabled", "second_departure_enabled"):
        actual = getattr(options, field.removesuffix("_enabled")).enabled
    else:
        actual = getattr(options, field)
    assert actual is expected
    for omitted in ("charging_enabled", "climate_enabled", "defrost"):
        if omitted != field:
            assert getattr(options, omitted) is None


@pytest.mark.parametrize("field", BOOLEAN_FIELDS)
async def test_schedule_rejects_invalid_booleans(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    coordinator = MagicMock()
    coordinator.async_schedule_charging_and_climate = AsyncMock()
    monkeypatch.setattr(
        services, "_get_coordinator_from_device", lambda *_: coordinator
    )
    monkeypatch.setattr(services, "_get_vehicle_id_from_device", lambda *_: "vehicle-1")
    hass = HomeAssistant(".")
    services.async_setup_services(hass)

    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            services.SERVICE_SCHEDULE_CHARGING_AND_CLIMATE,
            {field: "not-a-boolean"},
            blocking=True,
        )
    coordinator.async_schedule_charging_and_climate.assert_not_awaited()
