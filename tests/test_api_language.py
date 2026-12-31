"""Tests for the language code passed to the API library (#2211)."""

from unittest.mock import MagicMock, patch

from homeassistant.helpers import frame
import pytest

from custom_components.kia_uvo.config_flow import ConfigFlow, InvalidAuth
from custom_components.kia_uvo.coordinator import HyundaiKiaConnectDataUpdateCoordinator

LANGUAGES = [("nb", "no"), ("sv", "sv"), ("en-GB", "en-GB")]


@pytest.mark.parametrize(("language", "expected"), LANGUAGES)
def test_coordinator_language(
    monkeypatch: pytest.MonkeyPatch, language: str, expected: str
) -> None:
    monkeypatch.setattr(frame, "report_usage", lambda *args, **kwargs: None)
    hass = MagicMock()
    hass.config.language = language
    entry = MagicMock()
    entry.data = {"region": 1, "brand": 1, "username": "u", "password": "p", "pin": ""}
    entry.options = {}

    with patch("custom_components.kia_uvo.coordinator.VehicleManager") as manager:
        HyundaiKiaConnectDataUpdateCoordinator(hass, entry)

    assert manager.call_args.kwargs["language"] == expected


@pytest.mark.parametrize(
    "step", ["async_step_credentials_password", "async_step_credentials_token"]
)
@pytest.mark.parametrize(("language", "expected"), LANGUAGES)
async def test_config_flow_language(step: str, language: str, expected: str) -> None:
    flow = ConfigFlow.__new__(ConfigFlow)
    flow.hass = MagicMock()
    flow.hass.config.language = language
    flow._region_data = {"region": 1, "brand": 1}
    flow._is_reconfigure = False
    flow._otp_request = None
    flow.reauth_entry = None

    with (
        patch("custom_components.kia_uvo.config_flow.VehicleManager") as manager,
        patch(
            "custom_components.kia_uvo.config_flow.validate_input",
            side_effect=InvalidAuth,
        ),
        patch.object(ConfigFlow, "async_show_form", return_value="form"),
    ):
        await getattr(flow, step)({"username": "u", "password": "p", "pin": ""})

    assert manager.call_args.kwargs["language"] == expected
