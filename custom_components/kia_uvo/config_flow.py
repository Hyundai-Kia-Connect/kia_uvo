"""Config flow for Hyundai / Kia Connect integration."""

from __future__ import annotations

import hashlib
import logging
from typing import Any

from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntry, ConfigFlowResult
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_PIN,
    CONF_REGION,
    CONF_SCAN_INTERVAL,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.selector import selector
from hyundai_kia_connect_api import VehicleManager
from hyundai_kia_connect_api.ApiImpl import OTPRequest
from hyundai_kia_connect_api.const import OTP_NOTIFY_TYPE
from hyundai_kia_connect_api.exceptions import AuthenticationError
import voluptuous as vol

from .const import (
    BRAND_HYUNDAI,
    BRANDS,
    CONF_BRAND,
    CONF_ENABLE_GEOLOCATION_ENTITY,
    CONF_ENABLE_PUSH,
    CONF_FORCE_REFRESH_INTERVAL,
    CONF_NO_FORCE_REFRESH_HOUR_FINISH,
    CONF_NO_FORCE_REFRESH_HOUR_START,
    CONF_TOKEN,
    CONF_USE_EMAIL_WITH_GEOCODE_API,
    DEFAULT_ENABLE_GEOLOCATION_ENTITY,
    DEFAULT_ENABLE_PUSH,
    DEFAULT_FORCE_REFRESH_INTERVAL,
    DEFAULT_NO_FORCE_REFRESH_HOUR_FINISH,
    DEFAULT_NO_FORCE_REFRESH_HOUR_START,
    DEFAULT_PIN,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_USE_EMAIL_WITH_GEOCODE_API,
    DOMAIN,
    REGION_EUROPE,
    REGION_EUROPE_CCI,
    REGION_JAPAN,
    REGIONS,
)

_LOGGER = logging.getLogger(__name__)

# Some EU accounts hold only the first 20 password characters; the app
# truncates longer passwords when saving them (#1979).
EU_PASSWORD_TRUNCATION_THRESHOLD = 20


def _auth_error_base(config: dict[str, Any]) -> str:
    """Swap in the password hint for EU regions when the password is >20 chars."""
    if (
        REGIONS[config[CONF_REGION]] in (REGION_EUROPE, REGION_EUROPE_CCI)
        and len(config.get(CONF_PASSWORD) or "") > EU_PASSWORD_TRUNCATION_THRESHOLD
    ):
        return "password_truncated_hint"
    return "invalid_auth"


STEP_REGION_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_REGION): selector(
            {
                "select": {
                    "options": [
                        {"value": str(k), "label": v} for k, v in REGIONS.items()
                    ],
                    "mode": "dropdown",
                }
            }
        ),
        vol.Required(CONF_BRAND): selector(
            {
                "select": {
                    "options": [
                        {"value": str(k), "label": v} for k, v in BRANDS.items()
                    ],
                    "mode": "dropdown",
                }
            }
        ),
    }
)

STEP_RECONFIGURE_DATA_SCHEMA = vol.Schema(
    {
        vol.Required("reconfigure_choice"): selector(
            {
                "select": {
                    "options": [
                        {"value": "reauth", "label": "Re-authenticate your account"},
                        {"value": "pin", "label": "Set / change PIN"},
                    ],
                    "mode": "list",
                }
            }
        ),
    }
)

STEP_PIN_ONLY_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PIN): selector({"text": {"type": "password"}}),
    }
)

STEP_CREDENTIALS_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
        vol.Optional(CONF_PIN, default=DEFAULT_PIN): str,
    }
)

STEP_JAPAN_CREDENTIALS_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
        vol.Required(CONF_PIN): vol.All(str, vol.Length(min=1)),
    }
)

