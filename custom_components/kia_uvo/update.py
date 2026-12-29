"""Update entity for the infotainment (ccNC) sw-update portal read."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from homeassistant.components.update import (
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from hyundai_kia_connect_api import Vehicle

from .const import DOMAIN
from .coordinator import HyundaiKiaConnectDataUpdateCoordinator
from .entity import HyundaiKiaConnectEntity


@dataclass(frozen=True, kw_only=True)
class HyundaiKiaUpdateEntityDescription(UpdateEntityDescription):
    """Describes the custom update entities."""

    exists: Callable[[Vehicle], bool] | None = None


UPDATE_DESCRIPTIONS: Final[tuple[HyundaiKiaUpdateEntityDescription, ...]] = (
    HyundaiKiaUpdateEntityDescription(
        key="sw_update",
        translation_key="sw_update",
        device_class=UpdateDeviceClass.FIRMWARE,
        # No INSTALL feature: the integration cannot push the update to the car.
        exists=lambda vehicle: vehicle.supports.sw_update_info is True,
    ),
)


class HyundaiKiaConnectUpdateEntity(UpdateEntity, HyundaiKiaConnectEntity):
    """The infotainment software update from the owner-portal catalog read."""

    def __init__(
        self,
        coordinator: HyundaiKiaConnectDataUpdateCoordinator,
        description: HyundaiKiaUpdateEntityDescription,
        vehicle: Vehicle,
    ) -> None:
        """Initialize the update entity."""
        super().__init__(coordinator, vehicle)
        self.entity_description: HyundaiKiaUpdateEntityDescription = description
        self._attr_unique_id = f"{DOMAIN}_{vehicle.id}_{description.key}"

    @property
    def installed_version(self) -> str | None:
        """Version running on the car; unknown until the first poll."""
        return self.vehicle.software_version

    @property
    def latest_version(self) -> str | None:
        """Target from the portal read; the running build once it says current."""
        if self.vehicle.sw_update_available is True:
            return self.vehicle.sw_update_target
        if self.vehicle.sw_update_available is False:
            # The read anchored on this build, so the catalog says up to date.
            return self.vehicle.software_version
        return None


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up update platform."""
    coordinator = hass.data[DOMAIN][config_entry.unique_id]
    entities: list[HyundaiKiaConnectUpdateEntity] = []
    for vehicle_id in coordinator.vehicle_manager.vehicles:
        vehicle: Vehicle = coordinator.vehicle_manager.vehicles[vehicle_id]
        for description in UPDATE_DESCRIPTIONS:
            create = (
                description.exists(vehicle) if description.exists is not None else True
            )
            if create:
                entities.append(
                    HyundaiKiaConnectUpdateEntity(coordinator, description, vehicle)
                )
    async_add_entities(entities)
