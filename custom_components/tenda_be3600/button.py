"""Buttons for Tenda BE3600."""

from __future__ import annotations

from typing import Any

from homeassistant.components.button import ButtonEntity
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import TendaConfigEntry
from .client_names import async_sync_client_names
from .coordinator import TendaCoordinator, controller_sn, node_by_sn, node_device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TendaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the client-name sync button to the controller device."""
    coordinator = entry.runtime_data
    if primary := node_by_sn(coordinator.data, controller_sn(coordinator.data)):
        async_add_entities([TendaSyncClientNamesButton(coordinator, entry, primary)])


class TendaSyncClientNamesButton(CoordinatorEntity[TendaCoordinator], ButtonEntity):
    """Write the client names Home Assistant knows to the router."""

    _attr_has_entity_name = True
    _attr_translation_key = "sync_client_names"
    # No entity category: shown under Controls at the top of the controller
    # page, not among dozens of per-client limits under Configuration.
    _attr_icon = "mdi:rename"

    def __init__(
        self,
        coordinator: TendaCoordinator,
        entry: TendaConfigEntry,
        node: dict[str, Any],
    ) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._node = node
        self._attr_unique_id = f"{node['sn']}_sync_client_names"

    @property
    def device_info(self):
        node = node_by_sn(self.coordinator.data, str(self._node["sn"])) or self._node
        return node_device_info(
            self.hass,
            self._entry.entry_id,
            self.coordinator.data,
            node,
            self._entry.data[CONF_HOST],
        )

    async def async_press(self) -> None:
        await async_sync_client_names(self.hass, self._entry)