OPTIONS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL): vol.All(
            vol.Coerce(int), vol.Range(min=15, max=999)
        ),
        vol.Required(
            CONF_FORCE_REFRESH_INTERVAL,
            default=DEFAULT_FORCE_REFRESH_INTERVAL,
        ): vol.All(vol.Coerce(int), vol.Range(min=90, max=9999)),
        vol.Required(
            CONF_NO_FORCE_REFRESH_HOUR_START,
            default=DEFAULT_NO_FORCE_REFRESH_HOUR_START,
        ): vol.All(vol.Coerce(int), vol.Range(min=0, max=23)),
        vol.Required(
            CONF_NO_FORCE_REFRESH_HOUR_FINISH,
            default=DEFAULT_NO_FORCE_REFRESH_HOUR_FINISH,
        ): vol.All(vol.Coerce(int), vol.Range(min=0, max=23)),
        vol.Optional(
            CONF_ENABLE_GEOLOCATION_ENTITY,
            default=DEFAULT_ENABLE_GEOLOCATION_ENTITY,
        ): bool,
        vol.Optional(
            CONF_USE_EMAIL_WITH_GEOCODE_API,
            default=DEFAULT_USE_EMAIL_WITH_GEOCODE_API,
        ): bool,
        vol.Optional(
            CONF_ENABLE_PUSH,
            default=DEFAULT_ENABLE_PUSH,
        ): bool,
    }
)


async def validate_input(
    hass: HomeAssistant,
    user_input: dict[str, Any],
    vehicle_manager: VehicleManager,
) -> bool | OTPRequest:
    """Validate the user input allows us to connect."""
    try:
        result = await hass.async_add_executor_job(vehicle_manager.login)

        if not result:
            raise InvalidAuth

        return result
    except AuthenticationError as err:
        raise InvalidAuth from err


