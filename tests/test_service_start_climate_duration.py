"""The start_climate service falls back to the climate-duration select.

The service's own ``duration`` parameter wins; without it the stored
select option applies, so all three start paths share one preference.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.kia_uvo import services


async def _call(monkeypatch: pytest.MonkeyPatch, data: dict[str, object]) -> MagicMock:
    coordinator = MagicMock()
    coordinator.climate_duration_value = MagicMock(return_value=20)
    coordinator.async_start_climate = AsyncMock()
    monkeypatch.setattr(
        services, "_get_coordinator_from_device", lambda *_: coordinator
    )
    monkeypatch.setattr(services, "_get_vehicle_id_from_device", lambda *_: "v1")

    hass = MagicMock()
    services.async_setup_services(hass)
    handlers = {
        c.args[1]: c.args[2] for c in hass.services.async_register.call_args_list
    }
    call = MagicMock()
    call.data = data
    await handlers[services.SERVICE_START_CLIMATE](call)
    return coordinator


async def test_explicit_duration_beats_the_select(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    coordinator = await _call(
        monkeypatch, {"duration": 10, "set_temp": 21, "climate": True}
    )

    options = coordinator.async_start_climate.await_args.args[1]
    assert options.duration == 10


async def test_no_duration_parameter_uses_the_select(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    coordinator = await _call(monkeypatch, {"set_temp": 21, "climate": True})

    options = coordinator.async_start_climate.await_args.args[1]
    assert options.duration == 20
