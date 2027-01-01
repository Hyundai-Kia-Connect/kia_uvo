"""Tests for the window cover's WindowRequestOptions."""

from unittest.mock import AsyncMock, MagicMock

from hyundai_kia_connect_api import Vehicle
from hyundai_kia_connect_api.ApiImpl import WindowRequestOptions
from hyundai_kia_connect_api.const import WINDOW_STATE
import pytest

from custom_components.kia_uvo.cover import COVER_DESCRIPTIONS, HyundaiKiaConnectCover


@pytest.mark.parametrize("description", COVER_DESCRIPTIONS, ids=lambda d: d.key)
@pytest.mark.asyncio
async def test_open_sets_only_this_window(description) -> None:
    coordinator = MagicMock()
    coordinator.async_set_windows = AsyncMock()
    vehicle = Vehicle(id="v1")
    cover = HyundaiKiaConnectCover(coordinator, description, vehicle)

    await cover.async_open_cover()

    coordinator.async_set_windows.assert_awaited_once_with(
        "v1",
        WindowRequestOptions(**{description.window_position: WINDOW_STATE.OPEN}),
    )


@pytest.mark.parametrize(
    ("position", "expected"),
    [(0, WINDOW_STATE.CLOSED), (49, WINDOW_STATE.VENTILATION), (50, WINDOW_STATE.OPEN)],
)
@pytest.mark.asyncio
async def test_set_position_uses_requested_window(position, expected) -> None:
    description = COVER_DESCRIPTIONS[0]
    coordinator = MagicMock()
    coordinator.async_set_windows = AsyncMock()
    cover = HyundaiKiaConnectCover(coordinator, description, Vehicle(id="v1"))

    await cover.async_set_cover_position(position=position)

    coordinator.async_set_windows.assert_awaited_once_with(
        "v1", WindowRequestOptions(**{description.window_position: expected})
    )