class HyundaiKiaConnectOptionFlowHandler(config_entries.OptionsFlowWithReload):
    """Handle an option flow for Hyundai / Kia Connect."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle options init setup."""
        if user_input is not None:
            return self.async_create_entry(
                title=self.config_entry.title, data=user_input
            )

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA, self.config_entry.options
            ),
        )


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Hyundai / Kia Connect."""

    VERSION = 2
    reauth_entry: ConfigEntry | None = None

    def __init__(self) -> None:
        """Initialize the config flow."""
        self._region_data: dict[str, Any] | None = None
        self._vehicle_manager: VehicleManager | None = None
        self._pending_login_data: dict[str, Any] | None = None
        self._otp_request: OTPRequest | None = None
        self._is_reconfigure = False

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> HyundaiKiaConnectOptionFlowHandler:
        """Initiate options flow instance."""
        return HyundaiKiaConnectOptionFlowHandler()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step for region/brand selection."""
        if user_input is None:
            return self.async_show_form(
                step_id="user", data_schema=STEP_REGION_DATA_SCHEMA
            )

        self._region_data = user_input
        self._region_data[CONF_REGION] = int(self._region_data[CONF_REGION])
        self._region_data[CONF_BRAND] = int(self._region_data[CONF_BRAND])
        if (
            REGIONS[self._region_data[CONF_REGION]] == REGION_JAPAN
            and BRANDS[self._region_data[CONF_BRAND]] != BRAND_HYUNDAI
        ):
            return self.async_show_form(
                step_id="user",
                data_schema=STEP_REGION_DATA_SCHEMA,
                errors={CONF_BRAND: "unsupported_japan_brand"},
            )
        # Unused but keeping the code since I suspect token based will be back!
        # if REGIONS[self._region_data[CONF_REGION]] == REGION_EUROPE and (
        #    BRANDS[self._region_data[CONF_BRAND]] == BRAND_KIA
        #    or BRANDS[self._region_data[CONF_BRAND]] == BRAND_HYUNDAI
        # ):
        #    return await self.async_step_credentials_token()
        return await self.async_step_credentials_password()

    def _credentials_schema(self) -> vol.Schema:
        if (
            self._region_data
            and REGIONS[self._region_data[CONF_REGION]] == REGION_JAPAN
        ):
            return STEP_JAPAN_CREDENTIALS_DATA_SCHEMA
        return STEP_CREDENTIALS_DATA_SCHEMA

    def _missing_japan_pin(self, user_input: dict[str, Any]) -> bool:
        return self._credentials_schema() is STEP_JAPAN_CREDENTIALS_DATA_SCHEMA and (
            not isinstance(user_input.get(CONF_PIN), str)
            or not user_input[CONF_PIN].strip()
        )

    async def async_step_credentials_password(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the credentials step."""
        errors = {}

        if user_input is not None:
            if self._missing_japan_pin(user_input):
                return self.async_show_form(
                    step_id="credentials_password",
                    data_schema=self._credentials_schema(),
                    errors={CONF_PIN: "invalid_japan_pin"},
                )
            assert self._region_data is not None
            # Combine region data with credentials
            full_config = {**self._region_data, **user_input}
            self._vehicle_manager = VehicleManager(
                region=full_config[CONF_REGION],
                brand=full_config[CONF_BRAND],
                language=self.hass.config.language,
                username=full_config[CONF_USERNAME],
                password=full_config[CONF_PASSWORD],
                pin=full_config[CONF_PIN],
            )
            try:
                result = await validate_input(
                    self.hass, full_config, self._vehicle_manager
                )
            except InvalidAuth:
                errors["base"] = _auth_error_base(full_config)
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                if isinstance(result, OTPRequest):
                    self._pending_login_data = full_config
                    self._otp_request = result

                    return await self.async_step_select_otp_method()
                if self._is_reconfigure:
                    assert self._vehicle_manager.token is not None
                    return self.async_update_reload_and_abort(
                        self._get_reconfigure_entry(),
                        data_updates={
                            **full_config,
                            CONF_TOKEN: self._vehicle_manager.token.to_dict(),
                        },
                    )
                elif self.reauth_entry is None:
                    title = f"{BRANDS[self._region_data[CONF_BRAND]]} {REGIONS[self._region_data[CONF_REGION]]} {user_input[CONF_USERNAME]}"
                    await self.async_set_unique_id(
                        hashlib.sha256(title.encode("utf-8")).hexdigest()
                    )
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(title=title, data=full_config)
                else:
                    self.hass.config_entries.async_update_entry(
                        self.reauth_entry, data=full_config
                    )
                    await self.hass.config_entries.async_reload(
                        self.reauth_entry.entry_id
                    )
                    return self.async_abort(reason="reauth_successful")

        return self.async_show_form(
            step_id="credentials_password",
            data_schema=self._credentials_schema(),
            errors=errors,
        )

    async def async_step_select_otp_method(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let user choose email or SMS."""
        if user_input is None:
            # Add code to build a list of available OTP methods
            otp_request = self._otp_request
            assert otp_request is not None
            otp_methods = []
            if otp_request.has_email:
                otp_methods.append("EMAIL")
            if otp_request.has_sms:
                otp_methods.append("SMS")
            return self.async_show_form(
                step_id="select_otp_method",
                data_schema=vol.Schema({vol.Required("method"): vol.In(otp_methods)}),
            )
        method = OTP_NOTIFY_TYPE[user_input["method"]]
        vehicle_manager = self._vehicle_manager
        assert vehicle_manager is not None
        await self.hass.async_add_executor_job(vehicle_manager.send_otp, method)

        return await self.async_step_enter_otp()

    async def async_step_enter_otp(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Prompt user to enter the OTP."""
        errors = {}

        if user_input is None:
            return self.async_show_form(
                step_id="enter_otp", data_schema=vol.Schema({vol.Required("otp"): str})
            )

        vehicle_manager = self._vehicle_manager
        assert vehicle_manager is not None
        try:
            await self.hass.async_add_executor_job(
                vehicle_manager.verify_otp_and_complete_login,
                user_input["otp"],
            )
        except AuthenticationError:
            errors["base"] = "invalid_otp"
            return self.async_show_form(
                step_id="enter_otp",
                data_schema=vol.Schema({vol.Required("otp"): str}),
                errors=errors,
            )
        pending_login_data = self._pending_login_data
        assert pending_login_data is not None
        assert vehicle_manager.token is not None
        pending_login_data[CONF_TOKEN] = vehicle_manager.token.to_dict()
        if self._is_reconfigure:
            return self.async_update_reload_and_abort(
                self._get_reconfigure_entry(),
                data_updates=pending_login_data,
            )
        elif self.reauth_entry is None:
            title = f"{BRANDS[pending_login_data[CONF_BRAND]]} {REGIONS[pending_login_data[CONF_REGION]]} {pending_login_data[CONF_USERNAME]}"
            await self.async_set_unique_id(
                hashlib.sha256(title.encode("utf-8")).hexdigest()
            )
            self._abort_if_unique_id_configured()

            return self.async_create_entry(title=title, data=pending_login_data)
        else:
            self.hass.config_entries.async_update_entry(
                self.reauth_entry, data=pending_login_data
            )
            await self.hass.config_entries.async_reload(self.reauth_entry.entry_id)
            return self.async_abort(reason="reauth_successful")

    async def async_step_credentials_token(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the credentials step."""
        errors = {}

        if user_input is not None:
            if self._missing_japan_pin(user_input):
                return self.async_show_form(
                    step_id="credentials_token",
                    data_schema=self._credentials_schema(),
                    errors={CONF_PIN: "invalid_japan_pin"},
                )
            assert self._region_data is not None
            # Combine region data with credentials
            full_config = {**self._region_data, **user_input}
            self._vehicle_manager = VehicleManager(
                region=full_config[CONF_REGION],
                brand=full_config[CONF_BRAND],
                language=self.hass.config.language,
                username=full_config[CONF_USERNAME],
                password=full_config[CONF_PASSWORD],
                pin=full_config[CONF_PIN],
            )
            try:
                await validate_input(self.hass, full_config, self._vehicle_manager)
            except InvalidAuth:
                errors["base"] = _auth_error_base(full_config)
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                if self._is_reconfigure:
                    return self.async_update_reload_and_abort(
                        self._get_reconfigure_entry(),
                        data_updates=full_config,
                    )
                elif self.reauth_entry is None:
                    title = f"{BRANDS[self._region_data[CONF_BRAND]]} {REGIONS[self._region_data[CONF_REGION]]} {user_input[CONF_USERNAME]}"
                    await self.async_set_unique_id(
                        hashlib.sha256(title.encode("utf-8")).hexdigest()
                    )
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(title=title, data=full_config)
                else:
                    self.hass.config_entries.async_update_entry(
                        self.reauth_entry, data=full_config
                    )
                    await self.hass.config_entries.async_reload(
                        self.reauth_entry.entry_id
                    )
                    return self.async_abort(reason="reauth_successful")

        return self.async_show_form(
            step_id="credentials_token",
            data_schema=self._credentials_schema(),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Present choice: re-authenticate or set/change PIN."""
        if user_input is not None:
            if user_input["reconfigure_choice"] == "reauth":
                self._is_reconfigure = True
                return await self.async_step_user()
            else:
                return await self.async_step_reconfigure_pin()

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=STEP_RECONFIGURE_DATA_SCHEMA,
        )

    async def async_step_reconfigure_pin(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Allow the user to set or change the PIN without full re-authentication."""
        if user_input is not None:
            new_pin = user_input[CONF_PIN]
            data_updates = {CONF_PIN: new_pin}
            entry = self._get_reconfigure_entry()
            token_data = entry.data.get(CONF_TOKEN)
            if token_data is not None:
                updated_token = {**token_data, CONF_PIN: new_pin}
                data_updates[CONF_TOKEN] = updated_token
            return self.async_update_reload_and_abort(
                entry,
                data_updates=data_updates,
            )

        return self.async_show_form(
            step_id="reconfigure_pin",
            data_schema=STEP_PIN_ONLY_SCHEMA,
        )

    async def async_step_reauth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Perform reauth upon an API authentication error."""
        self.reauth_entry = self.hass.config_entries.async_get_entry(
            self.context["entry_id"]
        )
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Dialog that informs the user that reauth is required."""
        if user_input is None:
            return self.async_show_form(
                step_id="reauth_confirm",
                data_schema=vol.Schema({}),
            )
        return await self.async_step_user()


class InvalidAuth(HomeAssistantError):
    """Error to indicate there is invalid auth."""
