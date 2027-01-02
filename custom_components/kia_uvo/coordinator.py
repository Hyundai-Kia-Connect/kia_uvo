"""Coordinator for Hyundai / Kia Connect integration."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import datetime as dt
from datetime import timedelta
from functools import partial
import logging
from typing import Any, Literal

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_PIN,
    CONF_REGION,
    CONF_SCAN_INTERVAL,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from hyundai_kia_connect_api import (
    ClimateRequestOptions,
    POIInfo,
    ScheduleChargingClimateRequestOptions,
    SVMDetails,
    Token,
    Vehicle,
    VehicleManager,
    WindowRequestOptions,
)
from hyundai_kia_connect_api.const import WINDOW_STATE
from hyundai_kia_connect_api.exceptions import (
    APIError,
    AuthenticationError,
    RateLimitingError,
    UnsupportedControlError,
)
from hyundai_kia_connect_api.svm_image import render_views

from .const import (
    CLIMATE_DURATION_AUTO,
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
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_USE_EMAIL_WITH_GEOCODE_API,
    DOMAIN,
    HOME_ASSISTANT_TO_API_LANGUAGE,
    PUSH_REFRESH_THROTTLE_S,
    SW_UPDATE_REFRESH_SECONDS,
    SW_UPDATE_RETRY_SECONDS,
    OffPeakChargingMode,
)

_LOGGER = logging.getLogger(__name__)

# Render-invalidation signal for the SVM image entities: sent by
# set_svm_dewarp, consumed in image.py.
SIGNAL_SVM_RENDER = DOMAIN + "_{}_svm_render"

# "check" lets the library pick force or cached, "cached" is the server-side
# cached state, "force" is an explicit fresh read.
PollMode = Literal["check", "cached", "force"]


class HyundaiKiaConnectDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Class to manage fetching data from the API."""

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry) -> None:
        """Initialize."""
        self.platforms: set[str] = set()
        self._action_lock = asyncio.Lock()
        self._svm_details: dict[str, SVMDetails] = {}
        # Per-vehicle SVM fisheye dewarp toggle (local UI state, off by default).
        self._svm_dewarp: dict[str, bool] = {}
        # Rendered SVM views cache: vehicle_id -> ((captured_at, dewarp), views).
        # Invalidated by key change on a new capture or a switch toggle — no
        # explicit invalidation hooks needed.
        self._svm_views: dict[
            str, tuple[tuple[dt.datetime | None, bool], dict[str, bytes]]
        ] = {}
        # One render at a time: the frontend requests every view at once.
        self._svm_render_lock = asyncio.Lock()
        # Vehicles whose last poll failed with a vehicle-scoped API error.
        self._failed_vehicles: set[str] = set()
        # Consecutive failed polls per vehicle (drives the "skip it" hint).
        self._vehicle_failures: dict[str, int] = {}
        # Climate-duration select option per vehicle ("auto" = lib default).
        self._climate_duration_options: dict[str, str] = {}
        self._sw_update_backoff: dict[str, dt.datetime] = {}

        self.vehicle_manager = VehicleManager(
            region=config_entry.data[CONF_REGION],
            brand=config_entry.data[CONF_BRAND],
            username=config_entry.data[CONF_USERNAME],
            password=config_entry.data[CONF_PASSWORD],
            pin=config_entry.data[CONF_PIN],
            geocode_api_enable=config_entry.options.get(
                CONF_ENABLE_GEOLOCATION_ENTITY, DEFAULT_ENABLE_GEOLOCATION_ENTITY
            ),
            geocode_api_use_email=config_entry.options.get(
                CONF_USE_EMAIL_WITH_GEOCODE_API, DEFAULT_USE_EMAIL_WITH_GEOCODE_API
            ),
            language=HOME_ASSISTANT_TO_API_LANGUAGE.get(
                hass.config.language, hass.config.language
            ),
            token=Token.from_dict(config_entry.data.get(CONF_TOKEN, None))
            if config_entry.data.get(CONF_TOKEN, None)
            else None,
        )
        self.scan_interval: int = (
            config_entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL) * 60
        )
        self.force_refresh_interval: int = (
            config_entry.options.get(
                CONF_FORCE_REFRESH_INTERVAL, DEFAULT_FORCE_REFRESH_INTERVAL
            )
            * 60
        )
        self.no_force_refresh_hour_start: int = config_entry.options.get(
            CONF_NO_FORCE_REFRESH_HOUR_START, DEFAULT_NO_FORCE_REFRESH_HOUR_START
        )
        self.no_force_refresh_hour_finish: int = config_entry.options.get(
            CONF_NO_FORCE_REFRESH_HOUR_FINISH, DEFAULT_NO_FORCE_REFRESH_HOUR_FINISH
        )
        self.enable_geolocation_entity = config_entry.options.get(
            CONF_ENABLE_GEOLOCATION_ENTITY, DEFAULT_ENABLE_GEOLOCATION_ENTITY
        )
        self.use_email_with_geocode_api = config_entry.options.get(
            CONF_USE_EMAIL_WITH_GEOCODE_API, DEFAULT_USE_EMAIL_WITH_GEOCODE_API
        )
        self._push_enabled: bool = config_entry.options.get(
            CONF_ENABLE_PUSH, DEFAULT_ENABLE_PUSH
        )

        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(
                seconds=min(self.scan_interval, self.force_refresh_interval)
            ),
        )
        _LOGGER.debug(
            "%s - Polling configured: scan_interval=%ds, "
            "force_refresh_interval=%ds, update_interval=%ds, "
            "no_force_refresh_hours=%d-%d",
            DOMAIN,
            self.scan_interval,
            self.force_refresh_interval,
            min(self.scan_interval, self.force_refresh_interval),
            self.no_force_refresh_hour_start,
            self.no_force_refresh_hour_finish,
        )

    async def _async_update_data(self) -> dict[str, Any]:
        """Update data via library. Called by update_coordinator periodically.

        Allow to update for the first time without further checking
        Allow force update, if time diff between latest update and `now` is greater than force refresh delta
        """
        _LOGGER.debug(
            "%s - _async_update_data called, scan_interval=%ds, force_refresh_interval=%ds",
            DOMAIN,
            self.scan_interval,
            self.force_refresh_interval,
        )
        try:
            await self.async_check_and_refresh_token()
        except AuthenticationError as AuthError:
            raise ConfigEntryAuthFailed(AuthError) from AuthError
        except Exception as err:
            # Transient API errors (e.g. DeviceIDError, ReadTimeoutError) from
            # Kia's EU backend must be surfaced as UpdateFailed rather than
            # propagating as unexpected exceptions.  HA's update coordinator
            # counts unexpected exceptions and cancels the config entry after
            # enough consecutive failures, which makes all entities permanently
            # unavailable until the integration is manually reloaded.
            # Raising UpdateFailed(retry_after=60) keeps entities temporarily
            # unavailable and schedules an automatic retry after 60 seconds
            # instead of waiting for the next full poll interval.
            # See: https://github.com/Hyundai-Kia-Connect/kia_uvo/issues/1538
            raise UpdateFailed(
                f"Token refresh failed, will retry in 60s: {err}",
                retry_after=60,
            ) from err
        current_hour = dt_util.now().hour

        in_force_window = (
            (self.no_force_refresh_hour_start <= self.no_force_refresh_hour_finish)
            and (
                current_hour < self.no_force_refresh_hour_start
                or current_hour >= self.no_force_refresh_hour_finish
            )
        ) or (
            (self.no_force_refresh_hour_start >= self.no_force_refresh_hour_finish)
            and (
                current_hour < self.no_force_refresh_hour_start
                and current_hour >= self.no_force_refresh_hour_finish
            )
        )

        await self._async_poll_vehicles(mode="check" if in_force_window else "cached")
        return self.data

    async def async_update_all(self) -> None:
        """Update vehicle data."""
        await self.async_check_and_refresh_token()
        await self._async_poll_vehicles(mode="cached")
        self.async_set_updated_data(self.data)

    async def async_force_update_all(self) -> None:
        """Force refresh vehicle data and update it."""
        await self.async_check_and_refresh_token()
        await self._async_poll_vehicles(mode="force")
        self.async_set_updated_data(self.data)

    async def _async_poll_vehicles(self, *, mode: PollMode) -> None:
        """Poll each vehicle on its own so one failing vehicle can't fail all.

        APIError is vehicle-scoped. Rate limiting and unknown exceptions are
        account-scoped and raise UpdateFailed so Home Assistant backs off.
        """
        failed: set[str] = set()
        auth_failures = 0
        for vehicle_id in list(self.vehicle_manager.vehicles):
            try:
                await self._async_poll_vehicle(vehicle_id, mode=mode)
            except AuthenticationError as err:
                # The token is only repaired (refresh or re-login) by the next
                # cycle's token check, which raises ConfigEntryAuthFailed itself
                # if the credentials are bad.
                auth_failures += 1
                failed.add(vehicle_id)
                self._log_vehicle_failure(vehicle_id, err)
                if auth_failures == len(self.vehicle_manager.vehicles):
                    raise UpdateFailed(
                        f"Authentication failed for every vehicle: {err}"
                    ) from err
            except RateLimitingError as err:
                raise UpdateFailed(
                    f"Rate limited by the API: {err}", retry_after=2 * 60 * 60
                ) from err
            except APIError as err:
                failed.add(vehicle_id)
                self._log_vehicle_failure(vehicle_id, err)
            except Exception as err:
                # UpdateFailed is logged without a traceback.
                _LOGGER.exception("%s - Error communicating with API", DOMAIN)
                raise UpdateFailed(f"Error communicating with API: {err}") from err
            else:
                self._vehicle_failures.pop(vehicle_id, None)
                await self._async_refresh_sw_update(vehicle_id)
        self._failed_vehicles = failed

    async def _async_poll_vehicle(self, vehicle_id: str, *, mode: PollMode) -> None:
        """Update one vehicle, falling back to the cached state if a force fails."""
        try:
            if mode == "check":
                await self.hass.async_add_executor_job(
                    self.vehicle_manager.check_and_force_update_vehicle,
                    self.force_refresh_interval,
                    vehicle_id,
                )
            elif mode == "force":
                await self.hass.async_add_executor_job(
                    self.vehicle_manager.force_refresh_vehicle_state, vehicle_id
                )
            else:
                await self.hass.async_add_executor_job(
                    self.vehicle_manager.update_vehicle_with_cached_state, vehicle_id
                )
        except Exception as err:
            if mode == "cached":
                raise
            _LOGGER.warning(
                "%s - Force refresh failed for %s (%s), using cached state: %s",
                DOMAIN,
                self.vehicle_manager.vehicles[vehicle_id].name,
                vehicle_id,
                err,
            )
            await self.hass.async_add_executor_job(
                self.vehicle_manager.update_vehicle_with_cached_state, vehicle_id
            )

    async def _async_refresh_sw_update(self, vehicle_id: str) -> None:
        """Check the update catalog once a week for eligible vehicles."""
        vehicle = self.vehicle_manager.vehicles[vehicle_id]
        if (
            not vehicle.enabled
            or vehicle.supports.sw_update_info is not True
            or not vehicle.VIN
            or not vehicle.software_version
        ):
            return
        now = dt_util.utcnow()
        if (
            vehicle.sw_update_last_updated_at is not None
            and vehicle.sw_update_last_updated_at
            > now - timedelta(seconds=SW_UPDATE_REFRESH_SECONDS)
        ):
            return
        next_attempt = self._sw_update_backoff.get(vehicle_id)
        if next_attempt is not None and next_attempt > now:
            return
        try:
            await self.hass.async_add_executor_job(
                self.vehicle_manager.update_sw_update_info, vehicle_id
            )
            self._sw_update_backoff.pop(vehicle_id, None)
        except Exception as err:  # BLE001 — resilient vendor HTTP
            self._sw_update_backoff[vehicle_id] = dt_util.utcnow() + timedelta(
                seconds=SW_UPDATE_RETRY_SECONDS
            )
            _LOGGER.warning(
                "%s - Failed to check for infotainment updates for %s (%s). "
                "Will retry on the first poll after %s hours",
                DOMAIN,
                vehicle.name,
                type(err).__name__,
                SW_UPDATE_RETRY_SECONDS // 3600,
            )

    def _log_vehicle_failure(self, vehicle_id: str, err: Exception) -> None:
        vehicle = self.vehicle_manager.vehicles[vehicle_id]
        failures = self._vehicle_failures.get(vehicle_id, 0) + 1
        self._vehicle_failures[vehicle_id] = failures
        _LOGGER.warning(
            "%s - Failed to update %s (%s): %s: %s",
            DOMAIN,
            vehicle.name,
            vehicle_id,
            type(err).__name__,
            err,
        )
        if failures == 3:
            # A vehicle the backend no longer serves (e.g. a sold car) fails
            # every poll; stop polling it by disabling the device in HA.
            _LOGGER.warning(
                "%s - Vehicle %s (%s) failed %s polls in a row. If the backend "
                "no longer serves it, disable its device in Home Assistant "
                "to stop polling it.",
                DOMAIN,
                vehicle.name,
                vehicle_id,
                failures,
            )

    def sw_update_portal_available(self, vehicle_id: str) -> bool:
        """Return whether the last catalog request succeeded or has yet to run."""
        return vehicle_id not in self._sw_update_backoff

    def vehicle_available(self, vehicle_id: str) -> bool:
        """Return False if the vehicle's last poll failed."""
        return vehicle_id not in self._failed_vehicles

    async def async_force_refresh_vehicle(self, vehicle_id: str) -> None:
        """Force refresh a single vehicle's state."""
        await self.async_check_and_refresh_token()
        await self.hass.async_add_executor_job(
            self.vehicle_manager.force_refresh_vehicle_state, vehicle_id
        )
        self.async_set_updated_data(self.data)

    async def async_update_vehicle_location(self, vehicle_id: str) -> None:
        """Request a GPS fix without polling other vehicle state."""
        if self._action_lock.locked():
            raise HomeAssistantError("Another vehicle action is in progress.")
        async with self._action_lock:
            await self.async_check_and_refresh_token()
            try:
                updated = await self.hass.async_add_executor_job(
                    self.vehicle_manager.update_vehicle_location, vehicle_id
                )
            except Exception as err:
                raise HomeAssistantError(f"Failed to refresh location: {err}") from err
            if not updated:
                raise HomeAssistantError(
                    "No new GPS fix was returned. Try again later."
                )
            self.async_update_listeners()

    async def async_supports_svm(self, vehicle_id: str) -> bool:
        """Return whether the given vehicle supports SVM.

        Capability is a per-region class attribute stamped on the Vehicle by
        the API library (like supports_window_control), so this is a plain
        attribute read — no API call, no executor job needed.
        """
        vehicle = self.vehicle_manager.vehicles.get(vehicle_id)
        if vehicle is None:
            return False
        return bool(vehicle.supports_svm)

    def svm_dewarp_enabled(self, vehicle_id: str) -> bool:
        """Return the per-vehicle SVM fisheye dewarp preference."""
        return self._svm_dewarp.get(vehicle_id, False)

    def set_svm_dewarp(self, vehicle_id: str, enabled: bool) -> None:
        """Set the per-vehicle SVM fisheye dewarp preference."""
        self._svm_dewarp[vehicle_id] = enabled
        # The render key changes with the toggle, but captured_at does not —
        # without this signal the image proxy keeps serving the pre-toggle
        # image until the next capture.
        async_dispatcher_send(self.hass, SIGNAL_SVM_RENDER.format(vehicle_id))

    def get_cached_svm_details(self, vehicle_id: str) -> SVMDetails | None:
        """Return cached SVM details for a vehicle, or None if not yet fetched."""
        return self._svm_details.get(vehicle_id)

    async def async_get_svm_details(self, vehicle_id: str) -> SVMDetails:
        """Fetch the latest cached SVM image and metadata from the API."""
        details = await self.hass.async_add_executor_job(
            self.vehicle_manager.get_svm_details, vehicle_id
        )
        self._svm_details[vehicle_id] = details
        return details

    async def async_request_svm_capture(self, vehicle_id: str) -> SVMDetails:
        """Trigger a fresh SVM capture and update the cached details."""
        details = await self.hass.async_add_executor_job(
            self.vehicle_manager.request_svm_capture,
            vehicle_id,
            True,  # acknowledged_warning — capture is always a user-initiated action
        )
        self._svm_details[vehicle_id] = details
        self.async_set_updated_data(self.data)
        return details

    async def async_get_svm_views(self, vehicle_id: str) -> dict[str, bytes] | None:
        """Return the 5 rendered SVM views (front/rear/left/right/top) as JPEG.

        Renders once per (captured_at, dewarp switch) state: every image
        entity serves from the same dict, and a new capture or a switch
        toggle invalidates it by key change. The render runs in an executor
        thread (dewarp is CPU-bound numpy work); render errors (e.g. missing
        Pillow) propagate to the caller.
        """
        details = self.get_cached_svm_details(vehicle_id)
        if details is None or not details.image_bytes or not details.image_sizes:
            return None
        key = (details.captured_at, self.svm_dewarp_enabled(vehicle_id))
        async with self._svm_render_lock:
            cached = self._svm_views.get(vehicle_id)
            if cached is not None and cached[0] == key:
                return cached[1]
            views: dict[str, bytes] = await self.hass.async_add_executor_job(
                partial(render_views, details, dewarp=key[1])
            )
            self._svm_views[vehicle_id] = (key, views)
            return views

    async def async_check_and_refresh_token(self) -> None:
        """Refresh token if needed via library."""
        await self.hass.async_add_executor_job(
            self.vehicle_manager.check_and_refresh_token
        )
        await self._async_save_token()
        self._sync_vehicle_enabled_states()

    @callback
    def _sync_vehicle_enabled_states(self) -> None:
        """Stop polling vehicles whose device the user disabled in HA."""
        assert self.config_entry is not None
        registry = dr.async_get(self.hass)
        for vehicle_id, vehicle in self.vehicle_manager.vehicles.items():
            identifiers = {(DOMAIN, vehicle_id)}
            if vehicle.VIN:
                identifiers.add((DOMAIN, f"vin:{vehicle.VIN}"))
            devices = registry.async_get_devices(
                identifiers=identifiers, config_entry_id=self.config_entry.entry_id
            )
            if any(device.disabled for device in devices):
                self.vehicle_manager.disable_vehicle(vehicle_id)
            else:
                self.vehicle_manager.enable_vehicle(vehicle_id)

    async def async_await_action_and_refresh(
        self, vehicle_id: str, action_id: str
    ) -> None:
        """Wait for a vehicle action to complete, then refresh the cached data."""
        try:
            await asyncio.sleep(5)
            await self.hass.async_add_executor_job(
                self.vehicle_manager.check_action_status,
                vehicle_id,
                action_id,
                True,
                60,
            )
        finally:
            await self.async_refresh()

    async def async_await_action_and_force_refresh(
        self, vehicle_id: str, action_id: str
    ) -> None:
        """Wait for action then force refresh to get fresh vehicle data.

        Used after setting charge limits because the soft refresh (cmm/gvi)
        does not return targetSOC for some vehicles. A force refresh (rems/rvs)
        ensures the fresh charge limits are read back immediately.

        Uses async_set_updated_data instead of async_refresh to avoid a
        redundant cmm/gvi API call — the force refresh already updates the
        vehicle objects in-place (rems/rvs + cmm/gvi), so we just need to
        notify HA entities to re-read their state.
        """
        try:
            await asyncio.sleep(5)
            await self.hass.async_add_executor_job(
                self.vehicle_manager.check_action_status,
                vehicle_id,
                action_id,
                True,
                60,
            )
        finally:
            try:
                await self.hass.async_add_executor_job(
                    self.vehicle_manager.force_refresh_vehicle_state, vehicle_id
                )
            except Exception:
                _LOGGER.exception("Force refresh after call failed")
            self.async_set_updated_data(self.data)

    async def _async_send_action(
        self,
        vehicle_id: str,
        action_fn: Callable[[], Any],
        error_label: str,
        *,
        force_refresh: bool = False,
    ) -> None:
        """Send a vehicle action, wait for completion, and refresh data.

        Serializes actions with a lock to prevent DuplicateRequestError
        from the Hyundai API when commands overlap. If another action is
        already in progress, raises HomeAssistantError immediately so
        the user gets a clear message instead of a mysterious long wait.
        """
        if self._action_lock.locked():
            _LOGGER.warning(
                "Vehicle action '%s' rejected: another action is already in progress",
                error_label,
            )
            raise HomeAssistantError(
                "Another vehicle action is in progress. "
                "Please wait for it to complete and try again."
            )
        async with self._action_lock:
            await self.async_check_and_refresh_token()
            try:
                action_id = await self.hass.async_add_executor_job(action_fn)
            except UnsupportedControlError as err:
                raise HomeAssistantError(
                    f"Vehicle does not support this action: {err}"
                ) from err
            except Exception as err:
                raise HomeAssistantError(f"Failed to {error_label}: {err}") from err
            try:
                if force_refresh:
                    await self.async_await_action_and_force_refresh(
                        vehicle_id, action_id
                    )
                else:
                    await self.async_await_action_and_refresh(vehicle_id, action_id)
            except Exception:
                _LOGGER.exception(
                    "Action '%s' was sent but confirmation polling failed",
                    error_label,
                )

    async def async_lock_vehicle(self, vehicle_id: str) -> None:
        """Lock the vehicle."""
        await self._async_send_action(
            vehicle_id,
            lambda: self.vehicle_manager.lock(vehicle_id),
            "lock vehicle",
        )

    async def async_unlock_vehicle(self, vehicle_id: str) -> None:
        """Unlock the vehicle."""
        await self._async_send_action(
            vehicle_id,
            lambda: self.vehicle_manager.unlock(vehicle_id),
            "unlock vehicle",
        )

    async def async_open_charge_port(self, vehicle_id: str) -> None:
        """Open the vehicle's charge port."""
        await self._async_send_action(
            vehicle_id,
            lambda: self.vehicle_manager.open_charge_port(vehicle_id),
            "open charge port",
        )

    async def async_close_charge_port(self, vehicle_id: str) -> None:
        """Close the vehicle's charge port."""
        await self._async_send_action(
            vehicle_id,
            lambda: self.vehicle_manager.close_charge_port(vehicle_id),
            "close charge port",
        )

    async def async_start_climate_default(self, vehicle_id: str) -> None:
        """Start climate with default options, plus the duration selector."""
        options = ClimateRequestOptions()
        options.duration = self.climate_duration_value(vehicle_id)
        await self.async_start_climate(vehicle_id, options)

    def get_climate_duration_option(self, vehicle_id: str) -> str | None:
        """Selected climate-duration option ("auto" when the user chose none)."""
        return self._climate_duration_options.get(vehicle_id, CLIMATE_DURATION_AUTO)

    def set_climate_duration_option(self, vehicle_id: str, option: str) -> None:
        """Store the climate-duration select option (no vehicle round trip)."""
        self._climate_duration_options[vehicle_id] = option

    def climate_duration_value(self, vehicle_id: str) -> int | None:
        """Duration in minutes for ClimateRequestOptions; None leaves it to the lib."""
        option = self.get_climate_duration_option(vehicle_id)
        if option == CLIMATE_DURATION_AUTO or option is None:
            return None
        return int(option)

    async def async_start_climate(
        self, vehicle_id: str, climate_options: ClimateRequestOptions
    ) -> None:
        """Start climate control with the given options."""
        await self._async_send_action(
            vehicle_id,
            lambda: self.vehicle_manager.start_climate(vehicle_id, climate_options),
            "start climate",
        )

    async def async_stop_climate(self, vehicle_id: str) -> None:
        """Stop climate control."""
        await self._async_send_action(
            vehicle_id,
            lambda: self.vehicle_manager.stop_climate(vehicle_id),
            "stop climate",
        )

    async def async_start_charge(self, vehicle_id: str) -> None:
        """Start charging."""
        await self._async_send_action(
            vehicle_id,
            lambda: self.vehicle_manager.start_charge(vehicle_id),
            "start charge",
        )

    async def async_stop_charge(self, vehicle_id: str) -> None:
        """Stop charging."""
        await self._async_send_action(
            vehicle_id,
            lambda: self.vehicle_manager.stop_charge(vehicle_id),
            "stop charge",
        )

    async def async_set_charge_limits(self, vehicle_id: str, ac: int, dc: int) -> None:
        """Set the AC and DC charge limits (percent)."""
        await self._async_send_action(
            vehicle_id,
            lambda: self.vehicle_manager.set_charge_limits(vehicle_id, ac, dc),
            "set charge limits",
        )

    async def async_set_charging_current(self, vehicle_id: str, level: int) -> None:
        """Set the AC charging current level."""
        await self._async_send_action(
            vehicle_id,
            lambda: self.vehicle_manager.set_charging_current(vehicle_id, level),
            "set charging current",
        )

    async def async_set_charge_alarm_before(
        self, vehicle_id: str, minutes: int, enabled: bool
    ) -> None:
        """Toggle one charge-complete alarm offset, preserving the others.

        The offsets are independent flags, not a radio preset (kia_uvo#1909);
        an unknown sibling flag (= None) is sent as off.
        """
        vehicle = self.vehicle_manager.vehicles[vehicle_id]
        flags = {
            10: bool(vehicle.ev_charge_complete_alarm_before_10min),
            20: bool(vehicle.ev_charge_complete_alarm_before_20min),
            30: bool(vehicle.ev_charge_complete_alarm_before_30min),
        }
        flags[minutes] = enabled
        await self._async_send_action(
            vehicle_id,
            lambda: self.vehicle_manager.set_charge_alarm(
                vehicle_id, flags[10], flags[20], flags[30]
            ),
            "set charge alarm",
        )

    async def async_schedule_charging_and_climate(
        self, vehicle_id: str, schedule_options: ScheduleChargingClimateRequestOptions
    ) -> None:
        """Set the charging and climate schedule."""
        await self._async_send_action(
            vehicle_id,
            lambda: self.vehicle_manager.schedule_charging_and_climate(
                vehicle_id, schedule_options
            ),
            "schedule charging and climate",
        )

    def _build_schedule_options_from_vehicle(
        self, vehicle: Vehicle
    ) -> ScheduleChargingClimateRequestOptions:
        """Build schedule options from current vehicle state for partial updates."""
        return ScheduleChargingClimateRequestOptions(
            first_departure=ScheduleChargingClimateRequestOptions.DepartureOptions(
                enabled=vehicle.ev_first_departure_enabled or False,
                days=vehicle.ev_first_departure_days or [0],
                time=vehicle.ev_first_departure_time or dt.time(),
            ),
            second_departure=ScheduleChargingClimateRequestOptions.DepartureOptions(
                enabled=vehicle.ev_second_departure_enabled or False,
                days=vehicle.ev_second_departure_days or [0],
                time=vehicle.ev_second_departure_time or dt.time(),
            ),
            charging_enabled=vehicle.ev_schedule_charge_enabled or False,
            off_peak_start_time=vehicle.ev_off_peak_start_time or dt.time(),
            off_peak_end_time=vehicle.ev_off_peak_end_time or dt.time(),
            off_peak_charge_only_enabled=vehicle.ev_off_peak_charge_only_enabled
            or False,
            climate_enabled=vehicle.ev_first_departure_climate_enabled or False,
            temperature=vehicle.ev_first_departure_climate_temperature or 21.0,
            defrost=vehicle.ev_first_departure_climate_defrost or False,
        )

    async def async_set_schedule_charge_enabled(
        self, vehicle_id: str, enabled: bool
    ) -> None:
        """Toggle scheduled charging on/off."""
        # Charge scope only: any climate field set makes the flat path emit
        # its /hvac request (#2100).
        options = ScheduleChargingClimateRequestOptions(charging_enabled=enabled)
        await self.async_schedule_charging_and_climate(vehicle_id, options)

    async def async_set_off_peak_charge_only_enabled(
        self, vehicle_id: str, enabled: bool
    ) -> None:
        """Toggle off-peak charge only on/off."""
        options = ScheduleChargingClimateRequestOptions(
            off_peak_charge_only_enabled=enabled
        )
        await self.async_schedule_charging_and_climate(vehicle_id, options)

    async def async_set_off_peak_charging(
        self,
        vehicle_id: str,
        *,
        mode: OffPeakChargingMode | None = None,
        start: dt.time | None = None,
        end: dt.time | None = None,
    ) -> None:
        """Set the off-peak charging schedule mode and/or window.

        ``mode`` maps to the (charging_enabled, off_peak_charge_only_enabled)
        pair the API expects: ``OFF`` disables scheduled charging, ``TIME``
        charges only during the off-peak window (time priority), ``TARGET``
        prefers off-peak tariffs but continues past the window to reach the
        target SoC (target priority). ``mode=None`` preserves the current mode
        and only adjusts the window, used by the time entities. Departures
        and climate are sent as None: the library's "leave unchanged" fill
        keeps the flat CCS2 path from emitting its /hvac request, which
        rebuilt from cached defaults turned departure 1 off (#2100).
        """
        vehicle = self.vehicle_manager.vehicles[vehicle_id]
        charging_enabled: bool | None
        off_peak_charge_only: bool | None
        if mode is OffPeakChargingMode.OFF:
            charging_enabled, off_peak_charge_only = False, False
        elif mode is OffPeakChargingMode.TIME:
            charging_enabled, off_peak_charge_only = True, True
        elif mode is OffPeakChargingMode.TARGET:
            charging_enabled, off_peak_charge_only = True, False
        else:
            charging_enabled = vehicle.ev_schedule_charge_enabled
            off_peak_charge_only = vehicle.ev_off_peak_charge_only_enabled
        options = ScheduleChargingClimateRequestOptions(
            first_departure=None,
            second_departure=None,
            charging_enabled=charging_enabled,
            off_peak_start_time=(
                start if start is not None else vehicle.ev_off_peak_start_time
            ),
            off_peak_end_time=(
                end if end is not None else vehicle.ev_off_peak_end_time
            ),
            off_peak_charge_only_enabled=off_peak_charge_only,
        )
        await self.async_schedule_charging_and_climate(vehicle_id, options)

    def _clear_charge_scope(
        self, options: ScheduleChargingClimateRequestOptions
    ) -> None:
        """Release the charge scope so the flat path skips its endpoint."""
        options.charging_enabled = None
        options.off_peak_start_time = None
        options.off_peak_end_time = None
        options.off_peak_charge_only_enabled = None

    async def async_set_departure_enabled(
        self, vehicle_id: str, departure_num: int, enabled: bool
    ) -> None:
        """Toggle a departure schedule on/off."""
        vehicle = self.vehicle_manager.vehicles[vehicle_id]
        options = self._build_schedule_options_from_vehicle(vehicle)
        departure = (
            options.first_departure if departure_num == 1 else options.second_departure
        )
        if departure is not None:
            departure.enabled = enabled
        # reservFlag (charging_enabled) must be 1 for departure slots to take
        # effect. Force it only when enabling from a car-reported off state;
        # otherwise leave the charge scope unchanged: its re-send is rejected
        # as a duplicate before the hvac write lands (#1764).
        if enabled and not vehicle.ev_schedule_charge_enabled:
            options.charging_enabled = True
        else:
            self._clear_charge_scope(options)
        await self.async_schedule_charging_and_climate(vehicle_id, options)

    async def async_set_departure_climate_enabled(
        self, vehicle_id: str, departure_num: int, enabled: bool
    ) -> None:
        """Toggle departure climate on/off."""
        vehicle = self.vehicle_manager.vehicles[vehicle_id]
        options = self._build_schedule_options_from_vehicle(vehicle)
        options.climate_enabled = enabled
        # A climate toggle never changes charging state, and the re-sent
        # charge scope is rejected as a duplicate before the hvac write (#1764).
        self._clear_charge_scope(options)
        await self.async_schedule_charging_and_climate(vehicle_id, options)

    async def async_set_departure_defrost(
        self, vehicle_id: str, departure_num: int, enabled: bool
    ) -> None:
        """Toggle departure defrost on/off."""
        vehicle = self.vehicle_manager.vehicles[vehicle_id]
        options = self._build_schedule_options_from_vehicle(vehicle)
        options.defrost = enabled
        self._clear_charge_scope(options)
        await self.async_schedule_charging_and_climate(vehicle_id, options)

    async def async_start_hazard_lights(self, vehicle_id: str) -> None:
        """Flash the hazard lights."""
        await self._async_send_action(
            vehicle_id,
            lambda: self.vehicle_manager.start_hazard_lights(vehicle_id),
            "start hazard lights",
        )

    async def async_start_hazard_lights_and_horn(self, vehicle_id: str) -> None:
        """Flash the hazard lights and sound the horn."""
        await self._async_send_action(
            vehicle_id,
            lambda: self.vehicle_manager.start_hazard_lights_and_horn(vehicle_id),
            "start hazard lights and horn",
        )

    async def async_start_valet_mode(self, vehicle_id: str) -> None:
        """Turn on valet mode."""
        await self._async_send_action(
            vehicle_id,
            lambda: self.vehicle_manager.start_valet_mode(vehicle_id),
            "start valet mode",
        )

    async def async_stop_valet_mode(self, vehicle_id: str) -> None:
        """Turn off valet mode."""
        await self._async_send_action(
            vehicle_id,
            lambda: self.vehicle_manager.stop_valet_mode(vehicle_id),
            "stop valet mode",
        )

    async def async_set_v2l_limit(self, vehicle_id: str, limit: int) -> None:
        """Set the vehicle-to-load discharge limit (percent)."""
        await self._async_send_action(
            vehicle_id,
            lambda: self.vehicle_manager.set_vehicle_to_load_discharge_limit(
                vehicle_id, limit
            ),
            "set V2L limit",
        )

    async def async_set_windows(
        self, vehicle_id: str, windowOptions: WindowRequestOptions
    ) -> None:
        """Set the state of one or more windows."""
        await self._async_send_action(
            vehicle_id,
            lambda: self.vehicle_manager.set_windows_state(vehicle_id, windowOptions),
            "set windows",
        )

    async def async_set_navigation(
        self, vehicle_id: str, poi_list: list[POIInfo]
    ) -> None:
        """Send points of interest to the vehicle's navigation."""
        await self._async_send_action(
            vehicle_id,
            lambda: self.vehicle_manager.set_navigation(vehicle_id, poi_list),
            "set navigation",
        )

    async def async_open_all_windows(self, vehicle_id: str) -> None:
        """Open all four windows."""
        options = WindowRequestOptions(
            front_left=WINDOW_STATE.OPEN,
            front_right=WINDOW_STATE.OPEN,
            back_left=WINDOW_STATE.OPEN,
            back_right=WINDOW_STATE.OPEN,
        )
        await self._async_send_action(
            vehicle_id,
            lambda: self.vehicle_manager.set_windows_state(vehicle_id, options),
            "open all windows",
        )

    async def async_close_all_windows(self, vehicle_id: str) -> None:
        """Close all four windows."""
        options = WindowRequestOptions(
            front_left=WINDOW_STATE.CLOSED,
            front_right=WINDOW_STATE.CLOSED,
            back_left=WINDOW_STATE.CLOSED,
            back_right=WINDOW_STATE.CLOSED,
        )
        await self._async_send_action(
            vehicle_id,
            lambda: self.vehicle_manager.set_windows_state(vehicle_id, options),
            "close all windows",
        )

    async def async_vent_all_windows(self, vehicle_id: str) -> None:
        """Put all four windows in the ventilation position."""
        options = WindowRequestOptions(
            front_left=WINDOW_STATE.VENTILATION,
            front_right=WINDOW_STATE.VENTILATION,
            back_left=WINDOW_STATE.VENTILATION,
            back_right=WINDOW_STATE.VENTILATION,
        )
        await self._async_send_action(
            vehicle_id,
            lambda: self.vehicle_manager.set_windows_state(vehicle_id, options),
            "vent all windows",
        )

    async def async_start_push(self, vehicle_id: str) -> None:
        """Start push for a vehicle.

        Registered callbacks must be in place before the transport
        connects, so initial events are not missed. The per-car tri-state
        gate lives on VehicleManager.start_push; regions whose API
        implements no push contract skip silently.
        """
        if not self._push_enabled:
            _LOGGER.debug("%s - Push disabled in options, skipping", DOMAIN)
            return
        try:
            self.vehicle_manager.set_push_status_callback(self._push_status_callback)
            self.vehicle_manager.set_push_connection_change_callback(
                self._push_connection_callback
            )
            started = await self.hass.async_add_executor_job(
                self.vehicle_manager.start_push, vehicle_id
            )
            if started:
                _LOGGER.debug("%s - Push started for vehicle %s", DOMAIN, vehicle_id)
            else:
                _LOGGER.debug(
                    "%s - Push not started for %s (per-car or region gate)",
                    DOMAIN,
                    vehicle_id,
                )
        except NotImplementedError:
            _LOGGER.debug(
                "%s - Push contract absent on %s, skipping",
                DOMAIN,
                type(self.vehicle_manager.api).__name__,
            )
            return
        except Exception as ex:
            _LOGGER.warning("%s - Push start failed for %s: %s", DOMAIN, vehicle_id, ex)

    async def async_stop_push(self) -> None:
        """Stop push and detach callbacks."""
        self.vehicle_manager.set_push_status_callback(None)
        try:
            await self.hass.async_add_executor_job(self.vehicle_manager.stop_push)
        except Exception as ex:
            _LOGGER.debug("%s - Push stop error (may be harmless): %s", DOMAIN, ex)

    @property
    def is_push_connected(self) -> bool:
        """Whether the push transport is connected."""
        return bool(self.vehicle_manager.is_push_connected)

    @property
    def is_push_enabled(self) -> bool:
        """Whether push is enabled in options."""
        return self._push_enabled

    def _push_status_callback(self, vehicle_id: str, topic_type: str) -> None:
        """Bridged from the transport thread on CarStatus deliveries.

        Schedules a force refresh (throttled, see _schedule_push_refresh)
        so the status entities update without waiting for the next poll.
        """
        _LOGGER.debug(
            "%s - Push status update for %s, type=%s, scheduling refresh",
            DOMAIN,
            vehicle_id,
            topic_type,
        )
        self.hass.loop.call_soon_threadsafe(self._schedule_push_refresh, vehicle_id)

    def _schedule_push_refresh(self, vehicle_id: str) -> None:
        """Schedule a force refresh for a vehicle on the HA event loop.

        Throttled against the car's own last_scanned_at: bursty CarStatus
        pushes overlapping the poll cycle trigger server-side 400-004
        duplicate-request errors. A skipped refresh is harmless: the
        next push or poll converges state.
        """
        vehicle = self.vehicle_manager.vehicles.get(vehicle_id)
        if vehicle is None:
            _LOGGER.debug(
                "%s - Push refresh skipped for unknown vehicle %s", DOMAIN, vehicle_id
            )
            return
        if vehicle.last_scanned_at is not None and dt.datetime.now(
            dt.UTC
        ) - vehicle.last_scanned_at < dt.timedelta(seconds=PUSH_REFRESH_THROTTLE_S):
            _LOGGER.debug(
                "%s - Push refresh skipped (throttled, last scan %ss ago)",
                DOMAIN,
                vehicle.last_scanned_at,
            )
            return
        self.hass.async_create_task(self.async_force_refresh_vehicle(vehicle_id))

    def _push_connection_callback(self, connected: bool) -> None:
        """Bridged from the transport thread on connection state changes.

        Schedules a coordinator refresh so the connectivity sensor updates.
        """
        _LOGGER.debug(
            "%s - Push connection state changed: connected=%s", DOMAIN, connected
        )
        self.hass.loop.call_soon_threadsafe(
            self._schedule_connection_refresh,
        )

    def _schedule_connection_refresh(self) -> None:
        """Schedule a coordinator refresh on the HA event loop."""
        self.hass.async_create_task(self.async_request_refresh())

    async def _async_save_token(self) -> None:
        """Persist the latest token into the config entry."""
        config_entry = self.config_entry
        assert config_entry is not None
        assert self.vehicle_manager.token is not None
        new_token = self.vehicle_manager.token.to_dict()
        # Only update if token actually changed
        if new_token and new_token != config_entry.data.get(CONF_TOKEN):
            updated_data = {**config_entry.data, CONF_TOKEN: new_token}
            self.hass.config_entries.async_update_entry(config_entry, data=updated_data)
