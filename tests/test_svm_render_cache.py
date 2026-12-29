"""Tests for the coordinator's SVM render cache."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from custom_components.kia_uvo import coordinator as coordinator_module
from custom_components.kia_uvo.coordinator import HyundaiKiaConnectDataUpdateCoordinator


class _FakeHass:
    """Minimal hass whose executor jobs yield to the loop, like the real one."""

    async def async_add_executor_job(self, func: Any, *args: Any) -> Any:
        await asyncio.sleep(0)
        return func(*args)


@pytest.mark.asyncio
async def test_concurrent_view_requests_share_one_render() -> None:
    """The five image entities load together and must not each render."""
    coordinator = HyundaiKiaConnectDataUpdateCoordinator.__new__(
        HyundaiKiaConnectDataUpdateCoordinator
    )
    coordinator.hass = _FakeHass()  # type: ignore[assignment]
    coordinator._svm_details = {"car": MagicMock()}
    coordinator._svm_dewarp = {"car": True}
    coordinator._svm_views = {}
    coordinator._svm_render_lock = asyncio.Lock()

    views = {"front": b"jpeg"}
    with patch.object(coordinator_module, "render_views", return_value=views) as render:
        results = await asyncio.gather(
            *(coordinator.async_get_svm_views("car") for _ in range(5))
        )
        assert results == [views] * 5
        assert render.call_count == 1

        coordinator._svm_dewarp["car"] = False
        await coordinator.async_get_svm_views("car")
        assert render.call_count == 2
